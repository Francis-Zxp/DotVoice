param([switch]$Silent)
$ErrorActionPreference = 'Stop'
function Get-DotVoiceNativeProcessPath {
    param([int]$ProcessId)
    if (!('DotVoice.InstallProcessPath' -as [type])) {
        Add-Type -TypeDefinition @'
using System;
using System.Text;
using System.Runtime.InteropServices;
namespace DotVoice {
    public static class InstallProcessPath {
        [DllImport("kernel32.dll", SetLastError=true)] public static extern IntPtr OpenProcess(uint access, bool inherit, uint pid);
        [DllImport("kernel32.dll", CharSet=CharSet.Unicode, SetLastError=true)] public static extern bool QueryFullProcessImageName(IntPtr process, uint flags, StringBuilder path, ref uint length);
        [DllImport("kernel32.dll")] public static extern bool CloseHandle(IntPtr handle);
        public static string Read(uint pid) {
            IntPtr handle = OpenProcess(0x1000, false, pid);
            if (handle == IntPtr.Zero) return null;
            try {
                StringBuilder path = new StringBuilder(32768);
                uint length = 32768;
                return QueryFullProcessImageName(handle, 0, path, ref length) ? path.ToString() : null;
            } finally { CloseHandle(handle); }
        }
    }
}
'@
    }
    return [DotVoice.InstallProcessPath]::Read($ProcessId)
}

function Get-DotVoiceProcessPath {
    param($Process)
    try { if ($Process.Path) { return $Process.Path } } catch { }
    return Get-DotVoiceNativeProcessPath $Process.Id
}

function Test-DotVoiceInstallProcess {
    param($Process, [string]$InstallRoot)
    $path = Get-DotVoiceProcessPath $Process
    return (!$path -or $path.StartsWith($InstallRoot + '\', [StringComparison]::OrdinalIgnoreCase))
}

function Remove-DotVoiceOldFiles {
    # The old version's own files, by its own list, then the folders that leaves empty. Anything else
    # was put there by somebody and stays. Returns whether nothing else was there.
    param([string]$Root)
    $Root = [IO.Path]::GetFullPath($Root)
    try { $names = @((Get-Content -LiteralPath (Join-Path $Root 'installed-files.json') -Raw -Encoding UTF8 | ConvertFrom-Json).path) } catch { return $false }
    foreach ($name in $names + @('installed.json', 'installed-files.json')) {
        $file = [IO.Path]::GetFullPath((Join-Path $Root $name))
        if ($file.StartsWith($Root + '\', [StringComparison]::OrdinalIgnoreCase) -and (Test-Path -LiteralPath $file -PathType Leaf)) { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
    }
    # A self-test run from this folder kept its results in runtime\smoke.
    $smoke = Join-Path $Root 'runtime\smoke'
    if ((Test-Path -LiteralPath $smoke -PathType Container) -and !((Get-Item -LiteralPath (Split-Path -Parent $smoke) -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { try { [IO.Directory]::Delete($smoke, $true) } catch { } }
    Get-ChildItem -LiteralPath $Root -Directory -Recurse -Force -ErrorAction SilentlyContinue | Sort-Object { $_.FullName.Length } -Descending |
        Where-Object { -not (Get-ChildItem -LiteralPath $_.FullName -Force) } | Remove-Item -Force -ErrorAction SilentlyContinue
    if (-not (Get-ChildItem -LiteralPath $Root -Force)) { Remove-Item -LiteralPath $Root -Force -ErrorAction SilentlyContinue }
    return !(Test-Path -LiteralPath $Root)
}

function Set-DotVoiceShortcut {
    # The shell's own object takes every name and path. WScript.Shell knows only the characters of the
    # system's code page: where Windows' language for older programs is not Chinese, it could not save
    # "点声 DotVoice.lnk", and that took the whole installation back (0.14.13 and earlier).
    param([string]$Folder, [string]$Exe)
    $name = '点声 DotVoice.lnk'
    $file = Join-Path $Folder $name
    if (!(Test-Path -LiteralPath $file)) { [IO.File]::WriteAllBytes($file, (New-Object byte[] 0)) }
    try {
        $link = (New-Object -ComObject Shell.Application).Namespace($Folder).ParseName($name).GetLink
        $link.Path = $Exe
        $link.WorkingDirectory = Split-Path -Parent $Exe
        $link.SetIconLocation($Exe, 0)
        $link.Description = '点声 · 语音输入与设备'
        $link.Save()
    } catch {
        if ((Get-Item -LiteralPath $file).Length -eq 0) { Remove-Item -LiteralPath $file -Force -ErrorAction SilentlyContinue }
        throw
    }
}

$source = Join-Path $PSScriptRoot 'DotVoice'
$programs = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs'
$target = Join-Path $programs 'DotVoice'
$manifest = Join-Path $source 'installed-files.json'
$registryKey = 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\DotVoice'
try {
    if (!(Test-Path -LiteralPath (Join-Path $source 'DotVoice.exe')) -or !(Test-Path -LiteralPath (Join-Path $source 'core\dotvoice-core.exe')) -or !(Test-Path -LiteralPath (Join-Path $source 'core\_internal'))) { throw '安装包不完整，请重新解压完整 ZIP。' }
    if (!(Test-Path -LiteralPath $manifest)) { throw '缺少安装文件清单。' }
    $files = Get-Content -LiteralPath $manifest -Raw -Encoding UTF8 | ConvertFrom-Json
    $targetRoot = [IO.Path]::GetFullPath($target) + '\'
    $copies = New-Object System.Collections.Generic.List[object]
    foreach ($entry in $files) {
        $file = [IO.Path]::GetFullPath((Join-Path $source $entry.path))
        $destination = [IO.Path]::GetFullPath((Join-Path $target $entry.path))
        if (!$file.StartsWith($source + '\', [StringComparison]::OrdinalIgnoreCase) -or !$destination.StartsWith($targetRoot, [StringComparison]::OrdinalIgnoreCase)) { throw '安装文件路径无效。' }
        if ((Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash -ne $entry.sha256) { throw ('安装文件损坏：' + $entry.path) }
        $copies.Add(@($entry.path, $destination))
    }
    # Query limited process information so an elevated protected copy does not block a per-user update.
    # The protected administrator copy is refreshed by the running app after one confirmation.
    # Silent installation never asks for UAC; the old protected copy remains available meanwhile.
    $live = Get-Process -Name DotVoice, dotvoice-core -ErrorAction SilentlyContinue | Where-Object { Test-DotVoiceInstallProcess $_ $target }
    if ($live) { throw '请右键托盘图标退出点声，然后重新安装。' }
    if (!$Silent) {
        Add-Type -AssemblyName System.Windows.Forms
        $choice = [Windows.Forms.MessageBox]::Show("将点声安装到：`n$target`n`n会添加桌面和开始菜单快捷方式，并登记到 Windows 已安装的应用。", '安装点声 0.14.16', 'OKCancel', 'Information')
        if ($choice -ne 'OK') { exit 0 }
    }
    New-Item -ItemType Directory -Path $programs -Force | Out-Null
    $backup = $null
    if (Test-Path -LiteralPath $target) {
        $backup = Join-Path $programs ('DotVoice-backup-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
        # Both paths are fixed direct children of the user's Programs directory.
        if ([IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($target)) -ne [IO.Path]::GetFullPath($programs)) { throw '安装目标路径异常。' }
        Move-Item -LiteralPath $target -Destination $backup
        # The package was unpacked right here: the move above took its files along.
        if ([IO.Path]::GetFullPath($source) -eq [IO.Path]::GetFullPath($target)) { $source = $backup }
    }
    try {
        # Only the hash-checked files of the manifest: anything else in the unpacked folder (such as
        # a self-test's runtime\) stays out of the installation, so the uninstaller knows every file.
        New-Item -ItemType Directory -Path $target -Force | Out-Null
        foreach ($copy in $copies) {
            [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($copy[1]))
            Copy-Item -LiteralPath (Join-Path $source $copy[0]) -Destination $copy[1]
        }
        Copy-Item -LiteralPath (Join-Path $source 'installed-files.json') -Destination (Join-Path $target 'installed-files.json')
        '{"version":"0.14.16","scope":"current-user"}' | Set-Content -LiteralPath (Join-Path $target 'installed.json') -Encoding UTF8
        # A place that takes no shortcut (a protected or missing desktop folder) is named, no reason to undo all this.
        $linkNote = ''
        foreach ($folder in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
            try { Set-DotVoiceShortcut $folder (Join-Path $target 'DotVoice.exe') } catch {
                Write-Warning ('No shortcut in ' + $folder + ': ' + $_)
                $linkNote = "`n`n有的位置没能放快捷方式，也可以直接打开：`n" + (Join-Path $target 'DotVoice.exe')
            }
        }
        New-Item -Path $registryKey -Force | Out-Null
        $powershell = Join-Path ([Environment]::SystemDirectory) 'WindowsPowerShell\v1.0\powershell.exe'
        $uninstall = '"' + $powershell + '" -NoProfile -ExecutionPolicy Bypass -File "' + (Join-Path $target 'uninstall.ps1') + '"'
        $props = @{ DisplayName='点声 DotVoice'; DisplayVersion='0.14.16'; Publisher='DotVoice'; InstallLocation=$target; DisplayIcon=(Join-Path $target 'DotVoice.exe'); UninstallString=$uninstall; QuietUninstallString=($uninstall + ' -Silent'); InstallDate=(Get-Date -Format 'yyyyMMdd') }
        foreach ($key in $props.Keys) { New-ItemProperty -Path $registryKey -Name $key -Value $props[$key] -PropertyType String -Force | Out-Null }
        foreach ($key in @('NoModify','NoRepair')) { New-ItemProperty -Path $registryKey -Name $key -Value 1 -PropertyType DWord -Force | Out-Null }
    } catch {
        $reason = $_
        # Preserve any partial install for diagnosis before restoring the backup. A virus scanner may
        # hold one of its new files for a moment.
        $aside = Join-Path $programs ('DotVoice-incomplete-' + [Guid]::NewGuid().ToString('N'))
        for ($try = 0; (Test-Path -LiteralPath $target) -and $try -lt 20; $try++) {
            try { Move-Item -LiteralPath $target -Destination $aside } catch { Start-Sleep -Milliseconds 500 }
        }
        if ($backup) {
            if (Test-Path -LiteralPath $target) { throw ($reason.Exception.Message + "`n`n旧版本没能放回原处，完整保留在：`n" + $backup) }
            Move-Item -LiteralPath $backup -Destination $target
        }
        throw $reason
    }
    # The backup only served the rollback above (user data lives in %LOCALAPPDATA%\DotVoice): the old
    # version's own files go. A portable copy had been unpacked here? Its runtime\ (settings, keys, notes)
    # is no release file and moves to the user data folder; should that fail, the old folder is left as
    # it was. Any other file somebody kept here stays too, and the folder it is in is named.
    $keptNote = ''
    if ($backup) {
        $portable = Join-Path $backup 'runtime'
        $remove = $true
        if ((Test-Path -LiteralPath $portable) -and @(Get-ChildItem -LiteralPath $portable -Force | Where-Object { $_.Name -ne 'smoke' }).Count) {
            try {
                $data = Join-Path $env:LOCALAPPDATA 'DotVoice'
                $kept = Join-Path $data 'runtime'
                if (Test-Path -LiteralPath $kept) { $kept = Join-Path $data ('runtime-portable-' + (Get-Date -Format 'yyyyMMdd-HHmmss')) }
                New-Item -ItemType Directory -Path $data -Force | Out-Null
                Move-Item -LiteralPath $portable -Destination $kept
                Write-Output ('Portable data kept: ' + $kept)
                $keptNote = "`n`n这里原有便携版的设置和笔记，已移到：`n$kept"
            } catch {
                $remove = $false
                Write-Warning ('Portable data left in ' + $backup + ': ' + $_)
                $keptNote = "`n`n这里原有便携版的数据，已原样保留在：`n$backup"
            }
        }
        if ($remove -and !(Remove-DotVoiceOldFiles $backup)) {
            Write-Output ('Other files kept: ' + $backup)
            $keptNote += "`n`n原安装文件夹里不属于点声的文件没有删除，保留在：`n$backup"
        }
    }
    Write-Output ('Installed: ' + $target)
    if (!$Silent) { [Windows.Forms.MessageBox]::Show('安装完成。请从桌面或开始菜单打开点声。关闭窗口后驻留托盘，右键托盘图标可退出。' + $linkNote + $keptNote, '点声', 'OK', 'Information') | Out-Null }
} catch {
    Write-Error $_
    exit 1
}
