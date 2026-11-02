# Run the real helper functions under Windows PowerShell 5.1, on a temporary fixture.
# Process enumeration is synthetic; no process, task, installer, or ACL is changed.
$ErrorActionPreference = 'Stop'
if ($PSVersionTable.PSEdition -ne 'Desktop' -or $PSVersionTable.PSVersion.Major -ne 5) {
    throw 'This boundary test requires Windows PowerShell 5.1.'
}
$helper = Join-Path (Split-Path -Parent $PSScriptRoot) 'installer\protected-copy.ps1'
$tokens = $null; $errors = $null
$ast = [Management.Automation.Language.Parser]::ParseFile($helper, [ref]$tokens, [ref]$errors)
if ($errors.Count) { throw ($errors | Out-String) }
foreach ($name in @('Get-DotVoiceSessionId', 'Get-DotVoiceProtectedProcesses', 'Get-DotVoiceWaitMilliseconds', 'Get-DotVoiceSessionState', 'Wait-DotVoiceProtectedIdle')) {
    $function = $ast.Find({ param($node) $node -is [Management.Automation.Language.FunctionDefinitionAst] -and $node.Name -eq $name }, $true)
    if (!$function) { throw ('Missing helper function: ' + $name) }
    . ([scriptblock]::Create($function.Extent.Text))
}
$script:cases = 0
function Assert-True($Value, $Message) {
    if (!$Value) { throw $Message }
    $script:cases++
}
function Get-Process($Name, $ErrorAction) { return $script:processes }
function Start-Sleep($Milliseconds) { throw 'An idle fixture unexpectedly waited.' }
function Assert-DotVoiceProtectedAcl($Root) {
    # ACL behavior has separate tests. This test only reads its own real marker file.
    Assert-True ($Root -eq (Join-Path $script:paths.Protected 'Temp\session-state.json')) 'Marker escaped the fixture.'
}
$temporaryParent = [IO.Path]::GetFullPath([IO.Path]::GetTempPath())
$fixture = Join-Path $temporaryParent ('dotvoice-0143-recovery-' + [Guid]::NewGuid().ToString('N'))
try {
    $script:paths = [pscustomobject]@{ Protected=(Join-Path $fixture 'Program Files\DotVoice') }
    [void][IO.Directory]::CreateDirectory((Join-Path $script:paths.Protected 'Temp'))
    $session = Get-DotVoiceSessionId
    $main = [pscustomobject]@{ Id=101; SessionId=$session; Path=(Join-Path $script:paths.Protected 'DotVoice.exe') }
    $ordinaryHelper = [pscustomobject]@{ Id=102; SessionId=$session; Path=(Join-Path $fixture 'LocalAppData\Programs\DotVoice\DotVoice.exe') }
    $script:processes = @($ordinaryHelper)
    Assert-True (@(Get-DotVoiceProtectedProcesses $script:paths).Count -eq 0) 'Ordinary consent helper was counted as protected.'
    # No marker exists: successful return proves it was not needed without a protected main.
    Wait-DotVoiceProtectedIdle $script:paths
    $script:cases++

    $markerPath = Join-Path $script:paths.Protected 'Temp\session-state.json'
    [IO.File]::WriteAllText($markerPath, '{"pid":101,"phase":"idle","maintenance":true}', [Text.UTF8Encoding]::new($false))
    $script:processes = @($main, $ordinaryHelper)
    $protectedProcesses = @(Get-DotVoiceProtectedProcesses $script:paths)
    Assert-True ($protectedProcesses.Count -eq 1 -and $protectedProcesses[0].Id -eq 101) 'Ordinary helper contaminated the protected main set.'
    Wait-DotVoiceProtectedIdle $script:paths
    $script:cases++

    # Reproduce the old helper placement without starting a process or waiting 120 seconds.
    $script:processes = @($main, [pscustomobject]@{ Id=103; SessionId=$session; Path=$main.Path })
    $script:clock = 0
    function Get-DotVoiceWaitMilliseconds { $script:clock += 120001; return $script:clock }
    $rejected = $false
    try { Wait-DotVoiceProtectedIdle $script:paths } catch { $rejected = $true }
    Assert-True $rejected 'A helper at the protected exe path must still block maintenance.'
} finally {
    $resolved = [IO.Path]::GetFullPath($fixture)
    if ([IO.Path]::GetDirectoryName($resolved).TrimEnd('\') -ne $temporaryParent.TrimEnd('\') -or [IO.Path]::GetFileName($resolved) -notmatch '^dotvoice-0143-recovery-[a-f0-9]{32}$') {
        throw 'Refusing to remove an unexpected fixture path.'
    }
    if ([IO.Directory]::Exists($resolved)) { [IO.Directory]::Delete($resolved, $true) }
}
Write-Output "$script:cases Windows PowerShell 5.1 recovery cases passed. Process enumeration, ACL assertion, and timeout clock were mocked."
