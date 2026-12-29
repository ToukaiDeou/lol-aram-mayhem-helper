param(
    [string]$PythonExe = "E:\ComfyUI-aki-v3.2\python\python.exe",
    [string]$PipIndex = "https://pypi.tuna.tsinghua.edu.cn/simple",
    [ValidatePattern('^v[0-9]+(\.[0-9]+){1,3}$')][string]$Version,
    [switch]$KeepOldZips
)

$ErrorActionPreference = "Stop"

$ProjectDir = Split-Path -Parent $MyInvocation.MyCommand.Path
$AppName = "LOL海克斯大乱斗助手"
$TempRoot = (Resolve-Path -LiteralPath $env:TEMP).Path
$BuildRoot = Join-Path $TempRoot ("lol_hex_pkg_" + [guid]::NewGuid().ToString('N'))
$VenvDir = Join-Path $BuildRoot 'venv'

# Read the tag from this repository only. Explicit versions also support source exports.
$Commit = 'unversioned'
$Tags = @()
$Dirty = $false
if ((Test-Path -LiteralPath (Join-Path $ProjectDir '.git')) -and (Get-Command git -ErrorAction SilentlyContinue)) {
    $Commit = git -C $ProjectDir rev-parse --short=12 HEAD
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read Git HEAD' }
    $Tags = @(git -C $ProjectDir tag --points-at HEAD --list 'v*' | Where-Object { $_ -cmatch '^v[0-9]+(\.[0-9]+){1,3}$' })
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read Git tags' }
    $Dirty = [bool](git -C $ProjectDir status --porcelain)
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read Git status' }
}
if (!$Version) {
    if ($Tags.Count -ne 1 -or $Dirty) { throw 'Use a clean vX.Y tag for release or specify -Version for a local build.' }
    $Version = $Tags[0]
}
$ProgramVersion = 'v1.8.1'
if (!$Dirty -and ($Tags -ccontains $Version) -and ($Version -cne $ProgramVersion -or !(Select-String -LiteralPath (Join-Path $ProjectDir 'portable_update.py') -SimpleMatch ('VERSION = "' + $ProgramVersion + '"')))) {
    throw 'Build tag must match the portable updater version'
}
$Release = !$Dirty -and ($Tags -ccontains $Version)
if (!$Release) { Write-Warning 'Local build: old versions will be kept.' }
if ($Dirty) { $Commit += '-dirty' }
$BuildInfo = "Version $Version | Git $Commit | Tags: $($Tags -join ', ')"
Write-Host $BuildInfo

function Remove-ChildDirectory($Parent, $Child) {
    if (-not (Test-Path -LiteralPath $Child)) { return }
    $Item = Get-Item -LiteralPath $Child -Force
    if (($Item.Attributes -band [IO.FileAttributes]::ReparsePoint) -or
        [IO.Path]::GetDirectoryName((Resolve-Path -LiteralPath $Child).Path) -ne (Resolve-Path -LiteralPath $Parent).Path) {
        throw "Unexpected directory: $Child"
    }
    Remove-Item -LiteralPath $Child -Recurse -Force -ErrorAction Stop
}

try {
    New-Item -ItemType Directory $BuildRoot | Out-Null
    Write-Host "[1/4] Creating clean build venv..."
    & $PythonExe -m venv $VenvDir
    if ($LASTEXITCODE -ne 0) { throw "venv failed ($LASTEXITCODE)" }
    & "$VenvDir\Scripts\python.exe" -m pip install --no-cache-dir -i $PipIndex pyinstaller pillow numpy opencv-python-headless psutil requests
    if ($LASTEXITCODE -ne 0) { throw "Dependency installation failed ($LASTEXITCODE)" }

Write-Host "[2/4] Building standalone EXE via PyInstaller..."

& "$VenvDir\Scripts\pyinstaller.exe" `
    --noconfirm `
    --clean `
    --onedir `
    --windowed `
    --name $AppName `
    --icon (Join-Path $ProjectDir "assets\app_icon.ico") `
    --paths $ProjectDir `
    --collect-data certifi `
    --distpath (Join-Path $BuildRoot "dist") `
    --workpath (Join-Path $BuildRoot "work") `
    --specpath $BuildRoot `
    (Join-Path $ProjectDir "overlay_app.py")

if ($LASTEXITCODE -ne 0) { throw "PyInstaller build failed ($LASTEXITCODE)" }

Write-Host "[3/4] Copying bundled runtime data & assets..."
& (Join-Path $ProjectDir 'ocr_worker/build.ps1')
$BundleDir = Join-Path $BuildRoot "dist\$AppName"
$Compiler = Join-Path $env:SystemRoot 'Microsoft.NET\Framework64\v4.0.30319\csc.exe'
& $Compiler /nologo /target:winexe /codepage:65001 "/out:$BundleDir\PortableUpdate.exe" (Join-Path $ProjectDir 'launcher\portable_update.cs')
if ($LASTEXITCODE -ne 0) { throw 'Failed to build portable update helper' }
$BundledCache = Join-Path $BundleDir 'cache'
Push-Location $ProjectDir
try {
    & $PythonExe -c "import sys; from data_engine import DataStore; DataStore('cache').export(sys.argv[1])" $BundledCache
    if ($LASTEXITCODE -ne 0) { throw 'Bundled cache verification failed' }
    & $PythonExe -c "import sys; from tft_data import TFTStore; dest=TFTStore(sys.argv[1]); dest.publish(TFTStore('tft_cache')._payload()); dest.cached()" (Join-Path $BundleDir 'tft_cache')
    if ($LASTEXITCODE -ne 0) { throw 'Bundled TFT cache verification failed' }
    Remove-Item -LiteralPath (Join-Path $BundleDir 'tft_cache/.write.lock')
} finally { Pop-Location }
Copy-Item (Join-Path $ProjectDir "assets") (Join-Path $BundleDir "assets") -Recurse -Force
Copy-Item (Join-Path $ProjectDir "champion_aliases.json") $BundleDir -Force
Copy-Item (Join-Path $ProjectDir "winrt_ocr.ps1") $BundleDir -Force
Copy-Item (Join-Path $ProjectDir "README.md") $BundleDir -Force
Copy-Item (Join-Path $ProjectDir "CHANGELOG.md") $BundleDir -Force

$Placement = @"
$BuildInfo
把 ZIP 完整解压到桌面或普通权限目录，再双击文件夹中的 $AppName.exe。
迁移时复制整个文件夹（含 _internal、cache、tft_cache 和 assets），再从新位置创建快捷方式。
当窗口显示 Windows 低完整性提示时，先关闭助手并从新位置重新启动。
指向原低完整性目录的快捷方式仍会受限。
"@
[System.IO.File]::WriteAllText((Join-Path $BundleDir "便携版启动说明.txt"), $Placement, [System.Text.UTF8Encoding]::new($true))

foreach ($Updater in '更新海斗与云顶数据.bat', '更新海斗数据.bat', '更新数据.bat') {
    Copy-Item -LiteralPath (Join-Path $ProjectDir $Updater) -Destination $BundleDir
}

Write-Host "[4/4] Packaging ZIP & copying to project dist/..."
$OutDist = Join-Path $ProjectDir "dist"
$OutFolder = Join-Path $OutDist $AppName
$OutZip = Join-Path $OutDist "${AppName}_便携版_${Version}.zip"

New-Item -ItemType Directory -Force $OutDist | Out-Null
if ((Get-Item -LiteralPath $OutDist -Force).Attributes -band [IO.FileAttributes]::ReparsePoint) {
    throw "Unexpected directory: $OutDist"
}
$Id = [guid]::NewGuid().ToString('N')
$NewZip = Join-Path $OutDist "$AppName.new.$Id.zip"
$Staged = Join-Path $OutDist "$AppName.new.$Id"
$Backup = Join-Path $OutDist "$AppName.old.$Id"
try {
    Compress-Archive -LiteralPath $BundleDir -DestinationPath $NewZip -CompressionLevel Optimal
    & $PythonExe -c "import sys, zipfile; z=zipfile.ZipFile(sys.argv[1]); z.getinfo(sys.argv[2]); sys.exit(z.testzip())" $NewZip "$AppName/$AppName.exe"
    if ($LASTEXITCODE -ne 0) { throw 'ZIP verification failed' }
    if ($Release) {
        $Head = git -C $ProjectDir rev-parse --short=12 HEAD
        if ($LASTEXITCODE -ne 0 -or $Head -ne $Commit) { throw 'Git HEAD changed during build' }
        $Changes = git -C $ProjectDir status --porcelain
        if ($LASTEXITCODE -ne 0 -or $Changes) { throw 'Working tree changed during build' }
    }
    Copy-Item -LiteralPath $BundleDir -Destination $Staged -Recurse
    if (Test-Path -LiteralPath $OutFolder) {
        $Existing = Get-Item -LiteralPath $OutFolder
        if (!$Existing.PSIsContainer -or ($Existing.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Unexpected directory: $OutFolder"
        }
        Rename-Item -LiteralPath $OutFolder -NewName (Split-Path -Leaf $Backup)
    }
    try {
        Rename-Item -LiteralPath $Staged -NewName $AppName
        # Same-volume replacement keeps the previous ZIP intact if staging fails.
        [IO.File]::Move($NewZip, $OutZip, $true)
    } catch {
        if (!(Test-Path -LiteralPath $Staged)) {
            Rename-Item -LiteralPath $OutFolder -NewName (Split-Path -Leaf $Staged)
        }
        if (Test-Path -LiteralPath $Backup) { Rename-Item -LiteralPath $Backup -NewName $AppName }
        throw
    }
} finally {
    if (Test-Path -LiteralPath $NewZip -PathType Leaf) { Remove-Item -LiteralPath $NewZip -Force }
    Remove-ChildDirectory $OutDist $Staged
}
if (Test-Path -LiteralPath $Backup) {
    $Running = Get-Process -Name $AppName -ErrorAction SilentlyContinue | Where-Object {
        !$_.Path -or $_.Path.StartsWith("$OutFolder\", 'OrdinalIgnoreCase') -or $_.Path.StartsWith("$Backup\", 'OrdinalIgnoreCase')
    }
    if ($Running) { Write-Warning "Old helper is open. Previous folder retained: $Backup" }
    else { Remove-ChildDirectory $OutDist $Backup }
}

# Only prune strictly older releases after both outputs have been published.
if ($Release -and !$KeepOldZips) {
    $Pattern = '^' + [regex]::Escape($AppName) + '_便携版_v([0-9]+(?:\.[0-9]+){1,3})\.zip$'
    foreach ($File in Get-ChildItem -LiteralPath $OutDist -File) {
        if (($File.Attributes -band [IO.FileAttributes]::ReparsePoint) -or $File.Name -cnotmatch $Pattern) { continue }
        $Old = $Matches[1] -as [version]
        if ($Old -and $Old -lt [version]$Version.Substring(1)) {
            try {
                [Microsoft.VisualBasic.FileIO.FileSystem]::DeleteFile($File.FullName, 'OnlyErrorDialogs', 'SendToRecycleBin', 'ThrowException')
                Write-Host "Recycled $($File.Name)"
            } catch { Write-Warning "Kept $($File.Name): $_" }
        }
    }
}

Write-Host "Build complete:"
Write-Host "  Portable folder: $OutFolder"
Write-Host "  ZIP archive    : $OutZip"
Write-Host "  Launch         : Extract the complete ZIP to Desktop or a normal-integrity directory."
} finally {
    Remove-ChildDirectory $TempRoot $BuildRoot
}
