using System;
using System.Collections.Generic;
using System.IO;
using System.Reflection;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Win32;

internal static class Uninstall
{
    static IEnumerable<string> Inventory()
    {
        using (var list = new StreamReader(Browser.Resource("InstalledFiles.txt"))) {
            string name;
            while ((name = list.ReadLine()) != null) yield return name;
        }
    }

    [STAThread]
    public static int Main()
    {
        string root = Browser.Destination;
        string self = Assembly.GetExecutingAssembly().Location;
        if (!Browser.IsAdministrator ||
            !String.Equals(self, Path.Combine(root, "Uninstall.exe"), StringComparison.OrdinalIgnoreCase))
            return 2;
        try {
            using (var mutex = new Mutex(false, Browser.MachineMutex)) {
                if (!mutex.WaitOne(0)) throw new IOException("另一个安装程序正在运行。");
                if (MessageBox.Show("确定为所有用户卸载 BYOD Browser 吗？\n\n浏览器将关闭，程序和公共快捷方式将被移除。每位用户的浏览器数据都会保留。",
                    "卸载 BYOD Browser", MessageBoxButtons.YesNo, MessageBoxIcon.Question,
                    MessageBoxDefaultButton.Button2) != DialogResult.Yes) return 0;
                Browser.CheckDirectory(root);
                Browser.CloseBrowser(root);
                Browser.RemoveFiles(root, Inventory());
                File.Delete(Path.Combine(root, Browser.InstallationFile));
                Browser.RemoveLink(Environment.SpecialFolder.CommonDesktopDirectory, root);
                Browser.RemoveLink(Environment.SpecialFolder.CommonPrograms, root);
                Registry.LocalMachine.DeleteSubKey(Browser.UninstallKey, false);
                Browser.RefreshShellIcons();
                // An executable cannot unlink its own image on Windows. Move
                // the small helper to the user's temporary files if possible.
                try { File.Move(self, Path.Combine(Path.GetTempPath(), Guid.NewGuid().ToString("N") + ".tmp")); }
                catch (IOException) {} catch (UnauthorizedAccessException) {}
                try { Directory.Delete(root, false); } catch (IOException) {}
                MessageBox.Show("BYOD Browser 已卸载。浏览器数据已保留。", Browser.Name);
                return 0;
            }
        } catch (Exception ex) {
            MessageBox.Show(ex.Message, "卸载未完成", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
