// Runs from a fresh .upgrade-* child directory, never from the installed EXE.
using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Windows.Forms;

class PortableUpdate {
    const string App = "LOL海克斯大乱斗助手";
    static readonly string Stage = AppDomain.CurrentDomain.BaseDirectory.TrimEnd('\\');
    static readonly string Root = Path.GetDirectoryName(Stage);
    static readonly string Bundle = Path.Combine(Stage, App);
    static readonly string Backup = Path.Combine(Stage, "previous");
    static readonly string Exe = Path.Combine(Root, App + ".exe");

    static void Move(string from, string to) {
        if (Directory.Exists(from)) Directory.Move(from, to);
        else File.Move(from, to);
    }

    static Process Launch(bool upgraded) {
        var info = new ProcessStartInfo(Exe) { WorkingDirectory = Root, UseShellExecute = false };
        info.EnvironmentVariables["PYINSTALLER_RESET_ENVIRONMENT"] = "1";
        if (upgraded) info.EnvironmentVariables["MAYHEM_UPGRADE"] = Path.GetFileName(Stage);
        return Process.Start(info);
    }

    static int Main(string[] args) {
        int pid;
        if (args.Length != 1 || !int.TryParse(args[0], out pid)
            || !Path.GetFileName(Stage).StartsWith(".upgrade-")
            || !File.Exists(Exe) || !File.Exists(Path.Combine(Bundle, App + ".exe"))
            || Directory.Exists(Backup) || File.Exists(Path.Combine(Stage, "started"))) return 2;
        var undo = new Stack<Action>();
        try {
            try {
                using (var parent = Process.GetProcessById(pid)) {
                    if (!parent.WaitForExit(60000)) throw new IOException("助手尚未退出");
                }
            } catch (ArgumentException) { } // Parent has already exited.
            Directory.CreateDirectory(Backup);
            foreach (string src in Directory.GetFileSystemEntries(Bundle)) {
                string name = Path.GetFileName(src);
                string dest = Path.Combine(Root, name);
                string old = Path.Combine(Backup, name);
                if (Directory.Exists(dest) || File.Exists(dest)) {
                    Move(dest, old);
                    undo.Push(() => Move(old, dest));
                }
                Move(src, dest);
                undo.Push(() => Move(dest, src));
            }
            string signal = Path.Combine(Stage, "started");
            using (var child = Launch(true)) {
                var timer = Stopwatch.StartNew();
                while (!File.Exists(signal)) {
                    if (child.WaitForExit(120)) throw new IOException("新版启动失败");
                    if (timer.Elapsed.TotalSeconds >= 60) {
                        // Never kill or replace a process that is still running.
                        MessageBox.Show("新版启动尚未确认，已保留原版备份\n" + Backup, App);
                        return 3;
                    }
                }
            }
            undo.Clear();
            try {
                File.Delete(signal);
                Directory.Delete(Bundle);
                Directory.Delete(Backup, true);
            } catch (IOException) { } catch (UnauthorizedAccessException) { }
            return 0;
        } catch (Exception error) {
            try {
                while (undo.Count > 0) undo.Pop()();
                if (Directory.Exists(Backup)) Launch(false);
                MessageBox.Show("安装失败，已保留原版。\n" + error.Message, App);
            } catch (Exception rollback) {
                MessageBox.Show("无法还原全部文件，请检查备份目录\n" + Backup + "\n" + rollback.Message, App);
            }
            return 1;
        }
    }
}
