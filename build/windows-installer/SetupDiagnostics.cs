using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Globalization;
using System.IO;
using System.Net;
using System.Text;
using System.Threading.Tasks;

// Fixed wire vocabulary. Never serialize exceptions, file names, machine or
// account details. Only the installer calls this, never the smoke installer.
internal static class SetupDiagnostics
{
    const string Endpoint = "https://exam.cs.ac.cn/v1/browser/diagnostics/startup";
    // A fresh, non-authenticating installation handle. The worker commits it
    // with the runtime so failed upgrades cannot replace the previous handle.
    internal static readonly string Installation = Guid.NewGuid().ToString("N");
    static Task delivery = Task.FromResult(0);
    // Accessed only by the ordered delivery tasks. Never persist this handle.
    static string trace;
    static int sent;
    internal enum Phase { setup, install, extract, close_browser, replace, shortcuts, launch }
    internal enum Result { started, completed, cancelled, failed, access_denied, disk_full, invalid_package, in_use }

    internal static Result Classify(Exception error)
    {
        if (error is UnauthorizedAccessException) return Result.access_denied;
        if (error is InvalidDataException) return Result.invalid_package;
        if (error is IOException) {
            int code = error.HResult & 65535;
            if (code == 32 || code == 33) return Result.in_use;
            if (code == 112 || code == 39) return Result.disk_full;
        }
        return Result.failed;
    }

    // Each click creates a separate monotonic timer. Values are durations,
    // never wall-clock times. A failed attempt sends just the executed prefix.
    internal sealed class Timings
    {
        readonly Stopwatch clock = Stopwatch.StartNew();
        readonly List<int> durations = new List<int>(6);
        long last;

        internal void Next()
        {
            long now = clock.ElapsedMilliseconds;
            durations.Add((int)Math.Min(3600001L, Math.Max(1L, now - last)));
            last = now;
        }

        internal string Finish()
        {
            Next();
            long total = 0;
            foreach (int value in durations) total += value;
            if (total > 3600000 || durations.Count > 6) return "";
            return ",\"timings_ms\":[" + String.Join(",", durations.ConvertAll(
                value => value.ToString(CultureInfo.InvariantCulture))) + "]";
        }
    }

    internal static string Body(Phase stage, Result reason, Timings timings = null)
    {
        return "{\"schema\":1,\"component\":\"installer\",\"stage\":\"" + stage +
               "\",\"reason\":\"" + reason + "\",\"browser_version\":\"" + Build.Version + "\"" +
               (timings == null ? "" : timings.Finish()) + "}";
    }

    internal static void Report(Phase stage, Result reason, Timings timings = null)
    {
        if (++sent > 16) return;
        try {
            // Capture the final duration before waiting for any network I/O.
            byte[] payload = Encoding.ASCII.GetBytes(Body(stage, reason, timings));
            // Keep lifecycle events ordered. All network I/O runs off the GUI thread.
            delivery = delivery.ContinueWith(_ => {
                try {
                    ServicePointManager.SecurityProtocol |= SecurityProtocolType.Tls12;
                    var request = (HttpWebRequest)WebRequest.Create(Endpoint);
                    request.Method = "POST";
                    request.ContentType = "application/json";
                    request.Headers["X-BYOD-Setup"] = "2";
                    request.Headers["X-BYOD-Installation"] = Installation;
                    if (trace != null) request.Headers["X-BYOD-Setup-Trace"] = trace;
                    request.AllowAutoRedirect = false;
                    request.UseDefaultCredentials = false;
                    request.Timeout = request.ReadWriteTimeout = 3500;
                    request.ContentLength = payload.Length;
                    using (var stream = request.GetRequestStream())
                        stream.Write(payload, 0, payload.Length);
                    using (var response = request.GetResponse()) {
                        Guid issued;
                        if (Guid.TryParseExact(response.Headers["X-BYOD-Setup-Trace"], "N", out issued))
                            trace = issued.ToString("N");
                    }
                } catch (WebException error) {
                    if (error.Response != null) error.Response.Close();
                } catch (Exception) {}
            }, TaskScheduler.Default);
        } catch (Exception) {}
    }

    internal static void FlushAfterClose()
    {
        // Only after the wizard has closed. Never block the install or launch.
        try { delivery.Wait(1500); } catch (Exception) {}
    }
}
