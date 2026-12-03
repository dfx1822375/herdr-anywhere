param(
    [string]$Uri = ''
)

$ErrorActionPreference = 'Stop'

function Get-TerminalFromUri([string]$raw) {
    if ([string]::IsNullOrWhiteSpace($raw)) { return '' }
    $m = [regex]::Match($raw, '(?:[?&])terminal=([^&#]+)')
    if (-not $m.Success) { return '' }
    $decoded = [Uri]::UnescapeDataString($m.Groups[1].Value).Trim().TrimEnd('/')
    if ($decoded.Length -gt 0 -and $decoded.Length -le 120 -and $decoded -match '^[A-Za-z0-9._/@:-]+$') {
        return $decoded
    }
    return ''
}

Add-Type -TypeDefinition @"
using System;
using System.Collections.Generic;
using System.Runtime.InteropServices;

public static class HerdrWindowFocus {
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

    public static IntPtr FindProcessWindow(uint[] pids) {
        HashSet<uint> target = new HashSet<uint>(pids);
        IntPtr fallback = IntPtr.Zero;
        IntPtr found = IntPtr.Zero;
        EnumWindows((hWnd, lParam) => {
            uint pid;
            GetWindowThreadProcessId(hWnd, out pid);
            if (!target.Contains(pid)) return true;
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

    public static bool Activate(IntPtr hWnd) {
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
}
"@

$appExe = Join-Path $env:LOCALAPPDATA 'Programs\herdr-app\herdr-app.exe'
$terminal = Get-TerminalFromUri $Uri

# Focus target pane/agent first so the window opens directly on that session.
if ($terminal -and (Test-Path $appExe)) {
    & $appExe do pane.focus --terminal $terminal 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        & $appExe do agent.focus --terminal $terminal 2>$null | Out-Null
    }
}

$procs = @(Get-Process -Name 'herdr-app' -ErrorAction SilentlyContinue)
$activated = $false
if ($procs.Count -gt 0) {
    $hwnd = [IntPtr]::Zero
    foreach ($p in $procs) {
        if ($p.MainWindowHandle -ne [IntPtr]::Zero) {
            $hwnd = $p.MainWindowHandle
            break
        }
    }
    if ($hwnd -eq [IntPtr]::Zero) {
        $pids = [uint32[]]@($procs | ForEach-Object { [uint32]$_.Id })
        $hwnd = [HerdrWindowFocus]::FindProcessWindow($pids)
    }
    if ($hwnd -ne [IntPtr]::Zero) {
        $activated = [HerdrWindowFocus]::Activate($hwnd)
    }
} elseif (Test-Path $appExe) {
    Start-Process -FilePath $appExe
    Start-Sleep -Milliseconds 600
    if ($terminal) {
        & $appExe do pane.focus --terminal $terminal 2>$null | Out-Null
    }
    $activated = $true
}

try {
    $logPath = Join-Path $env:TEMP 'herdr-alert-focus.log'
    "$((Get-Date).ToString('o')) uri=$Uri terminal=$terminal activated=$activated" | Set-Content -Path $logPath -Encoding UTF8
} catch {}
