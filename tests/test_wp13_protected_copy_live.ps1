# The real helper on real Windows objects (0.14.1). Mocked descriptors let 0.13.1 - 0.14.0 refuse
# every PC: here the folders the elevated helper checks are read (never changed), and the copy is
# rehearsed in a temp folder, with this account standing in for Administrators (no elevation) and
# the scheduler and process calls recorded instead of made.
$ErrorActionPreference = 'Stop'
$helper = Join-Path (Split-Path -Parent $PSScriptRoot) 'installer\protected-copy.ps1'
$user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($helper, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$bodies = @{}
foreach ($statement in $ast.EndBlock.Statements) {
    $bodies[$statement.Name] = $statement.Extent.Text
    . ([scriptblock]::Create($statement.Extent.Text))
}
$script:cases = 0
function Assert-True($Value, $Message) {
    if (!$Value) { throw $Message }
    $script:cases++
}
function Assert-Rejected([scriptblock]$Action, $Message) {
    $rejected = $false
    try { & $Action | Out-Null } catch { $rejected = $true }
    Assert-True $rejected $Message
}

# Read only: Program Files and its ancestors, as Install-DotVoiceProtectedCopy checks them.
$programFiles = [Environment]::GetFolderPath('ProgramFiles')
Assert-True (Test-DotVoiceAcl (Get-Acl -LiteralPath $programFiles)) ('This PC''s Program Files folder was refused: ' + $programFiles)
$ancestor = [IO.Path]::GetDirectoryName($programFiles)
while ($ancestor) {
    Assert-True (Test-DotVoiceAcl (Get-Acl -LiteralPath $ancestor) -Ancestor) ('This PC''s ancestor was refused: ' + $ancestor)
    $ancestor = [IO.Path]::GetDirectoryName($ancestor)
}
# The rehearsal. This account stands in for Administrators (owner and trusted), and the ancestor
# walk ends at the temp fixture: the real ancestors were checked above.
$script:fixture = Join-Path ([IO.Path]::GetTempPath()) ('dotvoice-protected-' + [guid]::NewGuid().ToString('N'))
function Get-Rehearsal([string]$Name, [string]$Old, [string]$New) {
    $text = $bodies[$Name].Replace($Old, $New)
    if ($text -eq $bodies[$Name]) { throw ('The rehearsal no longer fits ' + $Name) }
    return [scriptblock]::Create($text)
}
. (Get-Rehearsal 'Test-DotVoiceAcl' "'S-1-5-18', " "'S-1-5-18', '$user', ")
. (Get-Rehearsal 'New-DotVoiceProtectedAcl' "::new('S-1-5-32-544')" "::new('$user')")
. (Get-Rehearsal 'Assert-DotVoiceProtectedAcl' 'while ($ancestor) {' 'while ($ancestor -and $ancestor.StartsWith($script:fixture, [StringComparison]::OrdinalIgnoreCase)) {')
$script:calls = [Collections.Generic.List[string]]::new()
function Stop-DotVoiceProtectedCopy($Paths) { $script:calls.Add('stop'); [pscustomobject]@{ WasRunning=$false; TaskXml=$null; TaskSddl=$null; WasEnabled=$true } }
function Set-DotVoiceTask($Paths, $UserSid) { $script:calls.Add('task') }
function Resume-DotVoiceProtectedCopy($State) { $script:calls.Add('resume') }
function Restore-DotVoiceTask($State, $UserSid, [switch]$DeferResume) { $script:calls.Add('restore') }
function Get-DotVoiceTaskInfo($Paths) { [pscustomobject]@{ task_exists=$false } }
function Set-OthersWrite([string]$Path, [bool]$Allowed) {
    # The DACL alone: Set-Acl also writes the SACL, which needs SeSecurityPrivilege.
    $folder = Get-Item -LiteralPath $Path -Force
    $acl = $folder.GetAccessControl('Access')
    $rule = [Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new('S-1-5-11'), 'Modify', 'None', 'None', 'Allow')
    if ($Allowed) { $acl.AddAccessRule($rule) } else { [void]$acl.RemoveAccessRuleAll($rule) }
    $folder.SetAccessControl($acl)
}
try {
    New-DotVoiceProtectedDirectory $script:fixture
    $source = Join-Path $script:fixture 'source'
    New-Item -ItemType Directory -Path (Join-Path $source 'core') -Force | Out-Null
    $entries = foreach ($name in @('DotVoice.exe', 'core\dotvoice-core.exe', 'README.md', 'agent.json')) {
        $path = Join-Path $source $name
        [IO.File]::WriteAllText($path, $(if ($name -eq 'agent.json') { '{"agent_protocol":1}' } else { "fixture $name" }))
        [pscustomobject]@{ path = $name; sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash }
    }
    [IO.File]::WriteAllText((Join-Path $source 'installed-files.json'), (ConvertTo-Json @($entries) -Compress))
    [IO.File]::WriteAllText((Join-Path $source 'installed.json'), '{"scope":"current-user","version":"0.14.1"}')
    $parent = Join-Path $script:fixture 'pf'
    New-DotVoiceProtectedDirectory $parent
    $paths = [pscustomobject]@{ Source=$source; Parent=$parent; Protected=(Join-Path $parent 'DotVoice') }
    $verified = Get-DotVoiceSource $source

    Install-DotVoiceProtectedCopy $paths $verified $user
    Assert-True (($script:calls -join ',') -eq 'stop,task,resume') ('Unexpected first enable: ' + ($script:calls -join ','))
    $pin = Get-DotVoicePin $paths.Protected
    Assert-True ($pin.version -eq '0.14.1' -and @($pin.files).Count -eq 4) 'The pinned copy lost its version or entries.'
    Assert-True ((Get-Content -LiteralPath (Join-Path $paths.Protected 'pinned.json') -Raw -Encoding UTF8).Contains('"files":[')) 'Windows PowerShell wrapped the pinned file list.'
    foreach ($name in @('Temp')) {
        $rules = @((Get-Acl -LiteralPath (Join-Path $paths.Protected $name)).GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) | Where-Object { $_.IdentityReference.Value -eq 'S-1-3-4' })
        Assert-True ($rules.Count -eq 1 -and [int64]$rules[0].FileSystemRights -eq 0x1200a9) ($name + ' lacks its OWNER RIGHTS rule.')
    }
    # Temporary agent files may belong to the user and carry its own grants: checked as a folder,
    # never walked. The same grant on a program folder is refused.
    $cache = Join-Path $paths.Protected 'Temp\agent-cache'
    New-Item -ItemType Directory -Path $cache -Force | Out-Null
    Set-OthersWrite $cache $true
    [void](Get-DotVoicePin $paths.Protected)
    $script:cases++
    Set-OthersWrite (Join-Path $paths.Protected 'core') $true
    Assert-Rejected { Get-DotVoicePin $paths.Protected } 'A program folder others may write was trusted.'
    Set-OthersWrite (Join-Path $paths.Protected 'core') $false
    [void](Get-DotVoicePin $paths.Protected)
    $script:cases++

    # A refresh moves the old copy, profile and all, aside and leaves nothing behind.
    $uiFailure = Join-Path $paths.Protected 'Temp\ui-failure.json'
    [IO.File]::WriteAllText($uiFailure, '{"version":"0.14.1","runtime":"156.0.1.0","error":"fixture","at":42}')
    Assert-True (Test-Path -LiteralPath $uiFailure) 'The UI failure marker fixture was not created.'
    $script:calls.Clear()
    Install-DotVoiceProtectedCopy $paths $verified $user
    Assert-True (($script:calls -join ',') -eq 'stop,task,resume') ('Unexpected refresh: ' + ($script:calls -join ','))
    Assert-True (@(Get-ChildItem -LiteralPath $parent -Force).Count -eq 1) 'A stage or backup folder was left behind.'
    Assert-True (!(Test-Path -LiteralPath $cache)) 'The refreshed copy kept old agent Temp files.'
    Assert-True (!(Test-Path -LiteralPath $uiFailure)) 'The refreshed copy kept the old Temp UI failure marker.'
    Remove-DotVoiceProtectedTree $paths.Protected $parent
    Assert-True (!@(Get-ChildItem -LiteralPath $parent -Force).Count) 'The copy was not removed.'
} finally {
    if (Test-Path -LiteralPath $script:fixture) { Remove-Item -LiteralPath $script:fixture -Recurse -Force }
}
Write-Output "$script:cases live protected-copy cases passed. Real folders were only read."
