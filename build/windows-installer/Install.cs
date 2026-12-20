using System;
using System.Collections.Generic;
using System.IO;
using System.IO.Compression;
using Microsoft.Win32;
using System.Security.AccessControl;
using System.Security.Cryptography;
using System.Security.Principal;
using System.Threading;

internal sealed class Install
{
    internal SetupDiagnostics.Phase Phase = SetupDiagnostics.Phase.install;
    readonly string root;
    readonly bool desktop;
    readonly bool isolated;
    readonly Guid installation;
    readonly Stack<Action> undo = new Stack<Action>();
    readonly List<string> backups = new List<string>();
    readonly HashSet<string> folders = new HashSet<string>(StringComparer.OrdinalIgnoreCase);

    internal Install(string destination, bool desktopShortcut, bool test, Guid installation = default(Guid))
    {
        root = destination;
        desktop = desktopShortcut;
        isolated = test;
        this.installation = installation;
    }

    static void AllowSandbox(string path, bool inherit)
    {
        var acl = Directory.GetAccessControl(path);
        foreach (string sid in new[] { "S-1-15-2-1", "S-1-15-2-2" }) {
            acl.AddAccessRule(new FileSystemAccessRule(new SecurityIdentifier(sid),
                FileSystemRights.ReadAndExecute,
                inherit ? InheritanceFlags.ContainerInherit | InheritanceFlags.ObjectInherit :
                          InheritanceFlags.None,
                PropagationFlags.None, AccessControlType.Allow));
        }
        Directory.SetAccessControl(path, acl);
    }

    void PrepareFolder(string path)
    {
        if (!folders.Add(path)) return;
        if (path != root) PrepareFolder(Path.GetDirectoryName(path));
        Browser.CheckDirectory(path);
        if (!Directory.Exists(path)) {
            Directory.CreateDirectory(path);
            undo.Push(() => Directory.Delete(path, false));
        }
        // Only this directory. In particular, never apply package permissions
        // recursively to the existing Chromium profile.
        AllowSandbox(path, false);
    }

    // Same-volume renames keep the previously installed version recoverable
    // until every runtime file and shortcut has been replaced.
    void Backup(string path)
    {
        if (!File.Exists(path)) return;
        if ((File.GetAttributes(path) & FileAttributes.ReparsePoint) != 0)
            throw new IOException("无法替换链接文件。\n" + path);
        string backup = path + "." + Guid.NewGuid().ToString("N") + ".bak";
        for (int i = 0; ; i++) {
            try { File.Move(path, backup); break; }
            catch (IOException ex) {
                if (i >= 10) throw new IOException("无法替换文件，请关闭占用它的程序后重试。\n" + path, ex);
                Thread.Sleep(250);
            }
        }
        backups.Add(backup);
        undo.Push(() => File.Move(backup, path));
    }

    string Shortcut(Environment.SpecialFolder folder, bool create)
    {
        string directory = isolated ? Path.Combine(Path.GetDirectoryName(root), folder.ToString()) :
                                      Environment.GetFolderPath(folder);
        string link = Browser.Link(directory);
        if (File.Exists(link) && !Browser.IsOurLink(link, root)) {
            if (create) throw new IOException("已有同名快捷方式指向其他程序。\n" + link);
            return null;
        }
        Backup(link);
        if (!create) return null;
        Directory.CreateDirectory(directory);
        undo.Push(() => File.Delete(link));
        dynamic shell = Activator.CreateInstance(Type.GetTypeFromProgID("WScript.Shell", true));
        dynamic shortcut = shell.CreateShortcut(link);
        shortcut.TargetPath = Path.Combine(root, "chrome.exe");
        shortcut.Arguments = Browser.Arguments;
        shortcut.WorkingDirectory = root;
        shortcut.IconLocation = shortcut.TargetPath + ",0";
        shortcut.Description = Browser.Name;
        shortcut.Save();
        return link;
    }

    void Register()
    {
        var values = new Dictionary<string, object> {
            { "DisplayName", Browser.Name }, { "DisplayVersion", Build.Version },
            { "Publisher", "Bit Precise, LLC" }, { "InstallLocation", root },
            { "DisplayIcon", Path.Combine(root, "chrome.exe") + ",0" },
            { "UninstallString", "\"" + Path.Combine(root, "Uninstall.exe") + "\"" },
            { "EstimatedSize", (int)(Build.TotalBytes / 1024) },
            { "NoModify", 1 }, { "NoRepair", 1 }
        };
        using (var current = Registry.LocalMachine.OpenSubKey(Browser.UninstallKey)) {
            if (current == null) undo.Push(() => Registry.LocalMachine.DeleteSubKey(Browser.UninstallKey, false));
        }
        using (var key = Registry.LocalMachine.CreateSubKey(Browser.UninstallKey)) {
            foreach (var pair in values) {
                string name = pair.Key;
                object prior = key.GetValue(name);
                undo.Push(() => {
                    using (var old = Registry.LocalMachine.OpenSubKey(Browser.UninstallKey, true)) {
                        if (prior == null) old.DeleteValue(name, false);
                        else old.SetValue(name, prior);
                    }
                });
                key.SetValue(name, pair.Value);
            }
        }
    }

    static List<string> Extract(string stage, CancellationToken cancel, Action<int,string> report)
    {
        var files = new List<string>();
        var hashes = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        using (var reader = new StreamReader(Browser.Resource("Files.sha256"))) {
            string line;
            while ((line = reader.ReadLine()) != null)
                hashes.Add(line.Substring(66), line.Substring(0, 64));
        }
        using (var stream = Browser.Resource("ByodPayload.zip"))
        using (var zip = new ZipArchive(stream, ZipArchiveMode.Read)) {
            byte[] buffer = new byte[1024 * 1024];
            long copied = 0;
            int last = 0;
            foreach (var entry in zip.Entries) {
                string name = entry.FullName;
                string path = Browser.FilePath(stage, name);
                string expected;
                if (!hashes.TryGetValue(name, out expected))
                    throw new InvalidDataException("安装包中的文件清单不匹配。");
                hashes.Remove(name);
                Directory.CreateDirectory(Path.GetDirectoryName(path));
                using (var source = entry.Open())
                using (var output = new FileStream(path, FileMode.CreateNew, FileAccess.Write, FileShare.Read))
                using (var sha = SHA256.Create()) {
                    int length;
                    while ((length = source.Read(buffer, 0, buffer.Length)) > 0) {
                        cancel.ThrowIfCancellationRequested();
                        output.Write(buffer, 0, length);
                        sha.TransformBlock(buffer, 0, length, buffer, 0);
                        copied += length;
                        int percent = (int)(copied * 92 / Build.TotalBytes);
                        if (percent != last) report(last = percent, entry.Name);
                    }
                    sha.TransformFinalBlock(buffer, 0, 0);
                    if (!String.Equals(BitConverter.ToString(sha.Hash).Replace("-", ""), expected,
                                       StringComparison.OrdinalIgnoreCase))
                        throw new InvalidDataException("文件校验失败，请重新下载安装包。\n" + name);
                }
                files.Add(name);
            }
            if (hashes.Count != 0 || copied != Build.TotalBytes)
                throw new InvalidDataException("安装文件不完整，请重新下载安装包。");
        }
        return files;
    }

    internal void Run(CancellationToken cancel, Action<int,string> report)
    {
        if (!isolated && (root != Browser.Destination || !Browser.IsAdministrator))
            throw new UnauthorizedAccessException("为所有用户安装需要管理员权限。");
        string stage = Path.Combine(Path.GetDirectoryName(root), ".byod-install-" + Guid.NewGuid().ToString("N"));
        try {
            if (new DriveInfo(Path.GetPathRoot(root)).AvailableFreeSpace < Build.TotalBytes + 32 * 1024 * 1024)
                throw new IOException("磁盘可用空间不足，请清理后再试。", unchecked((int)0x80070070));
            Directory.CreateDirectory(stage);
            AllowSandbox(stage, true);
            Phase = SetupDiagnostics.Phase.extract;
            report(0, "");
            var files = Extract(stage, cancel, report);
            if (!isolated && installation != Guid.Empty) {
                File.WriteAllText(Path.Combine(stage, Browser.InstallationFile),
                                  installation.ToString("N"), System.Text.Encoding.ASCII);
                files.Add(Browser.InstallationFile);
            }
            report(93, "");
            cancel.ThrowIfCancellationRequested();
            Browser.CheckDirectory(root);
            Phase = SetupDiagnostics.Phase.close_browser;
            Browser.CloseBrowser(root);
            Phase = SetupDiagnostics.Phase.replace;
            report(95, "");
            PrepareFolder(root);
            foreach (string name in files) {
                string path = Browser.FilePath(root, name);
                PrepareFolder(Path.GetDirectoryName(path));
                Backup(path);
                File.Move(Browser.FilePath(stage, name), path);
                undo.Push(() => File.Delete(path));
            }
            foreach (var legacy in new[] { "install.cmd", "install-progress.ps1",
                                           "start-byod-exam.cmd", "uninstall-byod-browser.cmd" })
                Backup(Path.Combine(root, legacy));
            Phase = SetupDiagnostics.Phase.shortcuts;
            report(98, "");
            string menuLink = Shortcut(Environment.SpecialFolder.CommonPrograms, true);
            string desktopLink = Shortcut(Environment.SpecialFolder.CommonDesktopDirectory, desktop);
            if (!isolated) Register();
            undo.Clear();
            foreach (var path in backups) {
                try { File.Delete(path); } catch (IOException) {} catch (UnauthorizedAccessException) {}
            }
            if (!isolated) Browser.RefreshShellIcons(Path.Combine(root, "chrome.exe"), menuLink, desktopLink);
        } catch (Exception error) {
            var failures = new List<string>();
            while (undo.Count > 0) {
                try { undo.Pop()(); } catch (Exception ex) { failures.Add(ex.Message); }
            }
            if (failures.Count != 0)
                throw new IOException(error.Message + "\n部分文件未能还原。\n" + failures[0], error);
            throw;
        } finally {
            try { Directory.Delete(stage, true); } catch (IOException) {} catch (UnauthorizedAccessException) {}
        }
    }
}
