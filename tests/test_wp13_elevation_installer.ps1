# Parse only function definitions; never run an installer or touch an installed copy.
$ErrorActionPreference = 'Stop'
$helper = Join-Path (Split-Path -Parent $PSScriptRoot) 'installer\protected-copy.ps1'
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($helper, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$functionBodies = @{}
foreach ($statement in $ast.EndBlock.Statements) {
    if ($statement -isnot [Management.Automation.Language.FunctionDefinitionAst]) { throw 'The embedded helper must contain functions only.' }
    $functionBodies[$statement.Name] = $statement.Extent.Text
    . ([scriptblock]::Create($statement.Extent.Text))
}
$installAst = [Management.Automation.Language.Parser]::ParseFile((Join-Path (Split-Path -Parent $PSScriptRoot) 'installer\install.ps1'), [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
$uninstallAst = [Management.Automation.Language.Parser]::ParseFile((Join-Path (Split-Path -Parent $PSScriptRoot) 'installer\uninstall.ps1'), [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($name in @('Get-DotVoiceProcessPath', 'Test-DotVoiceInstallProcess')) {
    $function = $installAst.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true)
    . ([scriptblock]::Create($function.Extent.Text))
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

function Get-DotVoiceNativeProcessPath($ProcessId) { return $script:nativePath }
$script:nativePath = 'C:\Program Files\DotVoice\DotVoice.exe'
Assert-True (!(Test-DotVoiceInstallProcess ([pscustomobject]@{Path=$null;Id=123}) 'C:\Users\Test\AppData\Local\Programs\DotVoice')) 'A protected instance blocked the per-user update.'
$script:nativePath = $null
Assert-True (Test-DotVoiceInstallProcess ([pscustomobject]@{Path=$null;Id=123}) 'C:\Users\Test\AppData\Local\Programs\DotVoice') 'An unidentified instance must block file replacement.'
Assert-True (Test-DotVoiceInstallProcess ([pscustomobject]@{Path='C:\Users\Test\AppData\Local\Programs\DotVoice\DotVoice.exe';Id=123}) 'C:\Users\Test\AppData\Local\Programs\DotVoice') 'A running per-user instance must block replacement.'

foreach ($bad in @('../outside.exe', 'core/../outside.exe', 'C:\evil.exe', '\\server\x', 'core/x:ads', 'core//x', 'core/x.', 'core/CON', 'installed.json', 'pinned.json', 'core/x ')) {
    Assert-Rejected { Resolve-DotVoiceManifestPath 'C:\test\DotVoice' $bad } ('Unsafe manifest path accepted: ' + $bad)
}
Assert-True ((Resolve-DotVoiceManifestPath 'C:\test\DotVoice' 'core/_internal/a.dll') -eq 'C:\test\DotVoice\core\_internal\a.dll') 'A valid manifest path was rejected.'
Assert-True ((Compare-DotVoiceVersion '0.13.0' '0.12.0') -gt 0) 'A newer release must refresh.'
Assert-True ((Compare-DotVoiceVersion '0.13.0' '0.13.0') -eq 0) 'The same version must not refresh.'
Assert-Rejected { Compare-DotVoiceVersion '0.13.0-malware' '0.12.0' } 'A malformed version was accepted.'

# ACL evaluation reads real security descriptors written as SDDL; nothing on the disk is read or changed.
function New-SddlAcl([string]$Sddl) {
    $acl = [Security.AccessControl.DirectorySecurity]::new()
    $acl.SetSecurityDescriptorSddlForm($Sddl)
    return $acl
}
function New-TestAce($Sid, $Rights, [string]$Flags = '') {
    $mask = if ($Rights -is [int]) { [int64]$Rights } else { [int64][Security.AccessControl.FileSystemRights]$Rights }
    '(A;{0};0x{1:x};;;{2})' -f $Flags, ($mask -band 4294967295), $Sid
}
function New-TestAcl($Owner, [string[]]$Aces) { New-SddlAcl ('O:' + $Owner + 'D:P' + ($Aces -join '')) }
$admin = 'S-1-5-32-544'; $system = 'S-1-5-18'; $user = 'S-1-5-21-1-2-3-1001'
Assert-True (Test-DotVoiceAcl (New-TestAcl $admin @((New-TestAce $admin 'FullControl'), (New-TestAce $system 'FullControl'), (New-TestAce 'S-1-5-32-545' 'ReadAndExecute')))) 'Safe ACL rejected.'
Assert-True (!(Test-DotVoiceAcl (New-TestAcl $user @((New-TestAce $admin 'FullControl'))))) 'A user-owned folder was trusted.'
Assert-True (!(Test-DotVoiceAcl (New-TestAcl $admin @()))) 'An empty DACL was trusted.'
Assert-True (!(Test-DotVoiceAcl (New-SddlAcl 'O:BAD:NO_ACCESS_CONTROL'))) 'A missing DACL was trusted.'
foreach ($right in @('WriteData', 'AppendData', 'Delete', 'DeleteSubdirectoriesAndFiles', 'ChangePermissions', 'TakeOwnership', 'WriteAttributes', 'WriteExtendedAttributes', 268435456, 1073741824)) {
    Assert-True (!(Test-DotVoiceAcl (New-TestAcl $admin @((New-TestAce $user $right))))) ('User right trusted: ' + $right)
}
Assert-True (Test-DotVoiceAcl (New-TestAcl $admin @((New-TestAce $user 'FullControl' 'OICIIO')))) 'Inherit-only ACE is not effective on this node.'
Assert-True (Test-DotVoiceAcl (New-TestAcl $admin @((New-TestAce $user 'CreateDirectories'))) -Ancestor) 'An ancestor may allow unrelated sibling folders.'
Assert-True (!(Test-DotVoiceAcl (New-TestAcl $admin @((New-TestAce $user 'DeleteSubdirectoriesAndFiles'))) -Ancestor)) 'A parent that can replace the protected directory was trusted.'
Assert-True (!(Test-DotVoiceAcl (New-TestAcl $user @((New-TestAce $admin 'FullControl'))) -Ancestor)) 'A user-owned parent can change its DACL.'
# Windows 11's own descriptors. The app-package rules (AC, S-1-15-2-2) have no account name to
# translate back, and 0.13.1 - 0.14.0 refused Program Files on every PC because of them.
$trustedInstaller = 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464'
$programFiles = "O:${trustedInstaller}G:${trustedInstaller}D:PAI(A;OICIIO;GA;;;CO)(A;OICIIO;GA;;;SY)(A;;0x1301bf;;;SY)(A;OICIIO;GA;;;BA)(A;;0x1301bf;;;BA)(A;OICIIO;GXGR;;;BU)(A;;0x1200a9;;;BU)(A;CIIO;GA;;;$trustedInstaller)(A;;FA;;;$trustedInstaller)(A;;0x1200a9;;;AC)(A;OICIIO;GXGR;;;AC)(A;;0x1200a9;;;S-1-15-2-2)(A;OICIIO;GXGR;;;S-1-15-2-2)"
$systemDrive = "O:${trustedInstaller}G:${trustedInstaller}D:PAI(A;;LC;;;AU)(A;OICIIO;SDGXGWGR;;;AU)(A;OICI;FA;;;SY)(A;OICI;FA;;;BA)(A;OICI;0x1200a9;;;BU)(A;;0x1000a1;;;S-1-15-3-65536-1888954469-739942743-1668119174-2468466756-4239452838-1296943325-355587736-700089176)"
Assert-True (Test-DotVoiceAcl (New-SddlAcl $programFiles)) 'The standard Program Files folder was refused.'
Assert-True (Test-DotVoiceAcl (New-SddlAcl $systemDrive) -Ancestor) 'The system drive was refused as an ancestor.'
Assert-True (!(Test-DotVoiceAcl (New-SddlAcl $systemDrive))) 'Any account may add files to the system drive itself.'
Assert-True (Test-DotVoiceTaskSecurity ('O:BAG:BAD:P(A;;FA;;;BA)(A;;GRGX;;;' + $user + ')')) 'A safe task descriptor was rejected.'
# As the scheduler stores that request: GRGX as file rights, plus its own FR for the task's user.
Assert-True (Test-DotVoiceTaskSecurity ('O:BAD:(A;;FA;;;SY)(A;;FA;;;BA)(A;;0x1200a9;;;' + $user + ')(A;;FR;;;' + $user + ')')) 'The registered task as Windows stores it was rejected.'
Assert-True (!(Test-DotVoiceTaskSecurity ('O:BAD:(A;;FA;;;BA)(A;;0x1200ab;;;' + $user + ')'))) 'A task the user can write was trusted.'
Assert-True (!(Test-DotVoiceTaskSecurity ('O:' + $user + 'G:BAD:P(A;;GRGX;;;' + $user + ')'))) 'A user-owned task was trusted.'
Assert-True (!(Test-DotVoiceTaskSecurity 'O:BAG:BAD:P(A;;GA;;;BU)')) 'A writable task descriptor was trusted.'
$directoryAcl = New-DotVoiceProtectedAcl -Directory
$fileAcl = New-DotVoiceProtectedAcl
$runtimeAcl = New-DotVoiceProtectedAcl -Directory -Runtime
Assert-True ($directoryAcl.AreAccessRulesProtected -and (Test-DotVoiceAcl $directoryAcl)) 'Atomic directory creation ACL is unsafe.'
Assert-True ($fileAcl.AreAccessRulesProtected -and (Test-DotVoiceAcl $fileAcl)) 'Atomic file creation ACL is unsafe.'
$ownerRights = @($runtimeAcl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) | Where-Object { $_.IdentityReference.Value -eq 'S-1-3-4' })
Assert-True ($runtimeAcl.AreAccessRulesProtected -and (Test-DotVoiceAcl $runtimeAcl) -and $ownerRights.Count -eq 1 -and [int64]$ownerRights[0].FileSystemRights -eq 0x1200a9 -and $ownerRights[0].InheritanceFlags -eq 'ContainerInherit, ObjectInherit') 'Runtime folders do not keep what WebView2 creates read-only to its owner.'
Assert-True (!@($directoryAcl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]) | Where-Object { $_.IdentityReference.Value -eq 'S-1-3-4' }).Count) 'Program folders carry the runtime rule.'
Assert-True (@([IO.FileStream].GetConstructors() | Where-Object { $parameters=$_.GetParameters(); $parameters.Count -eq 7 -and $parameters[6].ParameterType -eq [Security.AccessControl.FileSecurity] }).Count -gt 0) 'Windows PowerShell cannot create a file with an atomic security descriptor.'
Assert-True (@([IO.Directory].GetMethods() | Where-Object { $_.Name -eq 'CreateDirectory' -and $_.GetParameters().Count -eq 2 -and $_.GetParameters()[1].ParameterType -eq [Security.AccessControl.DirectorySecurity] }).Count -gt 0) 'Windows PowerShell cannot create a directory with an atomic security descriptor.'

# Hash validation and transaction ordering are mocked below: no task, UAC, or filesystem writes.
function Assert-DotVoiceNoReparse($Path) { }
function Get-FileHash($LiteralPath, $Algorithm) { [pscustomobject]@{ Hash=$script:hash } }
function Get-Item($LiteralPath, [switch]$Force, $ErrorAction) { [pscustomobject]@{ PSIsContainer=$false; Attributes=0 } }
$script:hash = 'a' * 64
$entries = @([pscustomobject]@{ path='DotVoice.exe'; sha256=('a' * 64) }, [pscustomobject]@{ path='core/dotvoice-core.exe'; sha256=('a' * 64) })
Test-DotVoiceManifestFiles 'C:\test\DotVoice' $entries
$script:cases++
$script:hash = 'b' * 64
Assert-Rejected { Test-DotVoiceManifestFiles 'C:\test\DotVoice' $entries } 'Tampered payload was accepted.'
$script:hash = 'a' * 64
Assert-Rejected { Test-DotVoiceManifestFiles 'C:\test\DotVoice' @($entries[0], $entries[0]) } 'Duplicate manifest path was accepted.'
Assert-Rejected { Test-DotVoiceManifestFiles 'C:\test\DotVoice' @($entries[0]) } 'Missing core was accepted.'

# Transaction tests mock every write and task operation, including rollback failures.
function New-Item($ItemType, $Path, $ErrorAction) { $script:existing[$Path]=$true; $script:events.Add('new:' + [IO.Path]::GetFileName($Path)) }
function New-DotVoiceProtectedDirectory($Path, [switch]$Runtime) {
    $script:existing[$Path]=$true; $script:events.Add('new:' + [IO.Path]::GetFileName($Path))
    if ($Runtime) { $script:events.Add('runtime:' + [IO.Path]::GetFileName($Path)) }
}
function Get-Acl($LiteralPath) { New-TestAcl $admin @((New-TestAce $admin 'FullControl')) }
function Get-DotVoiceTree($Root, $Opaque) { }
function Copy-DotVoiceProtectedFile($Source, $Destination) { $script:events.Add('copy') }
function Write-DotVoiceProtectedText($Path, $Text) { $script:events.Add('write:' + [IO.Path]::GetFileName($Path)) }
function Test-Path($LiteralPath) { return $script:existing.ContainsKey($LiteralPath) -and $script:existing[$LiteralPath] }
function Assert-DotVoiceProtectedAcl($Root, [switch]$Copy) { $script:events.Add('verify-acl:' + [IO.Path]::GetFileName($Root) + $(if ($Copy) { ':copy' })) }
function Get-DotVoicePin($Root) {
    $script:events.Add('verify:' + [IO.Path]::GetFileName($Root))
    if ($script:failStage -and $Root -like '*DotVoice-stage-*') { throw 'mock stage hash mismatch' }
    return [pscustomobject]@{version='0.12.0'}
}
function Move-Item($LiteralPath, $Destination, $ErrorAction) {
    $script:events.Add('move:' + [IO.Path]::GetFileName($LiteralPath) + ':' + [IO.Path]::GetFileName($Destination))
    $script:existing[$LiteralPath]=$false; $script:existing[$Destination]=$true
}
function Set-DotVoiceTask($Paths, $UserSid) { $script:events.Add('task'); if ($script:failTask) { throw 'mock scheduler denied' } }
function Stop-DotVoiceProtectedCopy($Paths) { $script:events.Add('stop'); [pscustomobject]@{WasRunning=$true;WasEnabled=$true;TaskXml='old';TaskSddl='safe'} }
function Resume-DotVoiceProtectedCopy($State) { $script:events.Add('restart') }
function Restore-DotVoiceTask($State, $UserSid) { if ($State) { $script:events.Add('restore-task') } }
function Remove-DotVoiceProtectedTree($Root, $Parent) {
    $script:events.Add('remove:' + [IO.Path]::GetFileName($Root))
    if ($script:failBackupCleanup -and $Root -like '*DotVoice-backup-*') { throw 'mock backup file locked' }
    if ($script:failStageCleanup -and $Root -like '*DotVoice-stage-*') { throw 'mock stage file locked' }
    $script:existing[$Root]=$false
}
function Reset-Transaction {
    $script:events = [Collections.Generic.List[string]]::new()
    $script:existing = @{ 'C:\test\DotVoice'=$true }
    $script:failStage = $false; $script:failTask = $false; $script:failBackupCleanup = $false; $script:failStageCleanup = $false
}
$paths = [pscustomobject]@{Source='C:\source\DotVoice'; Parent='C:\test'; Protected='C:\test\DotVoice'}
$source = [pscustomobject]@{version='0.13.0'; manifest_sha256=('a' * 64); files=@()}
Reset-Transaction
Install-DotVoiceProtectedCopy $paths $source $user
$stageVerify = $script:events.FindIndex([Predicate[string]]{param($value) $value -like 'verify:DotVoice-stage-*'})
$oldMove = $script:events.FindIndex([Predicate[string]]{param($value) $value -like 'move:DotVoice:DotVoice-backup-*'})
Assert-True ($stageVerify -ge 0 -and $oldMove -gt $stageVerify) 'Old files moved before the stage was fully verified.'
Assert-True ($script:events.IndexOf('stop') -gt $stageVerify -and $oldMove -gt $script:events.IndexOf('stop')) 'Old processes stopped before staging was safe, or after files moved.'
Assert-True ($script:events.IndexOf('task') -gt $script:events.IndexOf('verify:DotVoice')) 'Task changed before published files were verified.'
Assert-True (@($script:events | Where-Object { $_ -like 'remove:DotVoice-backup-*' }).Count -eq 1) 'Successful refresh did not clean its backup.'
Assert-True ($script:events.IndexOf('restart') -gt $script:events.IndexOf('task')) 'Task restarted before the safe action was registered.'
Assert-True (!$script:events.Contains('runtime:WebView2') -and $script:events.Contains('runtime:Temp')) 'Only agent Temp may be created as a runtime folder.'
Assert-True ($script:events.Contains('verify-acl:DotVoice:copy')) 'The old copy was checked as a plain tree, WebView2 profile and all.'
Reset-Transaction; $script:failStage=$true
Assert-Rejected { Install-DotVoiceProtectedCopy $paths $source $user } 'Stage hash failure was ignored.'
Assert-True ($script:existing[$paths.Protected] -and !(@($script:events | Where-Object { $_ -like 'move:*' }).Count)) 'Invalid stage disturbed the safe existing copy.'
Assert-True (!$script:events.Contains('stop')) 'A failed stage stopped the working old instance.'
# 0.14.13: a staged copy a scanner still holds never replaces the reason the update failed.
Reset-Transaction; $script:failStage=$true; $script:failStageCleanup=$true
$stageError=$null
try { Install-DotVoiceProtectedCopy $paths $source $user } catch { $stageError=$_.Exception.Message }
Assert-True ($stageError -eq 'mock stage hash mismatch') "The stage cleanup replaced the reason the update failed: $stageError"
Reset-Transaction; $script:failTask=$true
Assert-Rejected { Install-DotVoiceProtectedCopy $paths $source $user } 'Task registration failure was ignored.'
Assert-True ($script:existing[$paths.Protected] -and @($script:events | Where-Object { $_ -like 'move:DotVoice-backup-*:DotVoice' }).Count -eq 1) 'Task failure did not restore the previous protected copy.'
Assert-True $script:events.Contains('restore-task') 'Task failure did not restore the old task.'

Reset-Transaction; $script:failBackupCleanup=$true
$cleanupError=$null
try { Install-DotVoiceProtectedCopy $paths $source $user } catch { $cleanupError=$_.Exception.Message }
$retainedBackup = @($script:existing.Keys | Where-Object { $_ -like '*DotVoice-backup-*' -and $script:existing[$_] })
Assert-True ($script:events.Contains('restart')) 'Backup cleanup failure prevented restarting the committed refresh.'
Assert-True ($script:existing[$paths.Protected] -and $retainedBackup.Count -eq 1) 'Backup cleanup failure removed the committed copy or its retained backup.'
Assert-True (!$script:events.Contains('restore-task') -and !@($script:events | Where-Object { $_ -like 'move:DotVoice-backup-*:DotVoice' }).Count) 'Backup cleanup failure rolled back a committed refresh.'
# 0.14.12: and it is no failure. Thrown, the shell said "设置未更改" about an update that was in place.
Assert-True (!$cleanupError) "A committed refresh was reported as failed: $cleanupError"
function Get-ChildItem($LiteralPath, [switch]$Directory, [switch]$Force, [switch]$Recurse, $ErrorAction) {
    if ($LiteralPath -eq 'C:\test') { $script:existing.Keys | Where-Object { $_ -like '*DotVoice-backup-*' -and $script:existing[$_] } | ForEach-Object { [pscustomobject]@{Name=[IO.Path]::GetFileName($_);FullName=$_} } }
}
$script:failBackupCleanup=$false
Install-DotVoiceProtectedCopy $paths $source $user
Assert-True (!@($script:existing.Keys | Where-Object { $_ -like '*DotVoice-backup-*' -and $script:existing[$_] }).Count) 'The files an earlier update had to leave behind were not removed by the next one.'
# 0.14.13: so is a copy a failed update had staged (0.14.12 matched backups only).
$leftStage = 'C:\test\DotVoice-stage-' + ('c' * 32)
$script:existing[$leftStage] = $true
function Get-ChildItem($LiteralPath, [switch]$Directory, [switch]$Force, [switch]$Recurse, $ErrorAction) {
    if ($LiteralPath -eq 'C:\test') { $script:existing.Keys | Where-Object { $_ -like '*DotVoice-*-*' -and $script:existing[$_] } | ForEach-Object { [pscustomobject]@{Name=[IO.Path]::GetFileName($_);FullName=$_} } }
}
Remove-DotVoiceOldBackups $paths
Assert-True (!$script:existing[$leftStage]) 'A copy a failed update had staged was never removed.'
Remove-Item Function:\Get-ChildItem

# A successful first registration can still fail its descriptor readback.
. ([scriptblock]::Create($functionBodies['Set-DotVoiceTask']))
. ([scriptblock]::Create($functionBodies['Restore-DotVoiceTask']))
function Stop-DotVoiceProtectedCopy($Paths) {
    $script:events.Add('stop')
    $script:taskEnabled=$false
    [pscustomobject]@{WasRunning=($null -ne $script:previousTask);WasEnabled=$true;TaskXml=$script:previousTask;TaskSddl='safe'}
}
function Resume-DotVoiceProtectedCopy($State) { $script:events.Add('restart'); $script:taskEnabled=$State.WasEnabled }
function Get-DotVoiceTaskInfo($Paths) { [pscustomobject]@{task_exists=$script:taskExists} }
function Get-DotVoiceScheduler {
    $folder = [pscustomobject]@{}
    $folder | Add-Member ScriptMethod RegisterTask {
        param($Name, $Xml, $Flags, $Sid, $Password, $Logon, $Sddl)
        $definition = [xml]$Xml
        $restoring = $definition.Task.Actions.Exec.Command -eq 'old'
        $script:events.Add($(if ($restoring) { 'restore-task' } else { 'register-task' }))
        if (!$restoring -and $definition.Task.Settings.Priority -ne '4') { $script:events.Add('below-normal') }
        $script:taskEnabled = $definition.Task.Settings.Enabled -ne 'false'
        if ($script:taskEnabled) { $script:events.Add('concurrent-launch'); $script:replacementLocked=$true }
        $script:taskExists=$true
        $task = [pscustomobject]@{}
        $task | Add-Member ScriptMethod GetSecurityDescriptor {
            param($Flags)
            if ($script:descriptorFailure) { throw 'mock descriptor readback denied' }
            return 'O:BAG:BAD:P(A;;FA;;;BA)'
        }
        return $task
    }
    $folder | Add-Member ScriptMethod DeleteTask {
        param($Name, $Flags)
        $script:events.Add('delete-task')
        if ($script:failDelete) { throw 'mock task deletion denied' }
        $script:taskExists=$false; $script:taskEnabled=$false; $script:replacementLocked=$false
    }
    return $folder
}
Reset-Transaction
$script:existing[$paths.Protected]=$false; $script:previousTask=$null; $script:taskExists=$false; $script:failDelete=$false; $script:descriptorFailure=$true
Assert-Rejected { Install-DotVoiceProtectedCopy $paths $source $user } 'Descriptor readback failure was ignored after the first registration.'
Assert-True ($script:events.Contains('register-task') -and !$script:taskExists) 'A failed first enable left its newly registered task behind.'
Assert-True ($script:events.IndexOf('delete-task') -ge 0 -and $script:events.IndexOf('delete-task') -lt $script:events.IndexOf('remove:DotVoice') -and !$script:existing[$paths.Protected]) 'A failed first enable removed files before deleting its task.'
Assert-True (!$script:events.Contains('concurrent-launch')) 'A replacement task became runnable before descriptor verification committed.'
Reset-Transaction
$script:existing[$paths.Protected]=$false; $script:taskExists=$false; $script:failDelete=$true
Assert-Rejected { Install-DotVoiceProtectedCopy $paths $source $user } 'A rollback task-deletion failure was ignored.'
Assert-True ($script:taskExists -and $script:existing[$paths.Protected] -and !$script:events.Contains('remove:DotVoice')) 'Rollback removed the executable while its new task still existed.'
function Remove-DotVoiceProtectedTree($Root, $Parent) {
    $script:events.Add('remove:' + [IO.Path]::GetFileName($Root))
    if ($Root -eq $paths.Protected -and $script:replacementLocked) { throw 'mock concurrently launched replacement locked its executable' }
    $script:existing[$Root]=$false
}
Reset-Transaction
$script:previousTask='<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><Settings><Enabled>true</Enabled></Settings><Actions><Exec><Command>old</Command></Exec></Actions></Task>'
$script:taskExists=$true; $script:failDelete=$false; $script:replacementLocked=$false
Assert-Rejected { Install-DotVoiceProtectedCopy $paths $source $user } 'Descriptor readback failure was ignored during refresh.'
Assert-True ($script:events.Contains('restore-task') -and !$script:events.Contains('delete-task') -and $script:existing[$paths.Protected]) 'Refresh failure did not restore the predecessor task and files.'
Assert-True ($script:events.IndexOf('restore-task') -lt $script:events.IndexOf('remove:DotVoice')) 'Refresh rollback removed files before restoring its predecessor task.'
$restoredFiles = $script:events.FindIndex([Predicate[string]]{param($value) $value -like 'move:DotVoice-backup-*:DotVoice'})
Assert-True ($restoredFiles -ge 0 -and $script:events.IndexOf('restart') -gt $restoredFiles) 'The predecessor restarted before its original files were restored.'
Assert-True (!$script:events.Contains('concurrent-launch') -and $script:taskEnabled) 'The predecessor became runnable before its files were restored, or stayed disabled afterward.'
Reset-Transaction
$script:previousTask=$script:previousTask.Replace('<Enabled>true</Enabled>', '')
Assert-Rejected { Install-DotVoiceProtectedCopy $paths $source $user } 'Descriptor failure was ignored for predecessor XML with default enabled settings.'
Assert-True (!$script:events.Contains('concurrent-launch') -and $script:taskEnabled) 'A predecessor with default enabled settings became runnable during rollback.'
Reset-Transaction; $script:descriptorFailure=$false
Install-DotVoiceProtectedCopy $paths $source $user
Assert-True (!$script:events.Contains('concurrent-launch') -and $script:taskEnabled -and $script:events.IndexOf('restart') -gt $script:events.IndexOf('register-task')) 'A committed replacement ran during registration or was not enabled afterward.'
Assert-True (!$script:events.Contains('below-normal')) 'The task would start the pen and microphone below normal priority (the scheduler default 7).'
# A task disabled earlier (by hand, or left so by a rollback) came out of every 重新加固 disabled again.
function Stop-DotVoiceProtectedCopy($Paths) {
    $script:events.Add('stop'); $script:taskEnabled=$false
    [pscustomobject]@{WasRunning=$false;WasEnabled=$false;TaskXml=$script:previousTask;TaskSddl='safe'}
}
Reset-Transaction
Install-DotVoiceProtectedCopy $paths $source $user
Assert-True $script:taskEnabled 'A refresh the user asked for left the task disabled.'
Reset-Transaction; $script:descriptorFailure=$true
Assert-Rejected { Install-DotVoiceProtectedCopy $paths $source $user } 'Descriptor readback failure was ignored.'
Assert-True (!$script:taskEnabled) 'A rolled-back refresh enabled a task that had been disabled.'
$script:descriptorFailure=$false

# Refresh accepts a verified equal version for re-hardening, but refuses downgrades.
function Get-DotVoicePaths($SourceRoot) { return $paths }
function Assert-DotVoiceAdministrator($UserSid) { }
function Get-DotVoiceTaskInfo($Paths) { [pscustomobject]@{task_exists=$true;task_ours=$true;protected_task=$true;legacy_task=$false} }
function Get-DotVoiceSource($Root) { return $source }
function Get-DotVoicePin($Root) { [pscustomobject]@{version=$script:pinVersion} }
function Get-DotVoiceProtectedStatus($Paths) { [pscustomobject]@{pin_ok=$true} }
function Install-DotVoiceProtectedCopy($Paths, $Source, $UserSid) { $script:installed=$true }
$script:installed=$false; $script:pinVersion='0.13.0'
Invoke-DotVoiceProtectedCopy -Action Refresh -UserSid $user | Out-Null
Assert-True $script:installed 'Equal version cannot be re-hardened for protocol migration.'
$script:pinVersion='0.14.0'
Assert-Rejected { Invoke-DotVoiceProtectedCopy -Action Refresh -UserSid $user } 'Downgrade was allowed.'
$script:pinVersion='0.12.0'
Invoke-DotVoiceProtectedCopy -Action Refresh -UserSid $user | Out-Null
Assert-True $script:installed 'Newer verified version was not installed.'
function Get-DotVoiceSource($Root) { throw 'mock source mismatch' }
$script:installed=$false
Assert-Rejected { Invoke-DotVoiceProtectedCopy -Action Refresh -UserSid $user } 'Unverified source was accepted.'
Assert-True (!$script:installed) 'Unverified source modified protected files.'

# New agents must exit in order before replacement; helper force-stop remains legacy-only.
. ([scriptblock]::Create($functionBodies['Stop-DotVoiceProtectedCopy']))
. ([scriptblock]::Create($functionBodies['Resume-DotVoiceProtectedCopy']))
$script:taskRuns=0
$script:fakeTask = [pscustomobject]@{Xml='<old />';Enabled=$true;State=4}
$script:fakeTask | Add-Member ScriptMethod GetSecurityDescriptor { param($Flags) 'O:BAG:BAD:P(A;;FA;;;BA)' }
$script:fakeTask | Add-Member ScriptMethod Run { param($Arguments) $script:taskRuns++ }
function Get-DotVoiceTaskInfo($Paths) { [pscustomobject]@{task_exists=$true;task_ours=$true;task_secure=$true;protected_task=$true;legacy_task=$false;task=$script:fakeTask} }
$script:capable=$true; $script:running=$true; $script:foreign=$false; $script:waitMilliseconds=0
function Test-DotVoiceAgentCapability($Paths) { return $script:capable }
function Get-DotVoiceSessionId { return 7 }
function Get-DotVoiceProtectedProcesses($Paths, [switch]$AllSessions) {
    if ($script:running) { [pscustomobject]@{Id=1;Path=(Join-Path $paths.Protected 'DotVoice.exe');SessionId=$(if ($script:foreign) { 9 } else { 7 })} }
}
function Get-DotVoiceWaitMilliseconds { return $script:waitMilliseconds }
function Start-Sleep($Milliseconds) { $script:waitMilliseconds += 16000 }
function Stop-Process { throw 'New agents must never be forcibly stopped.' }
Assert-Rejected { Stop-DotVoiceProtectedCopy $paths } 'A live agent was accepted for replacement.'
$script:foreign=$true
Assert-Rejected { Stop-DotVoiceProtectedCopy $paths } 'A running agent in another session was accepted for replacement.'
$script:running=$false; $script:foreign=$false; $script:taskRuns=0
$stopped=Stop-DotVoiceProtectedCopy $paths
Assert-True (!$stopped.WasRunning -and !$script:fakeTask.Enabled) 'An exited agent was not safely disabled for replacement.'
$stopped.WasRunning=$true
Resume-DotVoiceProtectedCopy $stopped
Assert-True ($script:fakeTask.Enabled -and $script:taskRuns -eq 1) 'Verified agent recovery was not allowed.'
$script:capable=$false
Resume-DotVoiceProtectedCopy $stopped
Assert-True (!$script:fakeTask.Enabled -and $script:taskRuns -eq 1) 'Legacy recovery re-enabled an old administrator WebView.'

# Status never calls a mutation, and retains the pinned version when the pin fails.
. ([scriptblock]::Create($functionBodies['Get-DotVoiceProtectedStatus']))
$script:statusTask = [pscustomobject]@{task_exists=$true;task_ours=$true;protected_task=$true;task_secure=$true;task_path=(Join-Path $paths.Protected 'DotVoice.exe');legacy_task=$false}
$script:badPin=$false; $script:badSource=$false
function Get-DotVoiceAgentProtocol($Root, $Entries) { return 1 }
function Get-DotVoiceTaskInfo($Paths) { return $script:statusTask }
function Get-DotVoiceSource($Root) { if ($script:badSource) { throw 'mock bad source' }; [pscustomobject]@{version='0.13.0'} }
function Get-DotVoicePin($Root) { if ($script:badPin) { throw 'mock pin mismatch' }; [pscustomobject]@{version='0.12.0'} }
function Get-Content($LiteralPath, [switch]$Raw, $Encoding) { '{"version":"0.12.0"}' }
$status = Get-DotVoiceProtectedStatus $paths
Assert-True ($status.pin_ok -and $status.source_verified -and $status.refresh_available -and !$status.current) 'A verified newer source was not offered once.'
$script:badPin=$true
$status = Get-DotVoiceProtectedStatus $paths
Assert-True (!$status.pin_ok -and !$status.refresh_available -and $status.protected_version -eq '0.12.0') 'Pin mismatch lost the old version or permitted refresh.'
$script:badPin=$false; $script:badSource=$true
$status = Get-DotVoiceProtectedStatus $paths
Assert-True (!$status.source_verified -and !$status.refresh_available) 'A mismatched source was offered for refresh.'
$script:badSource=$false; $script:statusTask.task_secure=$false; $script:statusTask.task_ours=$false
$status = Get-DotVoiceProtectedStatus $paths
Assert-True ($status.protected_task -and !$status.task_ours -and !$status.pin_ok -and !$status.current -and !$status.refresh_available) 'Unsafe task ownership was presented as hardened.'

# COM method invocation wraps HRESULTs; missing tasks are ordinary first-time setup.
. ([scriptblock]::Create($functionBodies['Get-DotVoiceTaskInfo']))
$script:taskError = -2147024894
function Get-DotVoiceScheduler {
    $folder = [pscustomobject]@{}
    $folder | Add-Member ScriptMethod GetTask { param($Name) throw [Runtime.InteropServices.COMException]::new('mock task query', $script:taskError) }
    return $folder
}
Assert-True (!(Get-DotVoiceTaskInfo $paths).task_exists) 'A missing task was treated as an operational failure.'
$script:taskError = -2147024891
Assert-Rejected { Get-DotVoiceTaskInfo $paths } 'Access denied was treated as a missing task.'

# The uninstaller never trusts an exit code alone before deleting its repair helper.
$cleanup = $uninstallAst.Find({ param($node) $node -is [Management.Automation.Language.IfStatementAst] -and $node.Extent.Text.StartsWith('if ($removeAdmin)') }, $true)
$cleanupScript = [scriptblock]::Create($cleanup.Extent.Text)
$removeAdmin=$true; $target=$paths.Source; $protected=$paths.Protected; $taskName='DotVoice test'; $prev='Stop'; $schtasks='Invoke-FakeSchtasks'
$script:uacCalls=0; $script:remainingTask=1; $script:protectedPresent=$false
function Start-Process($FilePath, $ArgumentList, $Verb, $WindowStyle, [switch]$Wait, [switch]$PassThru) { if ($Verb -eq 'RunAs') { $script:uacCalls++ }; [pscustomobject]@{ExitCode=0} }
function Invoke-FakeSchtasks { $global:LASTEXITCODE=$script:remainingTask }
function Test-Path($LiteralPath) { return $script:protectedPresent }
& $cleanupScript
Assert-True ($script:uacCalls -eq 1 -and $ErrorActionPreference -eq 'Stop') 'Removal did not use exactly one UAC operation.'
$script:remainingTask=0
Assert-Rejected { & $cleanupScript } 'An incomplete task removal allowed uninstall to continue.'
$script:remainingTask=1; $script:protectedPresent=$true
Assert-Rejected { & $cleanupScript } 'A remaining protected tree allowed uninstall to continue.'

# Marker reads have one fixed protected path, and validate their small data-only contract.
. ([scriptblock]::Create($functionBodies['Get-DotVoiceSessionState']))
$script:markerJson='{"pid":1,"phase":"idle","maintenance":true}'; $script:markerPath=$null
function Assert-DotVoiceProtectedAcl($Root, [switch]$Copy) { $script:markerPath=$Root }
function Get-Content($LiteralPath, [switch]$Raw, $Encoding) { return $script:markerJson }
$marker = Get-DotVoiceSessionState $paths
Assert-True ($marker.pid -eq 1 -and $script:markerPath -eq (Join-Path $paths.Protected 'Temp\session-state.json')) 'The session marker was read from outside its protected fixed path.'
foreach ($invalid in @('{"pid":0,"phase":"idle","maintenance":true}', '{"pid":1,"maintenance":true}', '{"pid":1,"phase":"custom","maintenance":true}', '{"pid":1,"phase":"idle"}', '{"pid":1,"phase":"idle","maintenance":"true"}', '{"pid":1,"phase":"idle","maintenance":null}', 'not json')) {
    $script:markerJson=$invalid
    Assert-Rejected { Get-DotVoiceSessionState $paths } 'Malformed marker data was accepted.'
}

Write-Output "$script:cases offline protected-copy cases passed. All system effects were mocked."
