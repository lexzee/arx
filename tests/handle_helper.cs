using System;
using System.IO;
using System.Threading;

// Compiled by tests/manual_windows_release.ps1.  The GUI launches this program
// through Open with..., passing the mounted file as its only argument.
public static class ArxHandleHelper
{
    private static void WriteSignal(string path, string value)
    {
        if (!String.IsNullOrEmpty(path))
        {
            File.WriteAllText(path, value);
        }
    }

    public static int Main(string[] args)
    {
        string ready = Environment.GetEnvironmentVariable("ARX_TEST_READY");
        string release = Environment.GetEnvironmentVariable("ARX_TEST_RELEASE");
        string done = Environment.GetEnvironmentVariable("ARX_TEST_DONE");
        string error = Environment.GetEnvironmentVariable("ARX_TEST_ERROR");
        try
        {
            if (args.Length != 1)
            {
                throw new ArgumentException("Expected one mounted file path");
            }
            using (FileStream stream = new FileStream(
                args[0], FileMode.Open, FileAccess.ReadWrite, FileShare.None))
            {
                WriteSignal(ready, "ready");
                // Do not leave an orphaned exclusive handle if the harness
                // crashes.  The harness normally releases this file sooner.
                for (int attempt = 0;
                    attempt < 600 && !File.Exists(release);
                    attempt++)
                {
                    Thread.Sleep(100);
                }
            }
            WriteSignal(done, "closed");
            return 0;
        }
        catch (Exception ex)
        {
            WriteSignal(error, ex.ToString());
            WriteSignal(done, "error");
            return 1;
        }
    }
}
