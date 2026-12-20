using System;
using System.Collections.Generic;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Principal;
using System.Text;
using System.Threading;

internal static class Browser
{
    internal const string Name = "BYOD Browser";
    internal const string InstallationFile = "byod-installation.id";
    internal const string Arguments = "--no-first-run --no-default-browser-check \"grips://exam.cs.ac.cn/\"";
    internal const string UninstallKey = @"Software\Microsoft\Windows\CurrentVersion\Uninstall\BYOD Browser";
    internal const string MachineMutex = @"Global\BitPrecise.BYOD.Browser.Machine";
    internal static readonly string Destination = Folder(Environment.SpecialFolder.ProgramFiles);

    internal static string Folder(Environment.SpecialFolder parent)
    {
        string path = Environment.GetFolderPath(parent);
        if (String.IsNullOrEmpty(path)) throw new IOException("无法定位 Windows 程序目录。");
        return Path.Combine(path, Name);
    }

    internal static bool IsAdministrator
    {
        get {
            using (var identity = WindowsIdentity.GetCurrent())
                return new WindowsPrincipal(identity).IsInRole(WindowsBuiltInRole.Administrator);
        }
    }

    internal static Stream Resource(string name)
    {
        Stream stream = Assembly.GetExecutingAssembly().GetManifestResourceStream(name);
        if (stream == null) throw new InvalidDataException("缺少安装资源 " + name);
        return stream;
    }

    internal static string Link(string folder)
    {
        if (String.IsNullOrEmpty(folder)) throw new IOException("无法定位快捷方式目录。");
        return Path.Combine(folder, Name + ".lnk");
    }

    internal static bool IsOurLink(string path, string root)
    {
        if (!File.Exists(path)) return false;
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        dynamic shortcut = shell.CreateShortcut(path);
        return String.Equals(shortcut.TargetPath, Path.Combine(root, "chrome.exe"),
                             StringComparison.OrdinalIgnoreCase);
    }

    internal static void RemoveLink(Environment.SpecialFolder folder, string root)
    {
        string link = Link(Environment.GetFolderPath(folder));
        if (IsOurLink(link, root)) File.Delete(link);
    }

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    static extern void SHChangeNotify(int eventId, int flags, IntPtr item1, IntPtr item2);

    [DllImport("shell32.dll", CharSet = CharSet.Unicode)]
    static extern void SHChangeNotify(int eventId, int flags, string item1, IntPtr item2);

    internal static void RefreshShellIcons(params string[] updatedPaths)
    {
        try {
            // SHCNE_ASSOCCHANGED (0x08000000), SHCNF_IDLIST (0x0000) flushes Explorer's icon cache.
            SHChangeNotify(0x08000000, 0x0000, IntPtr.Zero, IntPtr.Zero);
            if (updatedPaths != null) {
                foreach (string path in updatedPaths) {
                    if (!String.IsNullOrEmpty(path) && File.Exists(path)) {
                        // SHCNE_UPDATEITEM (0x00002000), SHCNF_PATHW (0x0005) updates Win11 Start/taskbar/desktop items.
                        SHChangeNotify(0x00002000, 0x0005, path, IntPtr.Zero);
                    }
                }
            }
        } catch {
            // Best-effort shell cache notification; never fail installation or uninstallation.
        }
    }

    // Both inventories come from the running binary, never from a previous
    // installation. Leave profiles, other files and non-empty directories alone.
    internal static void RemoveFiles(string root, IEnumerable<string> inventory)
    {
        CheckDirectory(root);
        var dirs = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
        foreach (string name in inventory) {
            string path = FilePath(root, name);
            if (File.Exists(path)) File.Delete(path);
            for (string dir = Path.GetDirectoryName(path); dir != root; dir = Path.GetDirectoryName(dir))
                dirs.Add(dir);
        }
        var ordered = new List<string>(dirs);
        ordered.Sort((a, b) => b.Length.CompareTo(a.Length));
        foreach (var dir in ordered) {
            try { Directory.Delete(dir, false); } catch (IOException) {}
        }
    }

    // Check the actual executable behind the handle. Other Chrome installs can
    // be running at the same time, including the user's regular Google Chrome.
    [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)]
    static extern bool QueryFullProcessImageName(IntPtr process, int flags,
                                                  StringBuilder path, ref int length);

    internal static void CloseBrowser(string root)
    {
        string exe = Path.Combine(root, "chrome.exe");
        if (!File.Exists(exe)) return;
        for (int attempt = 0; attempt < 16; attempt++) {
            bool found = false;
            foreach (Process p in Process.GetProcessesByName("chrome")) {
                using (p) {
                    bool matched = false;
                    try {
                        var path = new StringBuilder(32768);
                        int size = path.Capacity;
                        if (!QueryFullProcessImageName(p.Handle, 0, path, ref size) ||
                            !String.Equals(path.ToString(), exe, StringComparison.OrdinalIgnoreCase))
                            continue;
                        found = matched = true;
                        if (attempt == 0) p.CloseMainWindow();
                        if (attempt >= 8 && !p.HasExited) p.Kill();
                    } catch (InvalidOperationException) {
                        // The process exited while we were checking its path.
                    } catch (Win32Exception ex) {
                        if (matched && attempt == 15)
                            throw new IOException("无法关闭 BYOD Browser，进程号 " + p.Id, ex);
                    }
                }
            }
            if (!found) return;
            Thread.Sleep(250);
        }
        throw new IOException("请先关闭正在运行的 BYOD Browser，再重试。");
    }

    internal static void CheckDirectory(string path)
    {
        if (Directory.Exists(path) &&
            (File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
            throw new IOException("安装目录含有重定向链接，已停止操作。\n" + path);
    }

    internal static string FilePath(string root, string relative)
    {
        CheckDirectory(root);
        string[] parts = relative.Replace('\\', '/').Split('/');
        if (String.Equals(parts[0], "User Data", StringComparison.OrdinalIgnoreCase))
            throw new InvalidDataException("安装包不能写入浏览器用户数据。");
        string path = root;
        foreach (string part in parts) {
            if (String.IsNullOrWhiteSpace(part) || part.EndsWith(".") || part.EndsWith(" ") ||
                part.IndexOfAny(Path.GetInvalidFileNameChars()) >= 0)
                throw new InvalidDataException("安装包中的文件名无效。");
            path = Path.Combine(path, part);
            CheckDirectory(path);
        }
        return path;
    }
}
