param([switch]$Silent)
$ErrorActionPreference = 'Stop'
$target = [IO.Path]::GetFullPath($PSScriptRoot)
$expected = [IO.Path]::GetFullPath((Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs\DotVoice'))
if ($target -ne $expected -or !(Test-Path -LiteralPath (Join-Path $target 'installed.json'))) { throw '拒绝移除未知安装目录。' }
# A protected background agent must reach ordered Remove instead of blocking uninstall here.
# Only a known per-user UI/core blocks before the helper; unknown paths are checked again later.
if (Get-Process -Name DotVoice, dotvoice-core -ErrorAction SilentlyContinue | Where-Object { $_.Path -and $_.Path.StartsWith($target + '\', [StringComparison]::OrdinalIgnoreCase) }) { throw '请先右键托盘图标退出点声。' }
if (!$Silent) {
    Add-Type -AssemblyName System.Windows.Forms
    if ([Windows.Forms.MessageBox]::Show('卸载点声？使用记录将保留在本地，方便以后重新安装。', '卸载点声', 'OKCancel', 'Question') -ne 'OK') { exit 0 }
}
# Removing the administrator task and protected files uses one DotVoice UAC helper.
$taskName = 'DotVoice (管理员)'
$schtasks = Join-Path ([Environment]::SystemDirectory) 'schtasks.exe'
# Windows PowerShell 5.1 turns redirected stderr of a native command into a terminating error
# under 'Stop' (e.g. "task not found"): run schtasks under 'Continue' and judge its exit code.
$prev = $ErrorActionPreference; $ErrorActionPreference = 'Continue'
$taskXml = (& $schtasks /Query /TN $taskName /XML 2>$null) -join "`n"; $queryExit = $LASTEXITCODE
$ErrorActionPreference = $prev
$protected = Join-Path ([Environment]::GetFolderPath('ProgramFiles')) 'DotVoice'
$removeAdmin = Test-Path -LiteralPath $protected
if ($queryExit -eq 0 -and $taskXml) {
    $command = "$(([xml]$taskXml).Task.Actions.Exec.Command)".Trim().Trim('"')
    if ($command -and ([IO.Path]::GetFullPath($command) -in @((Join-Path $expected 'DotVoice.exe'), (Join-Path $protected 'DotVoice.exe')))) { $removeAdmin = $true }
}
if ($removeAdmin) {
    # This ordinary native control client authenticates the agent, requests core cleanup and waits
    # for agent exit. Unavailable/old agents are independently checked by the UAC Remove helper.
    [void](Start-Process -FilePath (Join-Path $target 'DotVoice.exe') -ArgumentList @('--agent-stop') -WindowStyle Hidden -Wait -PassThru)
    $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    try {
        $elevated = Start-Process -FilePath (Join-Path $target 'DotVoice.exe') -ArgumentList @('--elevation-task', 'uninstall', $sid) -Verb RunAs -WindowStyle Hidden -Wait -PassThru
        if ($elevated.ExitCode -ne 0) { throw '管理员副本移除失败。' }
    } catch { throw '没有移除管理员启动任务和副本（需要管理员确认），卸载未进行。' }
    # Verify cleanup before deleting the per-user helper that could repair an incomplete removal.
    $ErrorActionPreference = 'Continue'; & $schtasks /Query /TN $taskName /XML *> $null; $remainingExit = $LASTEXITCODE; $ErrorActionPreference = $prev
    if ($remainingExit -eq 0 -or (Test-Path -LiteralPath $protected)) { throw '管理员启动任务或副本仍然存在，卸载未进行。' }
}
# Fail closed before deleting the repair helper if any local/unknown process remains.
if (Get-Process -Name DotVoice, dotvoice-core -ErrorAction SilentlyContinue | Where-Object { -not $_.Path -or $_.Path.StartsWith($target + '\', [StringComparison]::OrdinalIgnoreCase) }) { throw '点声仍在运行，卸载未进行。' }
# Delete only registered files. Any additional user files remain untouched.
$files = Get-Content -LiteralPath (Join-Path $target 'installed-files.json') -Raw -Encoding UTF8 | ConvertFrom-Json
foreach ($name in @($files.path) + @('installed.json','installed-files.json')) {
    $file = [IO.Path]::GetFullPath((Join-Path $target $name))
    if (!$file.StartsWith($expected + '\', [StringComparison]::OrdinalIgnoreCase)) { throw '卸载清单路径无效。' }
    if (Test-Path -LiteralPath $file -PathType Leaf) { Remove-Item -LiteralPath $file -Force }
}
# Then a self-test's results (DotVoice.exe --smoke run from this folder keeps them in runtime\smoke;
# user data lives in %LOCALAPPDATA%\DotVoice) and the folders left empty (deepest first), so the next
# install does not back up an empty tree. Folders holding other files stay; a leftover folder is
# harmless, so this never fails the uninstall.
try {
    $smoke = Join-Path $target 'runtime\smoke'
    # .NET removes a link itself, never what it points to (5.1's Remove-Item -Recurse follows junctions).
    if ((Test-Path -LiteralPath $smoke -PathType Container) -and !((Get-Item -LiteralPath (Split-Path -Parent $smoke) -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) { [IO.Directory]::Delete($smoke, $true) }
    Get-ChildItem -LiteralPath $target -Directory -Recurse | Sort-Object { $_.FullName.Length } -Descending |
        Where-Object { -not (Get-ChildItem -LiteralPath $_.FullName -Force) } | Remove-Item -ErrorAction SilentlyContinue
    if (-not (Get-ChildItem -LiteralPath $target -Force)) { Remove-Item -LiteralPath $target -ErrorAction SilentlyContinue }
} catch { }
foreach ($folder in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) {
    # Not WScript.Shell, which cannot open this name where the system's code page is not Chinese (install.ps1).
    # The program is gone by now: a shortcut that cannot be read stays, it does not stop the rest.
    try {
        $shortcut = Join-Path $folder '点声 DotVoice.lnk'
        if (Test-Path -LiteralPath $shortcut) {
            $link = (New-Object -ComObject Shell.Application).Namespace([string]$folder).ParseName('点声 DotVoice.lnk').GetLink
            if ($link.Path -eq (Join-Path $expected 'DotVoice.exe')) { Remove-Item -LiteralPath $shortcut }
        }
    } catch { Write-Warning ('Shortcut left in ' + $folder + ': ' + $_) }
}
Remove-Item -LiteralPath 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Uninstall\DotVoice' -ErrorAction SilentlyContinue
Write-Output '点声已卸载。用户记录已保留。'
