# Windows PowerShell 5.1 hands a JSON array from ConvertFrom-Json over as ONE object: the real,
# unmocked helper must still see every manifest entry. Only a temp fixture is read and removed.
$ErrorActionPreference = 'Stop'
. (Join-Path (Split-Path -Parent $PSScriptRoot) 'installer\protected-copy.ps1')
$root = Join-Path ([IO.Path]::GetTempPath()) ('dotvoice-manifest-' + [guid]::NewGuid().ToString('N'))
try {
    New-Item -ItemType Directory -Path (Join-Path $root 'core') -Force | Out-Null
    $entries = foreach ($name in @('DotVoice.exe', 'core\dotvoice-core.exe', 'README.md', 'agent.json')) {
        $path = Join-Path $root $name
        [IO.File]::WriteAllText($path, $(if ($name -eq 'agent.json') { '{"agent_protocol":1}' } else { "fixture $name" }))
        [pscustomobject]@{ path = $name; sha256 = (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLower() }
    }
    [IO.File]::WriteAllText((Join-Path $root 'installed-files.json'), (ConvertTo-Json @($entries) -Compress))
    [IO.File]::WriteAllText((Join-Path $root 'installed.json'), '{"scope":"current-user","version":"0.13.1"}')
    $source = Get-DotVoiceSource $root
    if (@($source.files).Count -ne 4) { throw ('expected 4 manifest entries, got ' + @($source.files).Count) }
    if ($source.version -ne '0.13.1') { throw 'the installed version was not read' }
    'the real helper read all 4 manifest entries'
} finally {
    Remove-Item -LiteralPath $root -Recurse -Force -ErrorAction SilentlyContinue
}
