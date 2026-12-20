using System;
using System.Collections.Generic;
using System.IO;
using Microsoft.Win32;

// Runs only in the original, non-elevated wizard, after the machine installation
// has committed. Never run an old uninstaller or use paths supplied by HKCU.
internal static class LegacyInstall
{
    static readonly string Root = Browser.Folder(Environment.SpecialFolder.LocalApplicationData);

    internal static bool Detected
    {
        get {
            return !Browser.IsAdministrator &&
                File.Exists(Path.Combine(Root, "byod-browser.version")) &&
                File.Exists(Path.Combine(Root, "byod-build-manifest.json")) &&
                File.Exists(Path.Combine(Root, "chrome.exe"));
        }
    }

    static IEnumerable<string> Inventory()
    {
        using (var reader = new StreamReader(Browser.Resource("Files.sha256"))) {
            string line;
            while ((line = reader.ReadLine()) != null)
                yield return line.Substring(66);
        }
        yield return "install.cmd";
        yield return "install-progress.ps1";
        yield return "start-byod-exam.cmd";
        yield return "uninstall-byod-browser.cmd";
    }

    internal static void Cleanup()
    {
        if (Browser.IsAdministrator) return;
        Browser.CheckDirectory(Root);
        if (Detected) Browser.CloseBrowser(Root);
        Browser.RemoveLink(Environment.SpecialFolder.DesktopDirectory, Root);
        Browser.RemoveLink(Environment.SpecialFolder.Programs, Root);
        if (!Detected) return;
        Browser.RemoveFiles(Root, Inventory());
        using (var key = Registry.CurrentUser.OpenSubKey(Browser.UninstallKey)) {
            if (key == null || !String.Equals(key.GetValue("InstallLocation") as string, Root,
                                              StringComparison.OrdinalIgnoreCase)) return;
        }
        Registry.CurrentUser.DeleteSubKey(Browser.UninstallKey, false);
    }
}
