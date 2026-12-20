using System;
using System.Diagnostics;
using Phase = SetupDiagnostics.Phase;
using Result = SetupDiagnostics.Result;
using System.IO;
using System.Threading;
using System.Threading.Tasks;
using System.Windows;
using System.Windows.Controls;
using System.Windows.Markup;
using System.Windows.Media;
using System.Windows.Media.Imaging;

internal sealed class Wizard
{
    internal readonly Window Window;
    readonly string root;
    readonly string previous;
    readonly bool launch = Build.Launch && !Browser.IsAdministrator;
    int page;
    CancellationTokenSource cancellation;
    bool committing;
    bool attempted;
    static readonly string[] Pages = { "Welcome", "Options", "ProgressPage", "Finish" };
    static readonly string[] Labels = { "欢迎", "安装选项", "安装进度", "完成" };

    T Control<T>(string name) { return (T)Window.FindName(name); }
    void Text(string name, string value) { Control<TextBlock>(name).Text = value; }
    Button Next { get { return Control<Button>("Next"); } }
    Button Back { get { return Control<Button>("Back"); } }
    Button Cancel { get { return Control<Button>("Cancel"); } }

    internal Wizard(string destination)
    {
        root = destination;
        using (var xaml = Browser.Resource("Wizard.xaml"))
            Window = (Window)XamlReader.Load(xaml);
        using (var icon = Browser.Resource("Byod.ico")) {
            var decoder = new IconBitmapDecoder(icon, BitmapCreateOptions.None, BitmapCacheOption.OnLoad);
            foreach (var frame in decoder.Frames)
                if (frame.PixelWidth == 64) Window.Icon = Control<Image>("Logo").Source = frame;
        }
        string marker = Path.Combine(root, "byod-browser.version");
        if (File.Exists(Path.Combine(root, "chrome.exe")) && File.Exists(marker))
            previous = File.ReadAllText(marker).Trim();
        bool reinstall = previous == Build.Version;
        Text("Intro", LegacyInstall.Detected ?
             "检测到当前用户安装的 BYOD Browser。安装成功后将移除旧版程序，保留登录信息和浏览器数据。" :
             previous == null ?
             "向导将为你安装 BYOD Browser。请点击“下一步”查看安装选项。" :
             (reinstall ? "这台电脑已安装相同版本的 BYOD Browser。" :
                          "检测到旧版 BYOD Browser，向导将更新浏览器。") +
             "\n安装会保留已有的登录信息和浏览器数据。");
        Text("Version", "版本  " + Build.Version);
        Text("Space", String.Format("所需空间约 {0:N0} MB", Math.Ceiling(Build.TotalBytes / 1048576.0)));
        Text("Location", root);
        Text("Summary", "BYOD Browser " + Build.Version + " 已安装到此电脑。\n你可以从开始菜单打开浏览器。");
        Control<CheckBox>("Launch").Visibility = launch ? Visibility.Visible : Visibility.Collapsed;
        Next.Click += (s, e) => Advance();
        Back.Click += (s, e) => ShowPage(0);
        Cancel.Click += (s, e) => Window.Close();
        Window.PreviewKeyDown += (s, e) => {
            if (e.Key == System.Windows.Input.Key.Escape) { e.Handled = true; Window.Close(); }
        };
        Window.Closed += (s, e) => {
            if (!attempted) SetupDiagnostics.Report(Phase.setup, Result.cancelled);
        };
        Window.Closing += (s, e) => {
            if (page == 2) {
                e.Cancel = true;
                if (!committing && !cancellation.IsCancellationRequested) {
                    cancellation.Cancel();
                    Cancel.IsEnabled = false;
                    Text("Status", "正在取消安装…");
                }
            }
        };
        ShowPage(0);
    }

    static Brush Color(string hex) { return (Brush)new BrushConverter().ConvertFromString(hex); }

    internal void ShowPage(int index)
    {
        page = index;
        var steps = Control<StackPanel>("Steps");
        steps.Children.Clear();
        for (int i = 0; i < Pages.Length; i++) {
            bool active = i == index, done = i < index;
            Control<FrameworkElement>(Pages[i]).Visibility = active ? Visibility.Visible : Visibility.Collapsed;
            Brush ink = active ? Brushes.White : Color(done ? "#B8F4EA" : "#C3D7F9");
            var row = new StackPanel { Orientation = Orientation.Horizontal };
            var badge = new Border {
                Width = 27, Height = 27, CornerRadius = new CornerRadius(14),
                BorderThickness = new Thickness(1), BorderBrush = ink,
                Background = active || done ? ink : Brushes.Transparent,
                Child = new TextBlock {
                    Text = done ? "\u2713" : (i + 1).ToString(),
                    FontFamily = new FontFamily(done ? "Segoe UI Symbol" : "Segoe UI"),
                    FontWeight = FontWeights.SemiBold, FontSize = 14,
                    Foreground = active || done ? Color("#10479B") : ink,
                    HorizontalAlignment = HorizontalAlignment.Center,
                    VerticalAlignment = VerticalAlignment.Center
                }
            };
            row.Children.Add(badge);
            row.Children.Add(new TextBlock {
                Text = Labels[i], FontSize = 15, Foreground = ink, Margin = new Thickness(13,0,0,0),
                VerticalAlignment = VerticalAlignment.Center,
                FontWeight = active ? FontWeights.SemiBold : FontWeights.Normal
            });
            steps.Children.Add(row);
            if (i < Pages.Length - 1)
                steps.Children.Add(new Border {
                    Background = Color(done ? "#8CDED4" : "#6688C5"), Width = 1, Height = 25,
                    Margin = new Thickness(13,4,0,4), HorizontalAlignment = HorizontalAlignment.Left
                });
        }
        Next.Content = index == 3 ? "完成" : index == 1 ?
            (previous == null ? "安装" : previous == Build.Version ? "重新安装" : "更新") : "下一步";
        Back.Visibility = index == 1 ? Visibility.Visible : Visibility.Collapsed;
        Next.Visibility = index == 2 ? Visibility.Collapsed : Visibility.Visible;
        Cancel.Visibility = index == 3 ? Visibility.Collapsed : Visibility.Visible;
        Cancel.IsEnabled = true;
        if (index != 2) Next.Focus();
    }

    internal void Progress(int value, string file)
    {
        if (value >= 93) {
            committing = true;
            Cancel.IsEnabled = false;
        }
        Text("Status", value >= 98 ? "正在创建快捷方式" : value >= 95 ? "正在更新程序文件" :
             value >= 93 ? "正在关闭 BYOD Browser" : "正在解压并校验文件");
        Text("Detail", file);
        Text("Percent", value + "%");
        Control<ProgressBar>("Meter").Value = value;
    }

    async void Advance()
    {
        if (page == 0) { ShowPage(1); return; }
        if (page == 3) {
            if (launch && Control<CheckBox>("Launch").IsChecked == true) {
                try {
                    Process.Start(new ProcessStartInfo(Path.Combine(root, "chrome.exe"), Browser.Arguments) {
                        WorkingDirectory = root, UseShellExecute = false
                    });
                } catch (Exception ex) {
                    SetupDiagnostics.Report(Phase.launch, SetupDiagnostics.Classify(ex));
                    MessageBox.Show(Window, "浏览器已安装，但启动失败。\n" + ex.Message,
                                    Browser.Name, MessageBoxButton.OK, MessageBoxImage.Warning);
                }
            }
            Window.Close();
            return;
        }
        if (page != 1) return;
        attempted = true;
        var timings = new SetupDiagnostics.Timings();
        SetupDiagnostics.Report(Phase.install, Result.started);
        var job = new MachineInstall();
        bool desktop = Control<CheckBox>("Desktop").IsChecked == true;
        cancellation = new CancellationTokenSource();
        committing = false;
        ShowPage(2);
        Progress(0, "");
        Text("Status", "正在等待 Windows 管理员授权");
        try {
            await Task.Run(() => job.Run(desktop, cancellation.Token, (percent, file) => {
                // The worker sends each stage boundary once, including zero
                // when elevation and worker startup have finished.
                if (percent == 0 || percent == 93 || percent == 95 || percent == 98)
                    timings.Next();
                Window.Dispatcher.Invoke(() => Progress(percent, file));
            }));
            timings.Next();
            Text("Status", "正在检查旧版快捷方式和程序文件");
            string cleanupError = null;
            try {
                await Task.Run(() => LegacyInstall.Cleanup());
            } catch (Exception ex) {
                cleanupError = ex.Message;
            }
            SetupDiagnostics.Report(Phase.install, Result.completed, timings);
            if (cleanupError != null) {
                MessageBox.Show(Window, "新版已安装。旧版未能完全清理，请从新安装目录启动浏览器。\n" +
                    root + "\n" + cleanupError, Browser.Name, MessageBoxButton.OK, MessageBoxImage.Warning);
            }
            Progress(100, "");
            ShowPage(3);
        } catch (OperationCanceledException) {
            SetupDiagnostics.Report(Phase.install, Result.cancelled, timings);
            ShowPage(1);
        } catch (Exception ex) {
            SetupDiagnostics.Report(job.Phase, job.Failure ?? SetupDiagnostics.Classify(ex), timings);
            ShowPage(1);
            MessageBox.Show(Window, ex.Message, "安装未完成", MessageBoxButton.OK, MessageBoxImage.Error);
        } finally {
            cancellation.Dispose();
        }
    }

    [STAThread]
    public static int Main(string[] args)
    {
        if (args.Length > 0 && args[0] == "--install-machine")
            return MachineInstall.Worker(args);
        bool smoke = args.Length == 1 && args[0] == "--test-install";
        try {
            if (args.Length != 0 && !smoke) return 2;
            if (!smoke) SetupDiagnostics.Report(Phase.setup, Result.started);
            using (var mutex = new Mutex(false, @"Local\BitPrecise.BYOD.Browser.Setup")) {
                if (!mutex.WaitOne(0)) {
                    if (!smoke) {
                        SetupDiagnostics.Report(Phase.setup, Result.in_use);
                        MessageBox.Show("另一个安装程序正在运行。", Browser.Name);
                    }
                    return 3;
                }
                if (smoke) {
                    string folder = Path.GetFullPath(Environment.GetEnvironmentVariable("LOCALAPPDATA"));
                    if (!String.Equals(Path.GetDirectoryName(folder), Path.GetTempPath().TrimEnd('\\'),
                                       StringComparison.OrdinalIgnoreCase) ||
                        !Path.GetFileName(folder).StartsWith("byod-installer-smoke-", StringComparison.Ordinal))
                        return 4;
                    Browser.CheckDirectory(folder);
                    var job = new Install(Path.Combine(folder, Browser.Name), true, true);
                    job.Run(CancellationToken.None, (percent, file) => {});
                    return 0;
                }
                var wizard = new Wizard(Browser.Destination);
                wizard.Window.ShowDialog();
                return 0;
            }
        } catch (Exception ex) {
            if (smoke) Console.Error.WriteLine(ex);
            else {
                SetupDiagnostics.Report(Phase.setup, SetupDiagnostics.Classify(ex));
                MessageBox.Show(ex.Message, "无法启动安装向导", MessageBoxButton.OK, MessageBoxImage.Error);
            }
            return 1;
        } finally {
            if (!smoke) SetupDiagnostics.FlushAfterClose();
        }
    }
}
