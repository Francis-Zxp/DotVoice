# Real Windows PowerShell 5.1 file/hash/metadata I/O, restricted to a project fixture.
# Task/path/ACL checks are simulated; no scheduler, product process, registry or ACL is changed.
# TEST ONLY: Test-DotVoiceIsAdministrator and Open-DotVoiceProtectedFile are replaced below so
# the current user can exercise cache writes. The production token/BA-owned-file checks stay strict.
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSVersion.Major -ne 5 -or $PSVersionTable.PSVersion.Minor -ne 1) { throw 'Use Windows PowerShell 5.1.' }
$project = Split-Path -Parent $PSScriptRoot
. (Join-Path $project 'installer\protected-copy.ps1')
# Import before installing the hash hook: WinPS exports Get-FileHash as a function, so a first
# qualified autoload during fixture setup would otherwise replace the test's wrapper.
Import-Module Microsoft.PowerShell.Utility
$script:realManifestFiles = ${function:Test-DotVoiceManifestFiles}
$script:realAdministratorCheck = ${function:Test-DotVoiceIsAdministrator}
$fixtureParent = [IO.Path]::GetFullPath((Join-Path $project 'build\review-0.14.5'))
$fixture = [IO.Path]::GetFullPath((Join-Path $fixtureParent ('speed-fixture-' + [guid]::NewGuid().ToString('N'))))
if ([IO.Path]::GetDirectoryName($fixture) -ne $fixtureParent) { throw 'Fixture escaped project.' }
$script:cases = 0
$script:proof = [Collections.Generic.List[object]]::new()
$script:hashes = [Collections.Generic.List[string]]::new()
$script:bulkChecks = 0
$script:sourceReads = 0
$script:copyAclChecks = 0
$script:cacheAclChecks = 0
$script:simulateAdministrator = $false
$script:unsafeTemp = $false
$script:unsafeCache = $false
$script:taskOurs = $true
$script:taskEnabled = $true
$script:taskSecure = $true
$script:cacheWrites = 0
$script:paths = [pscustomobject]@{ Source=(Join-Path $fixture 'never-read-source'); Parent=$fixture; Protected=(Join-Path $fixture 'DotVoice') }
function Assert-True($Value, [string]$Message) { if (!$Value) { throw $Message }; $script:cases++ }
function Assert-Fixture([string]$Path) {
    $full = [IO.Path]::GetFullPath($Path)
    if ($full -ne $fixture -and !$full.StartsWith($fixture + '\', [StringComparison]::OrdinalIgnoreCase)) { throw 'Operation escaped fixture.' }
    if ($full -eq $script:paths.Source -or $full.StartsWith($script:paths.Source + '\', [StringComparison]::OrdinalIgnoreCase)) { $script:sourceReads++; throw 'Quick/Verify touched the ordinary installation.' }
}
function Reset-Observation { $script:hashes.Clear(); $script:bulkChecks=0; $script:copyAclChecks=0; $script:cacheAclChecks=0; $script:cacheWrites=0 }
function Get-FileHash([string]$LiteralPath, [string]$Algorithm, $ErrorAction) {
    Assert-Fixture $LiteralPath
    $script:hashes.Add([IO.Path]::GetFullPath($LiteralPath))
    Microsoft.PowerShell.Utility\Get-FileHash -LiteralPath $LiteralPath -Algorithm $Algorithm -ErrorAction Stop
}
function Test-DotVoiceManifestFiles([string]$Root, [object[]]$Entries) {
    Assert-Fixture $Root
    $script:bulkChecks++
    & $script:realManifestFiles $Root $Entries
}
function Get-DotVoiceSource { $script:sourceReads++; throw 'Quick/Verify must not read the ordinary installation.' }
function Get-DotVoicePaths([string]$SourceRoot) {
    if ($SourceRoot -and $SourceRoot -ne $script:paths.Source) { throw 'Unexpected source fixture.' }
    return $script:paths
}
function Get-DotVoiceTaskInfo($Paths) {
    Assert-Fixture $Paths.Protected
    [pscustomobject]@{task_exists=$true;task_ours=$script:taskOurs;task_secure=$script:taskSecure;task_enabled=$script:taskEnabled;protected_task=$true;legacy_task=$false;task_path=(Join-Path $Paths.Protected 'DotVoice.exe')}
}
function Get-DotVoiceScheduler { throw 'Real scheduler access is forbidden in this test.' }
function Set-Acl { throw 'ACL mutation is forbidden in this test.' }
function Assert-DotVoiceAdministrator { throw 'Quick/Verify must not invoke an elevation action.' }
function Get-Acl([string]$LiteralPath, $ErrorAction) { Assert-Fixture $LiteralPath; $script:cacheAclChecks++; [pscustomobject]@{FixturePath=$LiteralPath} }
function Test-DotVoiceAcl($Acl, [switch]$Ancestor) {
    Assert-Fixture $Acl.FixturePath
    if ($script:unsafeCache -and $Acl.FixturePath -eq (Join-Path $script:paths.Protected 'Temp\verified.json')) { return $false }
    return !($script:unsafeTemp -and $Acl.FixturePath.StartsWith((Join-Path $script:paths.Protected 'Temp'), [StringComparison]::OrdinalIgnoreCase))
}
function Assert-DotVoiceProtectedAcl([string]$Root, [switch]$Copy) {
    Assert-Fixture $Root
    Assert-DotVoiceNoReparse $Root
    if ($Copy) {
        $script:copyAclChecks++
        # Simulate a successful copy ACL check; exercise the real no-link walk, keeping Temp opaque.
        [void]@(Get-DotVoiceTree $Root @((Join-Path $Root 'Temp')))
    } else {
        $script:cacheAclChecks++
        if ($script:unsafeTemp -and $Root.StartsWith((Join-Path $script:paths.Protected 'Temp'), [StringComparison]::OrdinalIgnoreCase)) { throw 'Synthetic unsafe Temp ACL.' }
        [void]@(Get-DotVoiceTree $Root)
    }
}
function Test-DotVoiceIsAdministrator { return $script:simulateAdministrator }
function Open-DotVoiceProtectedFile([string]$Path) {
    Assert-Fixture $Path
    Assert-DotVoiceNoReparse ([IO.Path]::GetDirectoryName($Path))
    $script:cacheWrites++
    return [IO.FileStream]::new($Path, [IO.FileMode]::CreateNew, [IO.FileAccess]::Write, [IO.FileShare]::None)
}
function Write-FixtureText([string]$Path, [string]$Text) { Assert-Fixture $Path; [IO.File]::WriteAllText($Path, $Text, [Text.UTF8Encoding]::new($false)) }
function Update-FixturePin {
    $root = $script:paths.Protected
    $entries = foreach ($name in $script:payloadNames) {
        $file = Join-Path $root $name
        [pscustomobject]@{path=$name;sha256=(Get-FileHash -LiteralPath $file -Algorithm SHA256).Hash}
    }
    $manifest = Join-Path $root 'installed-files.json'
    Write-FixtureText $manifest (ConvertTo-Json @($entries) -Compress)
    $pin = [pscustomobject]@{version='0.14.5';manifest_sha256=(Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash;files=@($entries)}
    Write-FixtureText (Join-Path $root 'pinned.json') ($pin | ConvertTo-Json -Depth 5 -Compress)
}
function Invoke-Observed([string]$Action, [string]$Name) {
    Reset-Observation
    $clock = [Diagnostics.Stopwatch]::StartNew()
    $result = Invoke-DotVoiceProtectedCopy -Action $Action | ConvertFrom-Json
    $clock.Stop()
    $script:proof.Add([pscustomobject]@{name=$Name;action=$Action;elapsed_ms=[math]::Round($clock.Elapsed.TotalMilliseconds,2);bulk_checks=$script:bulkChecks;file_hashes=$script:hashes.Count;copy_acl_checks=$script:copyAclChecks;cache_acl_checks=$script:cacheAclChecks;cache_writes=$script:cacheWrites;pin_ok=$result.pin_ok;agent_capable=$result.agent_capable;cache_hit=$result.cache_hit})
    return $result
}
function Assert-Cold($Status, [string]$Reason) {
    Assert-True ($Status.pin_ok -and $Status.agent_capable -and !$Status.cache_hit -and $script:bulkChecks -eq 1 -and $script:copyAclChecks -eq 1) $Reason
}
function Assert-Hot($Status, [string]$Reason) {
    Assert-True ($Status.pin_ok -and $Status.agent_capable -and $Status.cache_hit -and $script:bulkChecks -eq 0 -and $script:copyAclChecks -eq 1) $Reason
    $payloadHash = @($script:hashes | Where-Object { [IO.Path]::GetFileName($_) -notin @('pinned.json','installed-files.json','agent.json') })
    Assert-True ($payloadHash.Count -eq 0) 'A cache hit still hashed payload contents.'
}
function Remove-FixtureCache {
    $cache = Join-Path $script:paths.Protected 'Temp\verified.json'
    Assert-Fixture $cache
    if ([IO.File]::Exists($cache)) { Assert-DotVoiceNoReparse $cache; [IO.File]::Delete($cache) }
}
$junction = $null
try {
    [void][IO.Directory]::CreateDirectory((Join-Path $script:paths.Protected 'core'))
    [void][IO.Directory]::CreateDirectory((Join-Path $script:paths.Protected 'payload'))
    [void][IO.Directory]::CreateDirectory((Join-Path $script:paths.Protected 'Temp'))
    $script:payloadNames = @('DotVoice.exe','core\dotvoice-core.exe','agent.json') + @(0..124 | ForEach-Object { 'payload\file-{0:D3}.bin' -f $_ })
    foreach ($name in $script:payloadNames) {
        Write-FixtureText (Join-Path $script:paths.Protected $name) $(if ($name -eq 'agent.json') { '{"agent_protocol":1}' } else { 'Non-executable test fixture. ' + ('x' * 16384) })
    }
    Write-FixtureText (Join-Path $script:paths.Protected 'installed.json') '{"scope":"protected","version":"0.14.5"}'
    Update-FixturePin
    $marker = Join-Path $script:paths.Protected 'agent.json'
    $cache = Join-Path $script:paths.Protected 'Temp\verified.json'
    $savedRoot = $script:paths.Protected
    $script:paths.Protected=Join-Path $fixture 'absent-copy'
    $status = Invoke-Observed Quick 'quick_missing_root'
    Assert-True (!$status.agent_capable -and $script:hashes.Count -eq 0 -and $script:bulkChecks -eq 0) 'An absent copy triggered hashes or gained capability.'
    $script:paths.Protected=$savedRoot
    $status = Invoke-Observed Quick 'quick_valid'
    Assert-True ($status.quick -eq $true -and $status.pin_ok -and $status.agent_protocol -eq 1 -and $status.agent_capable) 'Quick rejected a valid pinned agent.'
    Assert-True ($script:bulkChecks -eq 0 -and $script:copyAclChecks -eq 0 -and $script:hashes.Count -eq 1 -and $script:hashes[0] -eq $marker) ("Quick performed bulk hashing/ACL traversal instead of only hashing its marker: bulk=$script:bulkChecks ACL=$script:copyAclChecks hashes=$($script:hashes -join ',') marker=$marker")
    Write-FixtureText $marker '{"agent_protocol":2}'
    $status = Invoke-Observed Quick 'quick_tampered_marker'
    Assert-True (!$status.agent_capable) 'Quick trusted a changed marker.'
    Write-FixtureText $marker '{"agent_protocol":1}'
    $script:taskOurs=$false
    Assert-True (!(Invoke-Observed Quick 'quick_foreign_task').task_ours) 'Quick hid an invalid task identity.'
    $script:taskOurs=$true; $script:taskEnabled=$false
    Assert-True (!(Invoke-Observed Quick 'quick_disabled_task').task_enabled) 'Quick enabled a disabled task.'
    $script:taskEnabled=$true; $script:taskSecure=$false
    Assert-True (!(Invoke-Observed Quick 'quick_insecure_task').agent_capable) 'Quick trusted an unsafe protected task.'
    $script:taskSecure=$true
    [IO.File]::Delete($marker)
    $script:payloadNames = @($script:payloadNames | Where-Object { $_ -ne 'agent.json' })
    Update-FixturePin
    $status = Invoke-Observed Quick 'quick_legacy_no_marker'
    Assert-True (!$status.agent_capable -and $script:bulkChecks -eq 0 -and $script:hashes.Count -eq 0) 'Quick gave an old copy capability or hashed its payload.'
    Write-FixtureText $marker '{"agent_protocol":1}'
    $status = Invoke-Observed Quick 'quick_unpinned_marker'
    Assert-True (!$status.agent_capable) 'An unpinned agent marker gained capability.'
    $script:payloadNames += 'agent.json'
    Update-FixturePin
    $pinPath = Join-Path $script:paths.Protected 'pinned.json'
    $pinText = [IO.File]::ReadAllText($pinPath)
    Write-FixtureText $pinPath '{bad-json'
    Assert-True (!(Invoke-Observed Quick 'quick_malformed_pin').agent_capable) 'Quick trusted malformed pinned metadata.'
    Write-FixtureText $pinPath $pinText
    foreach ($invalidHash in @($true, 'malformed-hash')) {
        $invalidPin = $pinText | ConvertFrom-Json
        @($invalidPin.files | Where-Object { $_.path -eq 'agent.json' })[0].sha256=$invalidHash
        Write-FixtureText $pinPath ($invalidPin | ConvertTo-Json -Depth 5 -Compress)
        Assert-True (!(Invoke-Observed Quick 'quick_malformed_marker_hash').agent_capable) 'Quick trusted an invalid agent pin hash.'
    }
    $invalidPin = $pinText | ConvertFrom-Json
    $invalidPin.files += @($invalidPin.files | Where-Object { $_.path -eq 'agent.json' })[0]
    Write-FixtureText $pinPath ($invalidPin | ConvertTo-Json -Depth 5 -Compress)
    Assert-True (!(Invoke-Observed Quick 'quick_duplicate_marker_entry').agent_capable) 'Quick trusted ambiguous agent pin entries.'
    Write-FixtureText $pinPath $pinText
    # Current-user cache-write simulation applies only inside this test process.
    $script:simulateAdministrator=$true
    $status = Invoke-Observed Verify 'verify_cold'
    Assert-Cold $status 'Cold Verify skipped full pin/ACL checks.'
    Assert-True ([IO.File]::Exists($cache) -and $script:cacheWrites -eq 1) 'Cold Verify did not atomically publish its cache.'
    $status = Invoke-Observed Verify 'verify_hot'
    Assert-Hot $status 'Hot Verify did not skip the full hash hook.'
    Assert-True ($script:cacheWrites -eq 0) 'Hot Verify rewrote its cache.'
    $state = Get-DotVoiceVerificationState $script:paths.Protected
    foreach ($key in @('pinned_sha256','manifest_sha256','files_sha256')) {
        $differentState = $state | Select-Object *
        $differentState.$key='0' * 64
        Assert-True (!(Test-DotVoiceVerificationCache $script:paths.Protected $differentState)) ('Cache failed to compare ' + $key)
    }
    $runtime = Join-Path $script:paths.Protected 'Temp\runtime-test.json'
    Write-FixtureText $runtime '{"runtime":"mutable"}'
    Assert-Hot (Invoke-Observed Verify 'verify_runtime_temp_excluded') 'Runtime-only Temp changes invalidated the payload fingerprint.'
    [IO.File]::Delete($runtime)
    # A last-write change alone must invalidate the cache, even when contents are unchanged.
    $payload = Join-Path $script:paths.Protected 'payload\file-000.bin'
    $item = Get-Item -LiteralPath $payload
    $item.LastWriteTimeUtc=$item.LastWriteTimeUtc.AddSeconds(5)
    Assert-Cold (Invoke-Observed Verify 'verify_changed_write_time') 'LastWriteTime-only change did not invalidate the cache.'
    $item = Get-Item -LiteralPath $payload
    $item.CreationTimeUtc=$item.CreationTimeUtc.AddSeconds(-5)
    Assert-Cold (Invoke-Observed Verify 'verify_changed_creation_time') 'CreationTime-only change did not invalidate the cache.'
    # Changed length invalidates fingerprint and real pin checking rejects modified content.
    [IO.File]::AppendAllText($payload, 'changed length')
    $status = Invoke-Observed Verify 'verify_changed_length_rejected'
    Assert-True (!$status.pin_ok -and !$status.cache_hit -and $script:bulkChecks -eq 1) 'A changed payload length retained cache trust.'
    Write-FixtureText $payload ('Non-executable test fixture. ' + ('x' * 16384))
    Assert-Cold (Invoke-Observed Verify 'verify_restored_payload') 'Restored payload was not revalidated.'
    $validCache = [IO.File]::ReadAllText($cache)
    $cacheObject = $validCache | ConvertFrom-Json
    $cacheObject.files_sha256 = '0' * 64
    Write-FixtureText $cache ($cacheObject | ConvertTo-Json -Compress)
    Assert-Cold (Invoke-Observed Verify 'verify_tampered_cache') 'Tampered cache bypassed full hashing.'
    foreach ($badCache in @('{bad-json','[]','{}','{"schema":"1"}','{"schema":1,"pinned_sha256":true,"manifest_sha256":[],"files_sha256":"oops"}')) {
        Write-FixtureText $cache $badCache
        Assert-Cold (Invoke-Observed Verify 'verify_malformed_cache') 'Malformed cache bypassed full hashing.'
    }
    $script:unsafeTemp=$true
    $status = Invoke-Observed Verify 'verify_unsafe_temp'
    Assert-Cold $status 'An unsafe Temp cache bypassed full hashing.'
    Assert-True ($script:cacheWrites -eq 0) 'An unsafe Temp accepted a cache write.'
    $script:unsafeTemp=$false
    $script:unsafeCache=$true
    Assert-Cold (Invoke-Observed Verify 'verify_unsafe_cache_acl') 'An unsafe verified.json cache bypassed full hashing.'
    Assert-True ($script:cacheWrites -eq 0) 'An unsafe existing cache accepted a replacement write.'
    $script:unsafeCache=$false
    # A pinned file under excluded Temp can never reuse a metadata cache.
    $tempPayload = Join-Path $script:paths.Protected 'Temp\pinned-extra.bin'
    Write-FixtureText $tempPayload 'pinned mutable test payload'
    $script:payloadNames += 'Temp\pinned-extra.bin'
    Update-FixturePin
    Assert-Cold (Invoke-Observed Verify 'verify_pinned_temp_first') 'A pin containing Temp content skipped full hashes.'
    Assert-True ($script:cacheWrites -eq 0) 'A pin containing excluded Temp content wrote a cache.'
    Assert-Cold (Invoke-Observed Verify 'verify_pinned_temp_second') 'A second verification reused a Temp-containing pin cache.'
    Assert-True ($script:cacheWrites -eq 0) 'A repeated Temp-containing pin verification wrote a cache.'
    Write-FixtureText $tempPayload 'changed mutable test payload'
    $status=Invoke-Observed Verify 'verify_pinned_temp_tampered'
    Assert-True (!$status.pin_ok -and !$status.cache_hit -and $script:bulkChecks -eq 1) 'Changed pinned Temp content bypassed full hash validation.'
    [IO.File]::Delete($tempPayload)
    $script:payloadNames=@($script:payloadNames | Where-Object { $_ -ne 'Temp\pinned-extra.bin' })
    Update-FixturePin
    Remove-FixtureCache
    $script:simulateAdministrator=$false
    $status = Invoke-Observed Verify 'verify_nonadmin_no_cache_write'
    Assert-Cold $status 'Ordinary-user verification skipped full pin validation.'
    Assert-True (![IO.File]::Exists($cache) -and $script:cacheWrites -eq 0) 'A non-administrator wrote a production verification cache.'
    # Real Windows NTFS junction: both cache and Quick must reject link paths before trust.
    $target = Join-Path $fixture 'junction-target'
    [void][IO.Directory]::CreateDirectory($target)
    $junction = Join-Path $script:paths.Protected 'Temp\linked'
    Assert-Fixture $junction; Assert-Fixture $target
    [void](New-Item -ItemType Junction -Path $junction -Target $target)
    $rejected=$false
    try { Assert-DotVoiceNoReparse (Join-Path $junction '.') } catch { $rejected=$true }
    Assert-True $rejected 'The real no-reparse helper trusted a Windows junction.'
    $script:simulateAdministrator=$true
    $state = Get-DotVoiceVerificationState $script:paths.Protected
    [IO.Directory]::Delete($junction)
    $junction=$null
    $temp = Join-Path $script:paths.Protected 'Temp'
    [IO.Directory]::Delete($temp)
    [void](New-Item -ItemType Junction -Path $temp -Target $target)
    $junction=$temp
    Assert-True (!(Test-DotVoiceVerificationCache $script:paths.Protected $state)) 'A junction Temp produced a cache hit.'
    Write-DotVoiceVerificationCache $script:paths.Protected $state
    Assert-True (![IO.File]::Exists((Join-Path $target 'verified.json'))) 'The cache writer followed a junction Temp.'
    [IO.Directory]::Delete($junction)
    $junction=$null
    [void][IO.Directory]::CreateDirectory($temp)
    # A directory junction containing a valid pinned marker fails Quick's real ancestor guard.
    # Junctions need no symlink/developer-mode privilege and their targets stay inside the fixture.
    $linkedRoot = Join-Path $fixture 'linked-copy'
    $realRoot = $script:paths.Protected
    [void](New-Item -ItemType Junction -Path $linkedRoot -Target $realRoot)
    $junction=$linkedRoot
    $script:paths.Protected=$linkedRoot
    Assert-True (!(Invoke-Observed Quick 'quick_linked_marker').agent_capable) 'Quick trusted an agent marker beneath a junction.'
    $script:paths.Protected=$realRoot
    [IO.Directory]::Delete($junction)
    $junction=$null
    Assert-True ($script:sourceReads -eq 0) 'Quick or Verify read the ordinary installation.'
    Assert-True ($null -ne $script:realAdministratorCheck -and $script:realAdministratorCheck.ToString().Contains('IsInRole')) 'Production administrator token check was weakened or omitted.'
    Assert-True (@(Get-ChildItem -LiteralPath $temp -Filter '*.tmp' -Force).Count -eq 0) 'The cache writer left an incomplete temporary file.'
    $summary = [ordered]@{powershell=$PSVersionTable.PSVersion.ToString();cases=$script:cases;manifest_files=$script:payloadNames.Count;fixture_payload_bytes=([int64](@(Get-ChildItem -LiteralPath (Join-Path $script:paths.Protected 'payload') -File | Measure-Object -Property Length -Sum).Sum));source_reads=$script:sourceReads;administrator_write_check='TEST ONLY current-user simulation; production IsInRole retained';acl_and_task_checks='mocked; file hashes, times, pin/cache JSON and NTFS reparse checks are real';measurements=@($script:proof)}
    $proofPath = Join-Path $fixtureParent 'speed-test-results.json'
    [IO.File]::WriteAllText($proofPath, ($summary | ConvertTo-Json -Depth 6), [Text.UTF8Encoding]::new($false))
} finally {
    if ($junction -and (Test-Path -LiteralPath $junction)) {
        Assert-Fixture $junction
        $link = Get-Item -LiteralPath $junction -Force
        if ($link.Attributes -band [IO.FileAttributes]::ReparsePoint) { if ($link.PSIsContainer) { [IO.Directory]::Delete($junction) } else { [IO.File]::Delete($junction) } }
    }
    Assert-Fixture $fixture
    if (Test-Path -LiteralPath $fixture) { Assert-DotVoiceNoReparse $fixture; [void]@(Get-DotVoiceTree $fixture); [IO.Directory]::Delete($fixture, $true) }
}
Write-Output "$script:cases speed cases passed under Windows PowerShell $($PSVersionTable.PSVersion). Real fixture hashes/metadata/cache/reparse checks; task/ACL and administrator-write identity simulated."
Write-Output ($summary | ConvertTo-Json -Depth 6 -Compress)
