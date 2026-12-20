using System;
using System.ComponentModel;
using System.Diagnostics;
using System.IO;
using System.IO.Pipes;
using System.Reflection;
using System.Security.AccessControl;
using System.Security.Principal;
using System.Threading;

// Keep the wizard in the original user's session. Only this worker needs UAC.
// The worker always uses its own embedded payload and the system known folders.
// The pipe reports progress and accepts only a cancellation flag.
internal sealed class MachineInstall
{
    const string Prefix = "BitPrecise.BYOD.Setup.";
    const int Done = -1, Failed = -2, Cancelled = -3;
    internal SetupDiagnostics.Phase Phase = SetupDiagnostics.Phase.install;
    internal SetupDiagnostics.Result? Failure;

    internal static int Worker(string[] args)
    {
        Guid id, installation;
        if (args.Length != 4 || !Guid.TryParseExact(args[1], "N", out id) ||
            !Guid.TryParseExact(args[3], "N", out installation) ||
            (args[2] != "desktop" && args[2] != "menu") || !Browser.IsAdministrator)
            return 2;
        try {
            using (var pipe = new NamedPipeClientStream(".", Prefix + id.ToString("N"),
                    PipeDirection.InOut, PipeOptions.None, TokenImpersonationLevel.Anonymous)) {
                pipe.Connect(15000);
                var output = new BinaryWriter(pipe);
                var input = new BinaryReader(pipe);
                var job = new Install(Browser.Destination, args[2] == "desktop", false, installation);
                try {
                    using (var mutex = new Mutex(false, Browser.MachineMutex)) {
                        if (!mutex.WaitOne(0)) throw new IOException("另一个安装或卸载程序正在运行。");
                        job.Run(CancellationToken.None, (percent, file) => {
                            output.Write(percent);
                            output.Write(file);
                            output.Flush();
                            if (input.ReadBoolean() && percent <= 93)
                                throw new OperationCanceledException();
                        });
                    }
                    output.Write(Done);
                    return 0;
                } catch (OperationCanceledException) {
                    output.Write(Cancelled);
                    return 3;
                } catch (Exception ex) {
                    output.Write(Failed);
                    output.Write((int)job.Phase);
                    output.Write((int)SetupDiagnostics.Classify(ex));
                    output.Write(ex.Message);
                    return 1;
                }
            }
        } catch (IOException) { return 1; }
          catch (UnauthorizedAccessException) { return 1; }
          catch (TimeoutException) { return 1; }
    }

    internal void Run(bool desktop, CancellationToken cancel, Action<int,string> report)
    {
        string id = Guid.NewGuid().ToString("N");
        var security = new PipeSecurity();
        using (var identity = WindowsIdentity.GetCurrent())
            security.AddAccessRule(new PipeAccessRule(identity.User, PipeAccessRights.FullControl,
                                                       AccessControlType.Allow));
        // Standard users can supply a different administrator's credentials.
        security.AddAccessRule(new PipeAccessRule(new SecurityIdentifier(
            WellKnownSidType.BuiltinAdministratorsSid, null), PipeAccessRights.FullControl, AccessControlType.Allow));
        using (var pipe = new NamedPipeServerStream(Prefix + id, PipeDirection.InOut, 1,
                PipeTransmissionMode.Byte, PipeOptions.Asynchronous, 4096, 4096, security)) {
            var start = new ProcessStartInfo(Assembly.GetExecutingAssembly().Location,
                "--install-machine " + id + (desktop ? " desktop " : " menu ") + SetupDiagnostics.Installation) {
                WorkingDirectory = Environment.SystemDirectory, UseShellExecute = true, Verb = "runas"
            };
            Process worker;
            try { worker = Process.Start(start); }
            catch (Win32Exception ex) {
                if (ex.NativeErrorCode == 1223) throw new OperationCanceledException();
                throw;
            }
            using (worker) {
                var connect = pipe.BeginWaitForConnection(null, null);
                if (!connect.AsyncWaitHandle.WaitOne(30000))
                    throw new IOException("无法连接安装进程。请重试。");
                pipe.EndWaitForConnection(connect);
                var input = new BinaryReader(pipe);
                var output = new BinaryWriter(pipe);
                for (;;) {
                    int value = input.ReadInt32();
                    if (value == Cancelled) throw new OperationCanceledException();
                    if (value == Failed) {
                        Phase = (SetupDiagnostics.Phase)input.ReadInt32();
                        Failure = (SetupDiagnostics.Result)input.ReadInt32();
                        throw new IOException(input.ReadString());
                    }
                    if (value == Done) return;
                    report(value, input.ReadString());
                    output.Write(cancel.IsCancellationRequested);
                    output.Flush();
                }
            }
        }
    }
}
