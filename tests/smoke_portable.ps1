param(
    [string]$Archive = "$PSScriptRoot\..\dist\LOL海克斯大乱斗助手_便携版_v1.9.1.zip",
    [string]$PythonExe = "E:\ComfyUI-aki-v3.2\python\python.exe",
    [string]$BundleDirectory,
    [int]$ExpectedIntegrity,
    [string]$FromArchive
)
$ErrorActionPreference = 'Stop'
$TempRoot = (Resolve-Path -LiteralPath $env:TEMP).Path
$Folder = Join-Path $TempRoot ('hexhud_smoke_' + [guid]::NewGuid().ToString('N'))
$Name = 'LOL海克斯大乱斗助手'
Add-Type -TypeDefinition @"
using System;
using System.Text;
using System.Runtime.InteropServices;
public static class HudSmokeWindow {
    delegate bool EnumProc(IntPtr hwnd, IntPtr param);
    [DllImport("user32")] static extern bool EnumWindows(EnumProc callback, IntPtr param);
    [DllImport("user32")] static extern uint GetWindowThreadProcessId(IntPtr hwnd, out uint pid);
    [DllImport("user32", CharSet=CharSet.Unicode)] static extern int GetWindowText(IntPtr hwnd, StringBuilder buf, int size);
    [DllImport("user32")] static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32")] public static extern bool PostMessage(IntPtr hwnd, uint msg, IntPtr wp, IntPtr lp);
    [DllImport("advapi32")] static extern bool OpenProcessToken(IntPtr process, uint access, out IntPtr token);
    [DllImport("advapi32")] static extern bool GetTokenInformation(IntPtr token, int infoClass, IntPtr buf, int size, out int needed);
    [DllImport("advapi32")] static extern IntPtr GetSidSubAuthorityCount(IntPtr sid);
    [DllImport("advapi32")] static extern IntPtr GetSidSubAuthority(IntPtr sid, uint index);
    [DllImport("kernel32")] static extern bool CloseHandle(IntPtr handle);
    public static int Integrity(IntPtr process) {
        IntPtr token;
        if (!OpenProcessToken(process, 8, out token)) throw new InvalidOperationException("OpenProcessToken");
        try {
            int size;
            GetTokenInformation(token, 25, IntPtr.Zero, 0, out size);
            IntPtr buf = Marshal.AllocHGlobal(size);
            try {
                if (!GetTokenInformation(token, 25, buf, size, out size)) throw new InvalidOperationException("GetTokenInformation");
                IntPtr sid = Marshal.ReadIntPtr(buf);
                uint count = Marshal.ReadByte(GetSidSubAuthorityCount(sid));
                return Marshal.ReadInt32(GetSidSubAuthority(sid, count - 1));
            } finally { Marshal.FreeHGlobal(buf); }
        } finally { CloseHandle(token); }
    }
    public static IntPtr Find(int pid, string title) {
        IntPtr result = IntPtr.Zero;
        EnumWindows((hwnd, arg) => {
            uint owner; GetWindowThreadProcessId(hwnd, out owner);
            if (owner != pid || !IsWindowVisible(hwnd)) return true;
            var text = new StringBuilder(256); GetWindowText(hwnd, text, 256);
            if (text.ToString() != title) return true;
            result = hwnd; return false;
        }, IntPtr.Zero);
        return result;
    }
}
"@
try {
    if ($BundleDirectory) {
        $Bundle = (Resolve-Path -LiteralPath $BundleDirectory).Path
        $WorkingDirectory = $TempRoot
    } else {
        $Initial = if ($FromArchive) { $FromArchive } else { $Archive }
        Expand-Archive -LiteralPath $Initial -DestinationPath $Folder
        $Bundle = Join-Path $Folder $Name
        $WorkingDirectory = $Folder
    }
    if (!(Test-Path -LiteralPath (Join-Path $Bundle '便携版启动说明.txt') -PathType Leaf)) {
        throw 'Placement instructions are missing'
    }
    $Expected = if ($FromArchive -and !$BundleDirectory) { 'v1.9' } else { 'v1.9.1' }
    $Instructions = Join-Path $Bundle '便携版启动说明.txt'
    if (!(Test-Path -LiteralPath (Join-Path $Bundle 'PortableUpdate.exe') -PathType Leaf) -or
        !(Get-Content -LiteralPath $Instructions -TotalCount 1).StartsWith("Version $Expected |")) {
        throw 'Wrong release or missing program updater'
    }
    foreach ($Updater in '更新海斗与云顶数据.bat', '更新海斗数据.bat', '更新数据.bat') {
        $ScriptPath = Join-Path $Bundle $Updater
        if (!(Test-Path -LiteralPath $ScriptPath -PathType Leaf) -or
            ([IO.File]::ReadAllText($ScriptPath) -match '(?<!\r)\n')) {
            throw "Missing updater or invalid cmd.exe line endings: $Updater"
        }
    }
    $Cache = Join-Path $Bundle 'cache'
    $Manifest = Get-Content -LiteralPath (Join-Path $Cache 'latest.json') -Raw | ConvertFrom-Json
    $Objects = @(Get-ChildItem -LiteralPath (Join-Path $Cache 'objects') -File)
    $Required = @('heroes','augments','hero_augments','hero_augment_items','item_metadata','core_builds','hero_item_recommendations','meta')
    if ($Manifest.bands) {
        foreach ($Band in 'casual','mid','high') { $Required += "bands/$Band/heroes", "bands/$Band/hero_augments" }
    }
    foreach ($Table in $Required) {
        $Digest = $Manifest.files."${Table}.json".sha256
        if ($Digest -notmatch '^[a-f0-9]{64}$' -or !(Test-Path -LiteralPath (Join-Path $Cache "objects/$Digest.json") -PathType Leaf)) {
            throw "Missing verified Mayhem table: $Table"
        }
    }
    foreach ($Object in $Objects) {
        if ($Object.BaseName -ne (Get-FileHash -LiteralPath $Object.FullName).Hash) { throw "Invalid data: $Object" }
    }
    $TFTCache = Join-Path $Bundle 'tft_cache'
    $TFTHash = (Get-Content -LiteralPath (Join-Path $TFTCache 'latest.json') -Raw | ConvertFrom-Json).sha256
    $TFTRaw = Join-Path $TFTCache "objects/$TFTHash.json"
    if ($TFTHash -ne (Get-FileHash -LiteralPath $TFTRaw).Hash) { throw 'Invalid TFT cache digest' }
    $TFT = Get-Content -LiteralPath $TFTRaw -Raw | ConvertFrom-Json
    $Start = [Diagnostics.ProcessStartInfo]::new((Join-Path $Bundle "$Name.exe"))
    $Start.UseShellExecute = $false
    $Local = Join-Path $Folder 'Local'
    New-Item -ItemType Directory -Path (Join-Path $Local 'ARAMMayhemHelper') -Force | Out-Null
    $Start.Environment['LOCALAPPDATA'] = $Local
    Set-Content -LiteralPath (Join-Path $Local 'ARAMMayhemHelper/settings.json') -Value '{"auto_update":false}' -Encoding utf8
    $Start.WorkingDirectory = $WorkingDirectory
    $Start.Environment['PATH'] = "$env:SystemRoot\System32;$env:SystemRoot"
    foreach ($Key in 'PYTHONHOME','PYTHONPATH','VIRTUAL_ENV','TCL_LIBRARY','TK_LIBRARY') {
        [void]$Start.Environment.Remove($Key)
    }
    $Process = [Diagnostics.Process]::Start($Start)
    $Timer = [Diagnostics.Stopwatch]::StartNew()
    do {
        if ($Process.HasExited) { throw "Early exit: $($Process.ExitCode)" }
        $Window = [HudSmokeWindow]::Find($Process.Id, '海克斯大乱斗助手')
        if ($Window -ne 0) { break }
        Start-Sleep -Milliseconds 180
    } while ($Timer.Elapsed.TotalSeconds -lt 35)
    if ($Window -eq 0) { throw 'Main window did not open' }
    $Process.Refresh()
    $Integrity = [HudSmokeWindow]::Integrity($Process.Handle)
    if ($ExpectedIntegrity -and $ExpectedIntegrity -ne $Integrity) {
        throw ('Unexpected process integrity: 0x{0:X}' -f $Integrity)
    }
    $Python = @($Process.Modules | Where-Object ModuleName -Match '^python\d+\.dll$')
    if (!$Python.Count -or @($Python | Where-Object { !$_.FileName.StartsWith("$Bundle\", 'OrdinalIgnoreCase') }).Count) {
        throw 'Expected only ZIP-bundled Python DLLs'
    }
    if (![HudSmokeWindow]::PostMessage($Window, 16, 0, 0) -or !$Process.WaitForExit(20000) -or $Process.ExitCode -ne 0) {
        throw 'Helper did not exit cleanly'
    }
    if (!$BundleDirectory) {
        # Exercise the installed updater on the isolated copy. Never run the
        # installer against the supplied live directory or another user's EXE.
        if ($FromArchive) {
            $StageName = & $PythonExe "$PSScriptRoot/stage_upgrade.py" $Bundle $Archive $Local
            if ($LASTEXITCODE -or $StageName -cnotmatch '^\.upgrade-[a-z0-9_]{8}$') {
                throw 'v1.9 updater rejected the new archive'
            }
            $Stage = Join-Path $Bundle $StageName
        } else {
            $Stage = Join-Path $Bundle '.upgrade-test0191'
            Expand-Archive -LiteralPath $Archive -DestinationPath $Stage
            Copy-Item -LiteralPath (Join-Path $Bundle 'PortableUpdate.exe') -Destination $Stage
        }
        $Start.FileName = Join-Path $Stage 'PortableUpdate.exe'
        $Start.Arguments = [string]$Process.Id
        $Start.WorkingDirectory = $Stage
        $UpdaterProcess = [Diagnostics.Process]::Start($Start)
        if (!$UpdaterProcess.WaitForExit(45000) -or $UpdaterProcess.ExitCode -ne 0) {
            if (!$UpdaterProcess.HasExited) { $UpdaterProcess.Kill() }
            throw 'Program updater did not confirm a healthy restart'
        }
        $Process = Get-Process -Name $Name | Where-Object { $_.Path -eq (Join-Path $Bundle "$Name.exe") }
        if (!$Process -or @($Process).Count -ne 1) { throw 'Restarted EXE missing' }
        $Window = [HudSmokeWindow]::Find($Process.Id, '海克斯大乱斗助手')
        $Timer.Restart()
        while ((Test-Path -LiteralPath $Stage) -and $Timer.Elapsed.TotalSeconds -lt 8) {
            Start-Sleep -Milliseconds 200
        }
        if (!$Window -or (Test-Path -LiteralPath $Stage) -or
            ![HudSmokeWindow]::PostMessage($Window, 16, 0, 0) -or !$Process.WaitForExit(20000) -or $Process.ExitCode) {
            throw 'Restart or cleanup failed'
        }
        if (!(Get-Content -LiteralPath $Instructions -TotalCount 1).StartsWith('Version v1.9.1 |')) {
            throw 'Updated release did not match the target'
        }
        "OK: $Expected -> v1.9.1 portable program replacement, confirmed restart, staging cleanup and exit"
    }
    $Start.FileName = Join-Path $Bundle 'assets/WinRTOcrWorker.exe'
    $Start.WorkingDirectory = $Bundle
    $Start.Arguments = ''
    $Start.RedirectStandardInput = $Start.RedirectStandardOutput = $true
    $Worker = [Diagnostics.Process]::Start($Start)
    try {
        $Worker.StandardInput.WriteLine('{"images":[]}')
        $Worker.StandardInput.Close()
        if (!$Worker.WaitForExit(8000) -or $Worker.ExitCode -or
            $Worker.StandardOutput.ReadLine() -ne '{"ready":true}' -or
            $Worker.StandardOutput.ReadLine() -ne '{"texts":[]}') {
            throw 'Bundled OCR worker handshake, request or EOF failed'
        }
        'OK: assets/WinRTOcrWorker.exe ready, batch reply and clean exit'
    } finally {
        if (!$Worker.HasExited) { $Worker.Kill(); $Worker.WaitForExit() }
        $Worker.Dispose()
    }
    "OK: Mayhem $($Manifest.patch) seq=$($Manifest.seq), $($Objects.Count) objects; TFT $($TFT.meta.season)/$($TFT.meta.patch), $($TFT.guides.Count) guides, $($TFT.augments.PSObject.Properties.Name.Count) augments; 2 verified caches; 3 updater names; system-only PATH; visible main window; bundled $($Python.ModuleName -join ', '); integrity $('0x{0:X}' -f $Integrity); exit=0"
} finally {
    if ($Process -and !$Process.HasExited) { $Process.Kill(); $Process.WaitForExit() }
    if ((Test-Path -LiteralPath $Folder) -and [IO.Path]::GetDirectoryName((Resolve-Path -LiteralPath $Folder).Path) -eq $TempRoot) {
        Remove-Item -LiteralPath $Folder -Recurse -Force
    }
}
