# Install a built release over the user's running DotVoice (agent, elevated core and interface), then
# start the new interface, which offers the administrator update. Usage:
#   pwsh -File tools\install_over_running.ps1 -Version 0.14.15
param([Parameter(Mandatory)][string]$Version)
$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
$version = $Version
$target = Join-Path $env:LOCALAPPDATA 'Programs\DotVoice'
$protected = 'C:\Program Files\DotVoice\DotVoice.exe'
$runtime = Join-Path $env:LOCALAPPDATA 'DotVoice\runtime'

function Show-DotVoice([string]$label) {
    "--- $label"
    Get-CimInstance Win32_Process -Filter "Name='DotVoice.exe' OR Name='dotvoice-core.exe'" |
        ForEach-Object { "  {0,-18} pid {1,-6} since {2:HH:mm:ss}  {3}" -f $_.Name, $_.ProcessId, $_.CreationDate, $(if ($_.ExecutablePath) { $_.ExecutablePath } else { '(elevated)' }) }
}

# 1. Not while a recording runs.
$status = Get-Content -LiteralPath (Join-Path $runtime 'status.json') -Raw -Encoding UTF8 | ConvertFrom-Json
"status: phase=$($status.phase) engine=$($status.engine) receiver_present=$($status.receiver_present)"
if ($status.phase -in @('starting', 'recording', 'processing')) { throw 'DotVoice is recording: not now' }
$keys = Get-Item -LiteralPath (Join-Path $runtime 'key-log.txt') -ErrorAction SilentlyContinue
if ($keys) { "last key log write: $($keys.LastWriteTime)" }
Show-DotVoice 'before'

# 2. The idle interface (non-elevated, the copy being replaced) goes first: once the agent stopped,
#    it would start a core of its own from that folder.
$ui = @(Get-CimInstance Win32_Process -Filter "Name='DotVoice.exe' OR Name='dotvoice-core.exe'" |
        Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($target + '\', [StringComparison]::OrdinalIgnoreCase) })
foreach ($p in $ui) { Stop-Process -Id $p.ProcessId -Force; "stopped interface pid $($p.ProcessId)" }
Start-Sleep -Seconds 2

# 3. The administrator agent and its core stop the way uninstall stops them: asked by the ordinary
#    copy's exe (the only image the agent's pipe accepts), else the task is ended.
if (Test-Path -LiteralPath $protected) {
    $stop = Start-Process -FilePath (Join-Path $target 'DotVoice.exe') -ArgumentList '--agent-stop' -WindowStyle Hidden -Wait -PassThru
    "agent-stop exit: $($stop.ExitCode)"
    if ($stop.ExitCode -ne 0) {
        & schtasks.exe /End /TN 'DotVoice (管理员)' | Out-String
    }
}
Start-Sleep -Seconds 2
foreach ($p in @(Get-CimInstance Win32_Process -Filter "Name='DotVoice.exe' OR Name='dotvoice-core.exe'" |
                 Where-Object { $_.ExecutablePath -and $_.ExecutablePath.StartsWith($target + '\', [StringComparison]::OrdinalIgnoreCase) })) {
    Stop-Process -Id $p.ProcessId -Force; "stopped a reopened interface or local core, pid $($p.ProcessId)"
}
$deadline = (Get-Date).AddSeconds(30)
while ((Get-Process DotVoice, dotvoice-core -ErrorAction SilentlyContinue) -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 500 }
Show-DotVoice 'after stopping'
if (Get-Process DotVoice, dotvoice-core -ErrorAction SilentlyContinue) { throw 'DotVoice is still running' }

# 4. Install the package, silently, and check every file against its manifest.
$unpack = Join-Path ([IO.Path]::GetTempPath()) "dotvoice-install-$version"
if (Test-Path -LiteralPath $unpack) { Remove-Item -LiteralPath $unpack -Recurse -Force }
Expand-Archive -LiteralPath (Join-Path $root "release\DotVoice-$version-windows-x64.zip") -DestinationPath $unpack
$installer = Get-ChildItem -LiteralPath $unpack -Recurse -Filter 'install.ps1' | Select-Object -First 1
& powershell.exe -NoProfile -ExecutionPolicy Bypass -File $installer.FullName -Silent
"installer exit: $LASTEXITCODE  at $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"
if ($LASTEXITCODE -ne 0) { throw 'install failed' }
$manifest = Get-Content -LiteralPath (Join-Path $target 'installed-files.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$bad = @($manifest | Where-Object { (Get-FileHash -LiteralPath (Join-Path $target $_.path) -Algorithm SHA256).Hash -ne $_.sha256.ToUpper() })
"installed files: $($manifest.Count), hash mismatches: $($bad.Count)"
"installed version: " + (Get-Item -LiteralPath (Join-Path $target 'DotVoice.exe')).VersionInfo.FileVersion
"left-over backup folders: " + (@(Get-ChildItem -LiteralPath (Split-Path $target) -Directory -Filter 'DotVoice-backup-*' -ErrorAction SilentlyContinue).Count)

# 5. Start the new interface (as the user, not elevated): it offers the administrator update.
#    Through Explorer: a child of the program that runs this script would end with it (2026-12-25).
Start-Process -FilePath explorer.exe -ArgumentList ('"' + (Join-Path $target 'DotVoice.exe') + '"')
Start-Sleep -Seconds 12
Show-DotVoice 'after start'
