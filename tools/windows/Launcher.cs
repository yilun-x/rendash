// Rendash Windows GUI launcher. Build with tools/build_launcher.py.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Runtime.InteropServices;

[assembly: AssemblyTitle("Rendash")]
[assembly: AssemblyProduct("Rendash")]
[assembly: AssemblyDescription("Rendash render node")]
[assembly: AssemblyVersion("0.4.1.0")]

internal static class Launcher {
    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int MessageBox(IntPtr hwnd, string text, string title, uint flags);

    static int Error(string text) {
        MessageBox(IntPtr.Zero, text, "Rendash", 0x10010);
        return 1;
    }

    // Use absolute paths. Do not search the extracted program folder for Python.
    static IEnumerable<string> Interpreters() {
        string programs = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                       "Programs", "Python");
        yield return Path.Combine(programs, "Launcher", "py.exe");
        yield return Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.Windows), "py.exe");
        foreach (string name in new [] {"py.exe", "python.exe"}) {
            foreach (string entry in (Environment.GetEnvironmentVariable("PATH") ?? "").Split(';')) {
                string folder = entry.Trim().Trim('"');
                if (folder.Length < 3 || folder[1] != ':' || folder[2] != '\\' ||
                    folder.IndexOfAny(Path.GetInvalidPathChars()) >= 0) continue;
                if (name == "python.exe" && folder.TrimEnd('\\').EndsWith("\\WindowsApps", StringComparison.OrdinalIgnoreCase))
                    continue; // Skip the Microsoft Store install prompt.
                yield return Path.Combine(folder, name);
            }
        }
        foreach (string folder in new [] {programs, Environment.GetFolderPath(Environment.SpecialFolder.ProgramFiles)})
            for (int v = 16; v >= 10; --v)
                yield return Path.Combine(folder, "Python3" + v, "python.exe");
    }

    static Process Start(string python, string arguments, bool probe = false) {
        string options = Path.GetFileName(python) == "py.exe" ? "-3 " : "";
        return Process.Start(new ProcessStartInfo {
            FileName = python, Arguments = options + "-E -s " + arguments,
            WorkingDirectory = AppDomain.CurrentDomain.BaseDirectory,
            UseShellExecute = false, CreateNoWindow = true, RedirectStandardOutput = probe
        });
    }

    static int Main(string[] args) {
        string mode = args.Length == 0 ? "tray" : args[0] == "--login" ? "login" :
                      args[0] == "--settings" ? "setup --check-only" : null;
        if (mode == "login" && args.Length == 2 && Path.IsPathRooted(args[1]) &&
            args[1].EndsWith(".json", StringComparison.OrdinalIgnoreCase))
            mode += " --config \"" + args[1] + "\"";
        else if (mode == null || args.Length > 1)
            return Error("Open Rendash.exe directly to start the render node.");
        if (!File.Exists(Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "rendash_node", "__main__.py")))
            return Error("Extract the entire Rendash ZIP to a permanent folder. Keep Rendash.exe next to the rendash_node folder.");
        try {
            var seen = new HashSet<string>(StringComparer.OrdinalIgnoreCase);
            foreach (string python in Interpreters()) {
                if (!File.Exists(python) || !seen.Add(python)) continue;
                string runtime;
                try {
                    // Resolve py.exe once, then start the interpreter directly with no console parent.
                    using (var check = Start(python, "-I -c \"import sys,tkinter,base64;print(base64.b64encode(sys.executable.encode()).decode());sys.exit(sys.version_info<(3,10))\"", true)) {
                        if (!check.WaitForExit(10000) || check.ExitCode != 0) continue;
                        string encoded = check.StandardOutput.ReadToEnd().Trim();
                        runtime = System.Text.Encoding.UTF8.GetString(Convert.FromBase64String(encoded));
                        if (!Path.IsPathRooted(runtime) || !File.Exists(runtime)) continue;
                        // Preserve the same executable used by previous nodes and scoped firewall rules.
                        // CreateNoWindow already suppresses the console for python.exe.
                    }
                } catch (System.ComponentModel.Win32Exception) { continue; }
                catch (FormatException) { continue; }
                using (var app = Start(runtime, "-m rendash_node " + mode)) {
                    // No pipes, parent console or lifetime dependency. Catch early import errors.
                    if (app.WaitForExit(2500) && app.ExitCode != 0 && app.ExitCode != 42)
                        return Error("The node could not start. Extract the full ZIP again and check Python and Tcl/Tk.");
                }
                return 0;
            }
            return Error("Install Python 3.10 or newer from python.org with Tcl/Tk and the Python launcher, then reopen Rendash.exe.");
        } catch (Exception e) {
            return Error("Could not launch Rendash. Extract the ZIP to a local folder and check your Python installation.\n\n" + e.Message);
        }
    }
}
