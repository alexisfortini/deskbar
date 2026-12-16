using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

internal static class DeskbarLauncher
{
    private static string QuoteArg(string arg)
    {
        if (arg.Length > 0 && arg.IndexOfAny(new[] { ' ', '\t', '"' }) == -1)
        {
            return arg;
        }
        return "\"" + arg.Replace("\\", "\\\\").Replace("\"", "\\\"") + "\"";
    }

    [STAThread]
    private static int Main(string[] args)
    {
        string baseDir = AppDomain.CurrentDomain.BaseDirectory;
        string pythonw = Path.Combine(baseDir, ".venv", "Scripts", "pythonw.exe");
        if (!File.Exists(pythonw))
        {
            MessageBox.Show(
                "Could not find .venv\\Scripts\\pythonw.exe in:\n" + baseDir,
                "Deskbar",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error);
            return 1;
        }

        var parts = new List<string> { "-B", "-m", "deskbar" };
        bool waitExit = false;
        foreach (string arg in args)
        {
            if (string.Equals(arg, "--boot-light", StringComparison.Ordinal))
            {
                waitExit = true;
            }
            parts.Add(QuoteArg(arg));
        }

        var psi = new ProcessStartInfo
        {
            FileName = pythonw,
            Arguments = string.Join(" ", parts),
            WorkingDirectory = baseDir,
            UseShellExecute = false,
            CreateNoWindow = true,
        };

        try
        {
            using (Process process = Process.Start(psi))
            {
                if (waitExit && process != null)
                {
                    process.WaitForExit();
                    return process.ExitCode;
                }
            }
            return 0;
        }
        catch (Exception ex)
        {
            MessageBox.Show("Could not launch Deskbar:\n" + ex.Message, "Deskbar", MessageBoxButtons.OK, MessageBoxIcon.Error);
            return 1;
        }
    }
}
