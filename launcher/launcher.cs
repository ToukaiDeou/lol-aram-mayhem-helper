using System;
using System.Diagnostics;
using System.IO;
using System.Reflection;
using System.Windows.Forms;

[assembly: AssemblyTitle("LOL 海克斯大乱斗助手")]
[assembly: AssemblyProduct("LOL 海克斯大乱斗助手")]
[assembly: AssemblyDescription("LOL 海克斯大乱斗（ARAM: Mayhem）隐藏分与自动三选一符文推荐启动器")]
[assembly: AssemblyVersion("1.0.0.0")]
[assembly: AssemblyFileVersion("1.0.0.0")]

internal static class Launcher
{
    private const string DefaultAppDir = @"E:\学习\LOL海克斯大乱斗助手";
    private const string DefaultPythonW = @"E:\ComfyUI-aki-v3.2\python\pythonw.exe";

    [STAThread]
    private static int Main(string[] args)
    {
        try
        {
            string baseDir = AppDomain.CurrentDomain.BaseDirectory;
            string scriptPath = Path.Combine(baseDir, "overlay_app.py");
            string workDir = baseDir;
            if (!File.Exists(scriptPath))
            {
                string fallbackScript = Path.Combine(DefaultAppDir, "overlay_app.py");
                if (File.Exists(fallbackScript))
                {
                    scriptPath = fallbackScript;
                    workDir = DefaultAppDir;
                }
                else
                {
                    MessageBox.Show(
                        "未找到主程序文件：\n" + scriptPath + "\n\n请确认目录 " + DefaultAppDir + " 中存在 overlay_app.py。",
                        "LOL 海克斯大乱斗助手",
                        MessageBoxButtons.OK,
                        MessageBoxIcon.Error
                    );
                    return 1;
                }
            }

            string pythonw = ResolvePythonW();
            if (string.IsNullOrEmpty(pythonw))
            {
                MessageBox.Show(
                    "未找到 Python 运行环境（pythonw.exe）。\n默认路径：" + DefaultPythonW + "\n\n请确认路径存在，或设置环境变量 LOL_HEX_PYTHONW 指向 pythonw.exe。",
                    "LOL 海克斯大乱斗助手",
                    MessageBoxButtons.OK,
                    MessageBoxIcon.Error
                );
                return 1;
            }

            string extraArgs = "";
            if (args != null && args.Length > 0)
            {
                for (int i = 0; i < args.Length; i++)
                {
                    extraArgs += " " + QuoteArg(args[i]);
                }
            }

            var psi = new ProcessStartInfo
            {
                FileName = pythonw,
                Arguments = QuoteArg(scriptPath) + extraArgs,
                WorkingDirectory = workDir,
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            psi.EnvironmentVariables["PYTHONUTF8"] = "1";

            Process.Start(psi);
            return 0;
        }
        catch (Exception ex)
        {
            MessageBox.Show(
                "启动失败：" + ex.Message,
                "LOL 海克斯大乱斗助手",
                MessageBoxButtons.OK,
                MessageBoxIcon.Error
            );
            return 1;
        }
    }

    private static string ResolvePythonW()
    {
        string envPath = Environment.GetEnvironmentVariable("LOL_HEX_PYTHONW");
        if (!string.IsNullOrWhiteSpace(envPath) && File.Exists(envPath))
        {
            return envPath;
        }
        if (File.Exists(DefaultPythonW))
        {
            return DefaultPythonW;
        }
        string pathEnv = Environment.GetEnvironmentVariable("PATH") ?? "";
        foreach (string dir in pathEnv.Split(';'))
        {
            string trimmed = (dir ?? "").Trim().Trim('"');
            if (string.IsNullOrEmpty(trimmed)) continue;
            if (trimmed.IndexOf("WindowsApps", StringComparison.OrdinalIgnoreCase) >= 0) continue;
            string candidate = Path.Combine(trimmed, "pythonw.exe");
            if (File.Exists(candidate))
            {
                return candidate;
            }
        }
        return null;
    }

    private static string QuoteArg(string arg)
    {
        if (string.IsNullOrEmpty(arg)) return "\"\"";
        return "\"" + arg.Replace("\"", "\\\"") + "\"";
    }
}
