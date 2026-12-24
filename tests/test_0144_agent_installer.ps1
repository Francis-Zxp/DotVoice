# Real Windows PowerShell 5.1, real manifest/hash/staging I/O inside the project fixture only.
# Every ACL, scheduler and process operation is replaced before any function is exercised.
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { throw 'Use Windows PowerShell 5.1.' }
$project = Split-Path -Parent $PSScriptRoot
. (Join-Path $project 'installer\protected-copy.ps1')
$script:taskInfoBody = ${function:Get-DotVoiceTaskInfo}.ToString()
$fixture = [IO.Path]::GetFullPath((Join-Path $project ('build\review-0.14.4\installer-fixture-' + [guid]::NewGuid().ToString('N'))))
$fixtureParent = [IO.Path]::GetFullPath((Join-Path $project 'build\review-0.14.4'))
if ([IO.Path]::GetDirectoryName($fixture) -ne $fixtureParent) { throw 'Fixture escaped project.' }
$script:cases = 0
$script:events = [Collections.Generic.List[string]]::new()
$script:live = $false
$script:clock = 0
$script:taskOurs = $true
$script:failTask = $false
$script:task = [pscustomobject]@{ Enabled=$true; Xml='<Task><Settings><Enabled>true</Enabled></Settings></Task>' }
$script:task | Add-Member ScriptMethod GetSecurityDescriptor { param($Flags) return 'fixture-only' }
$script:task | Add-Member ScriptMethod Run { param($Arg) $script:events.Add('run') }
function Assert-True($Value, [string]$Message) { if (!$Value) { throw $Message }; $script:cases++ }
function Assert-Rejected([scriptblock]$Action, [string]$Message) { $rejected=$false; try { & $Action | Out-Null } catch { $rejected=$true }; Assert-True $rejected $Message }
function Assert-Fixture([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if ($full -ne $fixture -and !$full.StartsWith($fixture + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Path escaped fixture.' }
}
function New-DotVoiceProtectedDirectory([string]$Path, [switch]$Runtime) {
    Assert-Fixture $Path
    if (Test-Path -LiteralPath $Path) { throw 'Fixture directory already exists.' }
    [void][IO.Directory]::CreateDirectory($Path)
}
function Open-DotVoiceProtectedFile([string]$Path) { Assert-Fixture $Path; return [IO.FileStream]::new($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None) }
function Move-Item([string]$LiteralPath, [string]$Destination, $ErrorAction) {
    Assert-Fixture $LiteralPath
    Assert-Fixture $Destination
    Assert-True (!$script:task.Enabled) 'Task was not disabled before replacing its payload.'
    Microsoft.PowerShell.Management\Move-Item -LiteralPath $LiteralPath -Destination $Destination -ErrorAction Stop
}
function Get-Acl { return $null }
function Test-DotVoiceAcl { return $true }
function Assert-DotVoiceProtectedAcl([string]$Root, [switch]$Copy) { Assert-Fixture $Root; Assert-DotVoiceNoReparse $Root }
function Get-DotVoiceTaskInfo($Paths) {
    Assert-Fixture $Paths.Protected
    return [pscustomobject]@{ task_exists=$true; task_ours=$script:taskOurs; task_secure=$true; task_enabled=$script:task.Enabled; protected_task=$true; legacy_task=$false; task_path=(Join-Path $Paths.Protected 'DotVoice.exe'); task=$script:task }
}
function Get-DotVoiceScheduler { throw 'The test must never access the real scheduler.' }
function Get-DotVoiceProtectedProcesses($Paths, [switch]$AllSessions) {
    Assert-Fixture $Paths.Protected
    if ($script:live) { [pscustomobject]@{Id=123;Path=(Join-Path $Paths.Protected 'DotVoice.exe');SessionId=(Get-DotVoiceSessionId)} }
}
function Get-DotVoiceLegacyWebViewProcesses { return @() }
function Wait-DotVoiceProtectedIdle { $script:events.Add('legacy-idle') }
function Stop-Process { throw 'The test must never stop a process.' }
function Get-DotVoiceWaitMilliseconds { $script:clock += 7500; return $script:clock }
function Start-Sleep { }
function Set-DotVoiceTask($Paths, $UserSid) {
    Assert-Fixture $Paths.Protected
    Assert-True (!$script:task.Enabled) 'Task was enabled during replacement.'
    Assert-True ((Get-DotVoicePin $Paths.Protected).files.path -contains 'agent.json') 'Capability did not enter the pin.'
    $script:events.Add('register')
    if ($script:failTask) { throw 'Synthetic task registration failure.' }
}
function New-FixtureSource([string]$Root, [switch]$Legacy) {
    Assert-Fixture $Root
    [void][IO.Directory]::CreateDirectory((Join-Path $Root 'core'))
    $names = @('DotVoice.exe', 'core\dotvoice-core.exe')
    if (!$Legacy) { $names += 'agent.json' }
    $entries = foreach ($name in $names) {
        $path = Join-Path $Root $name
        [IO.File]::WriteAllText($path, $(if ($name -eq 'agent.json') { '{"agent_protocol":1}' } else { 'Non-executable test fixture.' }))
        [pscustomobject]@{ path=$name; sha256=(Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash }
    }
    $manifest = Join-Path $Root 'installed-files.json'
    [IO.File]::WriteAllText($manifest, (ConvertTo-Json @($entries) -Compress))
    [IO.File]::WriteAllText((Join-Path $Root 'installed.json'), '{"scope":"current-user","version":"0.14.3"}')
    return [pscustomobject]@{version='0.14.3'; manifest_sha256=(Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash; files=@($entries)}
}
try {
    [void][IO.Directory]::CreateDirectory($fixture)
    $source = Join-Path $fixture 'source'
    $parent = Join-Path $fixture 'parent'
    [void][IO.Directory]::CreateDirectory($parent)
    $paths = [pscustomobject]@{Source=$source;Parent=$parent;Protected=(Join-Path $parent 'DotVoice')}
    # Run the actual task-definition parser with a COM-shaped fake, retaining the real account SID.
    & {
        Set-Item Function:local:Get-DotVoiceTaskInfo ([scriptblock]::Create($script:taskInfoBody))
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $script:identityTask = [pscustomobject]@{Enabled=$true;Xml=(
            '<Task><Principals><Principal><UserId>' + $sid + '</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals><Actions><Exec><Command>' + (Join-Path $paths.Protected 'DotVoice.exe') + '</Command><Arguments>--hidden --elevated-task</Arguments><WorkingDirectory>' + $paths.Protected + '</WorkingDirectory></Exec></Actions></Task>')}
        $script:identityTask | Add-Member ScriptMethod GetSecurityDescriptor { param($Flags) 'O:BAG:BAD:P(A;;FA;;;BA)' }
        function Get-DotVoiceScheduler {
            $folder=[pscustomobject]@{}
            $folder | Add-Member ScriptMethod GetTask { param($Name) return $script:identityTask }
            return $folder
        }
        $valid = $script:identityTask.Xml
        Assert-True ((Get-DotVoiceTaskInfo $paths).task_ours) 'A valid fixed agent task was rejected.'
        foreach ($invalid in @($valid.Replace('--hidden --elevated-task', '--hidden'), $valid.Replace('HighestAvailable', 'LeastPrivilege'), $valid.Replace('InteractiveToken', 'Password'), $valid.Replace($sid, 'S-1-5-18'))) {
            $script:identityTask.Xml=$invalid
            Assert-True (!(Get-DotVoiceTaskInfo $paths).task_ours) 'A changed action or principal retained task identity.'
        }
        $script:identityTask.Xml=$valid
        $script:identityTask.Enabled='true'
        Assert-True (!(Get-DotVoiceTaskInfo $paths).task_enabled) 'A non-Boolean enabled state was trusted.'
    }
    [void](New-FixtureSource $source)
    $verified = Get-DotVoiceSource $source
    Assert-True ($verified.agent_protocol -eq 1 -and @($verified.files).Count -eq 3) 'PowerShell 5.1 did not read all capability manifest entries.'
    Install-DotVoiceProtectedCopy $paths $verified 'fixture-only'
    Assert-True (Test-DotVoiceAgentCapability $paths) 'Staged protocol capability was rejected.'
    Assert-True (!(Test-Path -LiteralPath (Join-Path $paths.Protected 'WebView2'))) 'New installer created an administrator WebView profile.'
    Assert-True (Test-Path -LiteralPath (Join-Path $paths.Protected 'Temp')) 'Protected agent Temp is absent.'
    $status = Get-DotVoiceProtectedStatus $paths
    Assert-True ($status.agent_protocol -eq 1 -and $status.agent_capable -and $status.pin_ok -and $status.task_enabled) 'Status did not expose verified capability and enabled state.'
    # A fault of the ordinary install folder is no fault of the administrator copy (0.14.14): it stays in
    # use, and nothing is offered from that folder.
    $sourceCore = Join-Path $source 'core\dotvoice-core.exe'
    $sourceText = [IO.File]::ReadAllText($sourceCore)
    [IO.File]::WriteAllText($sourceCore, 'damaged')
    $status = Get-DotVoiceProtectedStatus $paths
    Assert-True ($status.pin_ok -and $status.agent_capable -and $status.agent_protocol -eq 1) 'A damaged ordinary install made the verified administrator copy look outdated.'
    Assert-True ($status.error -and !$status.source_verified -and !$status.refresh_available -and !$status.current) 'A damaged ordinary install was not reported, or was offered.'
    [IO.File]::WriteAllText($sourceCore, $sourceText)
    Assert-True (!(Get-DotVoiceProtectedStatus $paths).error) 'The repaired ordinary install is still reported.'
    $marker = Join-Path $paths.Protected 'agent.json'
    [IO.File]::WriteAllText($marker, '{"agent_protocol":2}')
    $status = Get-DotVoiceProtectedStatus $paths
    Assert-True (!$status.agent_capable -and !$status.pin_ok) 'Tampered capability remained usable.'
    $state = [pscustomobject]@{WasRunning=$true;WasEnabled=$true;Paths=$paths}
    $script:events.Clear()
    Resume-DotVoiceProtectedCopy $state
    Assert-True (!$script:task.Enabled -and !$script:events.Contains('run')) 'A damaged pin enabled or ran the task.'
    Assert-True (!(Stop-DotVoiceProtectedCopy $paths).WasRunning) 'A stopped damaged payload permanently blocked removal.'
    $script:live=$true
    Assert-Rejected { Stop-DotVoiceProtectedCopy $paths } 'A damaged running payload reached the legacy force-stop branch.'
    $script:live=$false
    [IO.File]::WriteAllText($marker, '{"agent_protocol":1}')
    $script:task.Enabled=$true
    $script:events.Clear()
    Install-DotVoiceProtectedCopy $paths $verified 'fixture-only'
    Assert-True ($script:events.Contains('register') -and $script:task.Enabled) 'Refresh did not enable the verified new task.'
    Assert-True (!$script:events.Contains('run')) 'Refresh ran a task after the UI had already stopped its agent.'
    $script:events.Clear()
    Resume-DotVoiceProtectedCopy $state
    Assert-True ($script:events.Contains('run')) 'A verified task cannot be resumed.'
    $script:taskOurs=$false
    $script:events.Clear()
    Resume-DotVoiceProtectedCopy $state
    Assert-True (!$script:task.Enabled -and !$script:events.Contains('run')) 'A task with an invalid action was resumed.'
    $script:taskOurs=$true
    $script:task.Enabled=$true
    $script:live=$true
    Assert-Rejected { Stop-DotVoiceProtectedCopy $paths } 'A live agent was silently accepted or forcibly stopped.'
    $script:live=$false
    $receipt = Join-Path $paths.Protected 'Temp\session-state.json'
    [IO.File]::WriteAllText($receipt, '{"agent_protocol":1,"phase":"stopped","maintenance":true,"pid":123,"core_pid":null,"core_stopped":true,"maintenance_token":"fixture-only","started":100}')
    Assert-True ((Get-DotVoiceSessionState $paths).phase -eq 'stopped') 'Ordered agent stop receipt cannot be read.'
    # A valid legacy pin still must not be enabled or run by any rollback/recovery path.
    $legacy = Join-Path $fixture 'legacy'
    $old = New-FixtureSource $legacy -Legacy
    [IO.File]::WriteAllText((Join-Path $legacy 'pinned.json'), ($old | ConvertTo-Json -Depth 5 -Compress))
    $legacyPaths = [pscustomobject]@{Source=$source;Parent=$fixture;Protected=$legacy}
    Assert-True ((Get-DotVoicePin $legacy).version -eq '0.14.3') 'Legacy pin fixture is invalid.'
    Assert-True (!(Test-DotVoiceAgentCapability $legacyPaths)) 'A pre-agent pin gained capability.'
    $script:events.Clear()
    Resume-DotVoiceProtectedCopy ([pscustomobject]@{WasRunning=$true;WasEnabled=$true;Paths=$legacyPaths})
    Assert-True (!$script:task.Enabled -and !$script:events.Contains('run')) 'Rollback to an old administrator WebView enabled its trigger.'
    $status = Get-DotVoiceProtectedStatus $legacyPaths
    Assert-True ($status.pin_ok -and !$status.agent_capable -and $null -eq $status.agent_protocol) 'Legacy status failed closed incorrectly.'
    $sourceMarker = Join-Path $source 'agent.json'
    foreach ($invalid in @('{"agent_protocol":"1"}', '{"agent_protocol":true}', '{"agent_protocol":1.0}', '{"agent_protocol":0}', '{"agent_protocol":2}', '{}')) {
        [IO.File]::WriteAllText($sourceMarker, $invalid)
        $entry = @([pscustomobject]@{path='agent.json';sha256=(Get-FileHash -LiteralPath $sourceMarker -Algorithm SHA256).Hash})
        Assert-Rejected { Get-DotVoiceAgentProtocol $source $entry } 'Malformed protocol capability was accepted.'
    }
    # Parse uninstall only: verify its source agent-stop precedes UAC and local deletion.
    $uninstall = Get-Content -LiteralPath (Join-Path $project 'installer\uninstall.ps1') -Raw -Encoding UTF8
    Assert-True ($uninstall.IndexOf("@('--agent-stop')") -lt $uninstall.IndexOf('-Verb RunAs')) 'Uninstall does not order agent cleanup before its UAC Remove helper.'
    $firstGate = $uninstall.Substring(0, $uninstall.IndexOf('if (!$Silent)'))
    Assert-True (!$firstGate.Contains('-not $_.Path')) 'A background protected agent still permanently blocks uninstall before Remove.'
} finally {
    Assert-Fixture $fixture
    if (Test-Path -LiteralPath $fixture) { Assert-DotVoiceNoReparse $fixture; [void]@(Get-DotVoiceTree $fixture); [IO.Directory]::Delete($fixture, $true) }
}
Write-Output "$script:cases agent installer cases passed under Windows PowerShell $($PSVersionTable.PSVersion). Real hash/staging I/O; no ACL, task, product process or installed directory changed."
