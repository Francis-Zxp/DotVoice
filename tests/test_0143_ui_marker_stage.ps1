# Real Windows PowerShell 5.1 staging/replacement, restricted to one ordinary Temp fixture.
# ACL factories are replaced because the Codex restricted token cannot access BA-only fixtures.
# Tasks/processes are recorded; the production Install-DotVoiceProtectedCopy function is unchanged.
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { throw 'Run this test with Windows PowerShell 5.1.' }
$helper = Join-Path (Split-Path -Parent $PSScriptRoot) 'installer\protected-copy.ps1'
. $helper
$fixture = [IO.Path]::GetFullPath((Join-Path ([IO.Path]::GetTempPath()) ('dotvoice-ui-stage-' + [guid]::NewGuid().ToString('N'))))
$tempRoot = [IO.Path]::GetFullPath([IO.Path]::GetTempPath()).TrimEnd('\')
if (![IO.Path]::GetDirectoryName($fixture).Equals($tempRoot, [StringComparison]::OrdinalIgnoreCase)) { throw 'Fixture escaped Temp.' }
$script:calls = [Collections.Generic.List[string]]::new()
$script:aclChecked = [Collections.Generic.List[string]]::new()
$script:rejectAclPath = $null
$script:cases = 0
function Assert-FixturePath([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if (!$full.Equals($fixture, [StringComparison]::OrdinalIgnoreCase) -and !$full.StartsWith($fixture + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Test path escaped its fixture.' }
}
function Assert-True($Value, [string]$Message) {
    if (!$Value) { throw $Message }
    $script:cases++
}
function New-DotVoiceProtectedDirectory([string]$Path, [switch]$Runtime) {
    Assert-FixturePath $Path
    if (Test-Path -LiteralPath $Path) { throw 'Fixture staging directory already exists.' }
    [void][IO.Directory]::CreateDirectory($Path)
}
function Open-DotVoiceProtectedFile([string]$Path) {
    Assert-FixturePath $Path
    return [IO.FileStream]::new($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
}
function Test-DotVoiceAcl($Acl, [switch]$Ancestor) { return $true }
function Assert-DotVoiceProtectedAcl([string]$Path, [switch]$Copy) {
    Assert-FixturePath $Path
    $script:aclChecked.Add($Path)
    if ($Path -eq $script:rejectAclPath) { throw 'Fixture ACL rejected.' }
    Assert-DotVoiceNoReparse $Path
}
function Get-DotVoiceScheduler { throw 'This test must never access the scheduler.' }
function Stop-DotVoiceProtectedCopy($Paths) {
    Assert-FixturePath $Paths.Protected
    $script:calls.Add('stop')
    return [pscustomobject]@{ WasRunning=$false; TaskXml=$null; TaskSddl=$null; WasEnabled=$true }
}
function Set-DotVoiceTask($Paths, $UserSid) { Assert-FixturePath $Paths.Protected; $script:calls.Add('task') }
function Resume-DotVoiceProtectedCopy($State) { $script:calls.Add('resume') }
function Restore-DotVoiceTask($State, $UserSid, [switch]$DeferResume) { $script:calls.Add('restore') }
function Get-DotVoiceTaskInfo($Paths) { Assert-FixturePath $Paths.Protected; return [pscustomobject]@{ task_exists=$false } }
try {
    New-DotVoiceProtectedDirectory $fixture
    $source = Join-Path $fixture 'source'
    [void][IO.Directory]::CreateDirectory((Join-Path $source 'core'))
    $entries = foreach ($name in @('DotVoice.exe', 'core\dotvoice-core.exe', 'agent.json')) {
        $path = Join-Path $source $name
        [IO.File]::WriteAllText($path, $(if ($name -eq 'agent.json') { '{"agent_protocol":1}' } else { 'non-executable fixture' }))
        [pscustomobject]@{ path=$name; sha256=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash }
    }
    [IO.File]::WriteAllText((Join-Path $source 'installed-files.json'), (ConvertTo-Json @($entries) -Compress))
    [IO.File]::WriteAllText((Join-Path $source 'installed.json'), '{"scope":"current-user","version":"0.14.3"}')
    $parent = Join-Path $fixture 'parent'
    New-DotVoiceProtectedDirectory $parent
    $paths = [pscustomobject]@{ Source=$source; Parent=$parent; Protected=(Join-Path $parent 'DotVoice') }
    $verified = Get-DotVoiceSource $source
    Install-DotVoiceProtectedCopy $paths $verified 'fixture-only'
    Assert-True (($script:calls -join ',') -eq 'stop,task,resume') 'Enable crossed an unexpected task/process boundary.'
    $marker = Join-Path $paths.Protected 'Temp\ui-failure.json'
    $other = Join-Path $paths.Protected 'Temp\old-session.txt'
    [IO.File]::WriteAllText($marker, '{"version":"0.14.3","runtime":"156.0.1.0","error":"fixture","at":42}')
    [IO.File]::WriteAllText($other, 'old Temp content')
    Assert-True (Test-Path -LiteralPath $marker) 'Failure marker fixture is absent.'
    $script:aclChecked.Clear()
    $status = Get-DotVoiceProtectedStatus $paths
    Assert-True ($status.ui_failure.version -eq '0.14.3' -and $status.ui_failure.runtime -eq '156.0.1.0' -and !$status.ui_failure_invalid) 'Status lost the trusted marker.'
    Assert-True ($script:aclChecked.Contains($marker)) 'Status did not ACL-check the marker file.'
    $script:rejectAclPath = $marker
    $status = Get-DotVoiceProtectedStatus $paths
    Assert-True ($status.ui_failure_invalid -and $null -eq $status.ui_failure -and $status.pin_ok) 'Marker ACL failure escaped Status or invalidated the whole pin.'
    $script:rejectAclPath = $null
    foreach ($invalid in @('{', '{"version":"0.14.3","error":"old marker","at":42}', '{"version":"bad","runtime":"156.0.1.0","error":"fixture","at":42}', '{"version":"0.14.3","runtime":"156.0.1.0","error":"fixture","at":-1}', '{"version":"0.14.3","runtime":"156.0.1.0","error":"fixture","at":"42"}')) {
        [IO.File]::WriteAllText($marker, $invalid)
        $status = Get-DotVoiceProtectedStatus $paths
        Assert-True ($status.ui_failure_invalid -and $null -eq $status.ui_failure -and $status.pin_ok) 'Malformed marker escaped nonthrowing Status validation.'
    }
    [IO.File]::WriteAllText($marker, '{"version":"0.14.3","runtime":"156.0.1.0","error":"fixture","at":42}')
    $oldTemp = Join-Path $paths.Protected 'Temp-old'
    $redirect = Join-Path $fixture 'redirect'
    [void][IO.Directory]::CreateDirectory($redirect)
    [IO.File]::WriteAllText((Join-Path $redirect 'ui-failure.json'), '{"version":"0.14.3","runtime":"156.0.1.0","error":"redirected","at":43}')
    Move-Item -LiteralPath (Join-Path $paths.Protected 'Temp') -Destination $oldTemp
    New-Item -ItemType Junction -Path (Join-Path $paths.Protected 'Temp') -Target $redirect | Out-Null
    $status = Get-DotVoiceProtectedStatus $paths
    Assert-True ($status.ui_failure_invalid -and $null -eq $status.ui_failure) 'Status trusted a real Temp junction.'
    [IO.Directory]::Delete((Join-Path $paths.Protected 'Temp'))
    Move-Item -LiteralPath $oldTemp -Destination (Join-Path $paths.Protected 'Temp')
    $session = Join-Path $paths.Protected 'Temp\session-state.json'
    [IO.File]::WriteAllText($session, '{"pid":42,"phase":"disconnected","maintenance":true,"started":1770000000000,"ui_ready":true,"recovery":true}')
    $state = Get-DotVoiceSessionState $paths
    Assert-True ($state.started -eq 1770000000000 -and $state.ui_ready -and $state.recovery) 'Session parser rejected new watchdog handshake fields.'
    [IO.File]::WriteAllText($session, '{"pid":42,"phase":"idle","maintenance":false}')
    Assert-True ((Get-DotVoiceSessionState $paths).phase -eq 'idle') 'Session parser rejected the old field rules.'
    foreach ($invalid in @('{"pid":42,"phase":"idle","maintenance":false,"started":-1}', '{"pid":42,"phase":"idle","maintenance":false,"started":"1770000000000"}', '{"pid":42,"phase":"idle","maintenance":false,"ui_ready":"true"}', '{"pid":42,"phase":"idle","maintenance":false,"recovery":1}')) {
        [IO.File]::WriteAllText($session, $invalid)
        $rejected = $false
        try { Get-DotVoiceSessionState $paths | Out-Null } catch { $rejected = $true }
        Assert-True $rejected 'Session parser accepted an invalid new field.'
    }
    $script:calls.Clear()
    Install-DotVoiceProtectedCopy $paths $verified 'fixture-only'
    Assert-True (($script:calls -join ',') -eq 'stop,task,resume') 'Refresh crossed an unexpected task/process boundary.'
    Assert-True (!(Test-Path -LiteralPath $marker)) 'Refresh retained ui-failure.json.'
    Assert-True (!(Test-Path -LiteralPath $other)) 'Refresh retained other old Temp content.'
    Assert-True (Test-Path -LiteralPath (Join-Path $paths.Protected 'Temp') -PathType Container) 'Refresh did not create a new Temp directory.'
    Assert-True (@(Get-ChildItem -LiteralPath $parent -Force).Count -eq 1) 'Refresh retained a stage or backup.'
    Assert-True ((Get-DotVoicePin $paths.Protected).version -eq '0.14.3') 'Refreshed copy failed the real manifest/hash check.'
} catch {
    [Console]::Error.WriteLine(($_ | Out-String))  # the cleanup below may fail too, and hid this
    throw
} finally {
    Assert-FixturePath $fixture
    if (Test-Path -LiteralPath $fixture) {
        Assert-DotVoiceNoReparse $fixture
        [void]@(Get-DotVoiceTree $fixture)
        [IO.Directory]::Delete($fixture, $true)
    }
}
Write-Output "$script:cases UI marker stage cases passed under Windows PowerShell $($PSVersionTable.PSVersion). No ACL, task, process or real installation was changed."
