using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Runtime.InteropServices;
using System.Text.RegularExpressions;
using System.Threading;

internal static class HerdrAlertFocus {
    private delegate bool EnumWindowsProc(IntPtr hWnd, IntPtr lParam);

    [DllImport("user32.dll")] private static extern bool EnumWindows(EnumWindowsProc lpEnumFunc, IntPtr lParam);
    [DllImport("user32.dll")] private static extern uint GetWindowThreadProcessId(IntPtr hWnd, out uint lpdwProcessId);
    [DllImport("user32.dll")] private static extern IntPtr GetWindow(IntPtr hWnd, uint uCmd);
    [DllImport("user32.dll")] private static extern bool IsIconic(IntPtr hWnd);
    [DllImport("user32.dll")] private static extern bool IsWindowVisible(IntPtr hWnd);
    [DllImport("user32.dll")] private static extern bool ShowWindow(IntPtr hWnd, int nCmdShow);
    [DllImport("user32.dll")] private static extern IntPtr GetForegroundWindow();
    [DllImport("kernel32.dll")] private static extern uint GetCurrentThreadId();
    [DllImport("user32.dll")] private static extern bool AttachThreadInput(uint idAttach, uint idAttachTo, bool fAttach);
    [DllImport("user32.dll")] private static extern bool BringWindowToTop(IntPtr hWnd);
    [DllImport("user32.dll")] private static extern bool SetForegroundWindow(IntPtr hWnd);
    [DllImport("user32.dll")] private static extern bool AllowSetForegroundWindow(uint dwProcessId);
    [DllImport("user32.dll")] private static extern bool SetWindowPos(IntPtr hWnd, IntPtr hWndInsertAfter, int X, int Y, int cx, int cy, uint uFlags);
    [DllImport("user32.dll")] private static extern void keybd_event(byte bVk, byte bScan, uint dwFlags, UIntPtr dwExtraInfo);

    private const uint GW_OWNER = 4;
    private const int SW_SHOW = 5;
    private const int SW_RESTORE = 9;
    private const byte VK_MENU = 0x12;
    private const uint KEYEVENTF_KEYUP = 0x0002;
    private static readonly IntPtr HWND_TOPMOST = new IntPtr(-1);
    private static readonly IntPtr HWND_NOTOPMOST = new IntPtr(-2);
    private const uint SWP_NOMOVE = 0x0002;
    private const uint SWP_NOSIZE = 0x0001;
    private const uint SWP_SHOWWINDOW = 0x0040;

    private static readonly Regex TerminalParam = new Regex("(?:[?&])terminal=([^&#]+)", RegexOptions.Compiled);
    private static readonly Regex SafeTerminal = new Regex("^[A-Za-z0-9._/@:-]+$", RegexOptions.Compiled);

    private static string ParseTerminal(string uri) {
        if (string.IsNullOrWhiteSpace(uri)) return string.Empty;
        Match m = TerminalParam.Match(uri);
        if (!m.Success) return string.Empty;
        string decoded = Uri.UnescapeDataString(m.Groups[1].Value).Trim().TrimEnd('/');
        if (decoded.Length > 0 && decoded.Length <= 120 && SafeTerminal.IsMatch(decoded)) {
            return decoded;
        }
        return string.Empty;
    }

    private static IntPtr FindProcessWindow(HashSet<uint> targetPids) {
        IntPtr fallback = IntPtr.Zero;
        IntPtr found = IntPtr.Zero;
        EnumWindows((hWnd, lParam) => {
            uint pid;
            GetWindowThreadProcessId(hWnd, out pid);
            if (!targetPids.Contains(pid)) return true;
            if (GetWindow(hWnd, GW_OWNER) != IntPtr.Zero) return true;
            if (IsWindowVisible(hWnd) || IsIconic(hWnd)) {
                found = hWnd;
                return false;
            }
            if (fallback == IntPtr.Zero) fallback = hWnd;
            return true;
        }, IntPtr.Zero);
        return found != IntPtr.Zero ? found : fallback;
    }

    private static bool Activate(IntPtr hWnd) {
        if (hWnd == IntPtr.Zero) return false;
        uint targetPid;
        uint targetThread = GetWindowThreadProcessId(hWnd, out targetPid);
        AllowSetForegroundWindow(targetPid);
        if (IsIconic(hWnd)) {
            ShowWindow(hWnd, SW_RESTORE);
        } else {
            ShowWindow(hWnd, SW_SHOW);
        }

        IntPtr fg = GetForegroundWindow();
        uint fgPid;
        uint fgThread = fg != IntPtr.Zero ? GetWindowThreadProcessId(fg, out fgPid) : 0;
        uint curThread = GetCurrentThreadId();

        bool attachedFg = false;
        bool attachedTarget = false;
        bool ok = false;
        try {
            if (fgThread != 0 && fgThread != curThread) {
                attachedFg = AttachThreadInput(curThread, fgThread, true);
            }
            if (targetThread != 0 && targetThread != curThread) {
                attachedTarget = AttachThreadInput(curThread, targetThread, true);
            }
            BringWindowToTop(hWnd);
            ok = SetForegroundWindow(hWnd);
            if (!ok) {
                keybd_event(VK_MENU, 0, 0, UIntPtr.Zero);
                keybd_event(VK_MENU, 0, KEYEVENTF_KEYUP, UIntPtr.Zero);
                SetWindowPos(hWnd, HWND_TOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW);
                SetWindowPos(hWnd, HWND_NOTOPMOST, 0, 0, 0, 0, SWP_NOMOVE | SWP_NOSIZE | SWP_SHOWWINDOW);
                BringWindowToTop(hWnd);
                ok = SetForegroundWindow(hWnd);
            }
        } finally {
            if (attachedTarget) AttachThreadInput(curThread, targetThread, false);
            if (attachedFg) AttachThreadInput(curThread, fgThread, false);
        }
        return ok || GetForegroundWindow() == hWnd;
    }

    private static Process StartHerdrCommand(string appExe, string command, string terminal) {
        ProcessStartInfo psi = new ProcessStartInfo {
            FileName = appExe,
            Arguments = "do " + command + " --terminal \"" + terminal + "\"",
            UseShellExecute = false,
            CreateNoWindow = true,
            RedirectStandardOutput = true,
            RedirectStandardError = true
        };
        return Process.Start(psi);
    }

    private static readonly Regex ApprovalUri = new Regex(
        @"\Aherdr-alert://approval/([a-f0-9]{40})/(allow|deny|review)(?:\?terminal=(wsl%2[Ff]t[0-9a-z]{1,24}))?\z",
        RegexOptions.Compiled);

    private static string RespondToApproval(string uri) {
        Match request = ApprovalUri.Match(uri);
        if (!request.Success) return null;

        string token = request.Groups[1].Value;
        string choice = request.Groups[2].Value;
        string terminal = request.Groups[3].Value;
        if ((choice == "review") != (terminal.Length > 0)) return null;
        try {
            var start = new ProcessStartInfo {
                FileName = Path.Combine(Environment.SystemDirectory, "wsl.exe"),
                Arguments = "-- sh -lc 'exec python3 \"$HOME/.local/bin/herdr-win-approval.py\" respond \"$1\" \"$2\"' _ " + token + " " + choice,
                UseShellExecute = false,
                CreateNoWindow = true,
            };
            using (Process process = Process.Start(start)) {
                if (process != null) process.WaitForExit(4000);
            }
        } catch {}
        return choice == "review" ? "herdr-alert://focus?terminal=" + terminal : null;
    }

    [STAThread]
    private static void Main(string[] args) {
        Stopwatch sw = Stopwatch.StartNew();
        string uri = args != null && args.Length > 0 ? args[0] : string.Empty;
        if (uri.StartsWith("herdr-alert://approval/", StringComparison.OrdinalIgnoreCase)) {
            uri = RespondToApproval(uri);
            if (uri == null) return;
        }
        string terminal = ParseTerminal(uri);
        string localAppData = Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData);
        string appExe = Path.Combine(localAppData, @"Programs\herdr-app\herdr-app.exe");
        bool hasExe = File.Exists(appExe);

        // Start pane.focus immediately in parallel with window activation so both finish together.
        Process focusProc = null;
        if (!string.IsNullOrEmpty(terminal) && hasExe) {
            try {
                focusProc = StartHerdrCommand(appExe, "pane.focus", terminal);
            } catch {}
        }

        bool activated = false;
        Process[] procs = Process.GetProcessesByName("herdr-app");
        if (procs.Length > 0) {
            IntPtr hwnd = IntPtr.Zero;
            HashSet<uint> pids = new HashSet<uint>();
            foreach (Process p in procs) {
                try {
                    pids.Add((uint)p.Id);
                    if (hwnd == IntPtr.Zero && p.MainWindowHandle != IntPtr.Zero) {
                        hwnd = p.MainWindowHandle;
                    }
                } catch {}
            }
            if (hwnd == IntPtr.Zero && pids.Count > 0) {
                hwnd = FindProcessWindow(pids);
            }
            if (hwnd != IntPtr.Zero) {
                activated = Activate(hwnd);
            }
        } else if (hasExe) {
            try {
                Process.Start(appExe);
                Thread.Sleep(500);
                if (!string.IsNullOrEmpty(terminal)) {
                    using (Process p = StartHerdrCommand(appExe, "pane.focus", terminal)) {
                        if (p != null) p.WaitForExit(3000);
                    }
                }
                activated = true;
            } catch {}
        }

        if (focusProc != null) {
            try {
                if (focusProc.WaitForExit(3000) && focusProc.ExitCode != 0 && hasExe) {
                    using (Process fallback = StartHerdrCommand(appExe, "agent.focus", terminal)) {
                        if (fallback != null) fallback.WaitForExit(3000);
                    }
                }
            } catch {} finally {
                focusProc.Dispose();
            }
        }

        sw.Stop();
        try {
            string logPath = Path.Combine(Path.GetTempPath(), "herdr-alert-focus.log");
            File.WriteAllText(
                logPath,
                DateTime.Now.ToString("o") + " uri=" + uri + " terminal=" + terminal + " activated=" + activated + " elapsedMs=" + sw.ElapsedMilliseconds + Environment.NewLine
            );
        } catch {}
    }
}
