function Get-DotVoicePaths {
    param([string]$SourceRoot)
    $source = [IO.Path]::GetFullPath((Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs\DotVoice'))
    if ($SourceRoot -and ![IO.Path]::GetFullPath($SourceRoot).Equals($source, [StringComparison]::OrdinalIgnoreCase)) { throw '管理员副本只能来自当前账户的点声安装目录。' }
    $parent = [Environment]::GetFolderPath('ProgramFiles')
    if (!$parent) { throw '找不到 Windows 程序文件目录。' }
    return [pscustomobject]@{ Source=$source; Parent=$parent; Protected=(Join-Path $parent 'DotVoice') }
}

function Resolve-DotVoiceManifestPath {
    param([string]$Root, [string]$Name)
    if (!$Name -or $Name -match '^[\\/]' -or $Name -match '[<>:"|?*\x00-\x1f]' -or $Name -match '(^|[\\/])($|\.{1,2}([\\/]|$))') { throw '安装文件清单包含不安全的路径。' }
    foreach ($part in ($Name -split '[\\/]')) {
        if (!$part -or $part -match '[. ]$' -or $part -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)') { throw '安装文件清单包含不安全的文件名。' }
    }
    if ($Name -in @('installed.json', 'installed-files.json', 'pinned.json')) { throw '安装文件清单不能覆盖管理员元数据。' }
    $prefix = [IO.Path]::GetFullPath($Root).TrimEnd('\') + '\'
    $path = [IO.Path]::GetFullPath((Join-Path $Root $Name))
    if (!$path.StartsWith($prefix, [StringComparison]::OrdinalIgnoreCase)) { throw '安装文件路径超出了安装目录。' }
    return $path
}

function Assert-DotVoiceNoReparse {
    param([string]$Path)
    $pathToCheck = [IO.Path]::GetFullPath($Path)
    while ($pathToCheck) {
        $item = Get-Item -LiteralPath $pathToCheck -Force -ErrorAction Stop
        if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw '管理员副本不能使用符号链接或目录联接。' }
        $pathToCheck = [IO.Path]::GetDirectoryName($pathToCheck)
    }
}

function Compare-DotVoiceVersion {
    param([string]$Left, [string]$Right)
    $versions = foreach ($value in @($Left, $Right)) {
        if ($value -notmatch '^\d+\.\d+\.\d+(\.\d+)?$') { throw '点声版本号无效。' }
        $parts = @($value.Split('.'))
        if ($parts.Count -eq 3) { $parts += '0' }
        [version]($parts -join '.')
    }
    return $versions[0].CompareTo($versions[1])
}

function Test-DotVoiceManifestFiles {
    param([string]$Root, [object[]]$Entries)
    if (!$Entries.Count) { throw '安装文件清单为空。' }
    $seen = @{}
    foreach ($entry in $Entries) {
        $path = Resolve-DotVoiceManifestPath $Root ([string]$entry.path)
        if ($seen.ContainsKey($path) -or [string]$entry.sha256 -notmatch '^[0-9a-fA-F]{64}$') { throw '安装文件清单包含重复路径或无效校验值。' }
        $seen[$path] = $true
        Assert-DotVoiceNoReparse $path
        if ((Get-Item -LiteralPath $path -Force).PSIsContainer -or (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash -ne $entry.sha256) { throw ('安装文件校验失败：' + $entry.path) }
    }
    foreach ($required in @('DotVoice.exe', 'core\dotvoice-core.exe')) {
        if (!$seen.ContainsKey((Join-Path $Root $required))) { throw ('安装文件清单缺少：' + $required) }
    }
}

function Get-DotVoiceSource {
    param([string]$Root)
    Assert-DotVoiceNoReparse $Root
    $metadataPath = Join-Path $Root 'installed.json'
    $manifestPath = Join-Path $Root 'installed-files.json'
    Assert-DotVoiceNoReparse $metadataPath
    Assert-DotVoiceNoReparse $manifestPath
    $metadata = Get-Content -LiteralPath $metadataPath -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($metadata.scope -ne 'current-user') { throw '管理员副本需要完整的当前用户安装。' }
    [void](Compare-DotVoiceVersion $metadata.version $metadata.version)
    $hash = (Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash
    # Windows PowerShell 5.1 hands a JSON array over as one object: @() around the pipeline
    # wrapped every entry into one. Through a variable each entry is its own element.
    $parsed = Get-Content -LiteralPath $manifestPath -Raw -Encoding UTF8 | ConvertFrom-Json
    $entries = @($parsed)
    Test-DotVoiceManifestFiles $Root $entries
    if ((Get-DotVoiceAgentProtocol $Root $entries) -ne 1) { throw '安装文件缺少管理员代理能力标识，请重新安装点声。' }
    if ((Get-FileHash -LiteralPath $manifestPath -Algorithm SHA256).Hash -ne $hash) { throw '安装清单在校验期间发生了变化，请重试。' }
    return [pscustomobject]@{ version=[string]$metadata.version; manifest_sha256=$hash; files=$entries; agent_protocol=1 }
}

function Test-DotVoiceAcl {
    param($Acl, [switch]$Ancestor)
    $trusted = @('S-1-5-32-544', 'S-1-5-18', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
    try {
        if ($Acl.GetOwner([Security.Principal.SecurityIdentifier]).Value -notin $trusted) { return $false }
        # The rules as SIDs, never through account names: Windows cannot look its own
        # "APPLICATION PACKAGE AUTHORITY\ALL APPLICATION PACKAGES" back up, and that rule is on
        # every Program Files folder, so 0.13.1 - 0.14.0 refused every PC.
        $rules = @($Acl.GetAccessRules($true, $true, [Security.Principal.SecurityIdentifier]))
        if (!$rules.Count) { return $false }
        $write = [int64]([Security.AccessControl.FileSystemRights]::Delete -bor [Security.AccessControl.FileSystemRights]::DeleteSubdirectoriesAndFiles -bor [Security.AccessControl.FileSystemRights]::ChangePermissions -bor [Security.AccessControl.FileSystemRights]::TakeOwnership) -bor 0x50000000
        if (!$Ancestor) { $write = $write -bor [int64][Security.AccessControl.FileSystemRights]::Write }
        foreach ($rule in $rules) {
            if ($rule.AccessControlType -ne 'Allow' -or ($rule.PropagationFlags -band [Security.AccessControl.PropagationFlags]::InheritOnly)) { continue }
            if (($write -band [int64]$rule.FileSystemRights) -and $rule.IdentityReference.Value -notin $trusted) { return $false }
        }
        return $true
    } catch { return $false }
}

function Get-DotVoiceTree {
    param([string]$Root, [string[]]$Opaque = @())
    $item = Get-Item -LiteralPath $Root -Force -ErrorAction Stop
    if ($item.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw '管理员副本中存在不安全的链接。' }
    $item
    if ($item.PSIsContainer -and !@($Opaque | Where-Object { $item.FullName.Equals($_, [StringComparison]::OrdinalIgnoreCase) }).Count) {
        foreach ($child in @(Get-ChildItem -LiteralPath $Root -Force -ErrorAction Stop)) { Get-DotVoiceTree $child.FullName $Opaque }
    }
}

function Assert-DotVoiceProtectedAcl {
    param([string]$Root, [switch]$Copy)
    Assert-DotVoiceNoReparse $Root
    $ancestor = [IO.Path]::GetDirectoryName([IO.Path]::GetFullPath($Root))
    while ($ancestor) {
        # A writable parent can replace a safe child. Creating an unrelated sibling is harmless.
        if (!(Test-DotVoiceAcl (Get-Acl -LiteralPath $ancestor -ErrorAction Stop) -Ancestor)) { throw '管理员副本的上级目录权限不安全，文件可能被替换。' }
        $ancestor = [IO.Path]::GetDirectoryName($ancestor)
    }
    # Only protected agent state and temporary files change while it runs.
    $runtime = if ($Copy) { @('Temp') | ForEach-Object { [IO.Path]::GetFullPath((Join-Path $Root $_)) } } else { @() }
    # Only old, pre-agent copies can contain an owner-restricted WebView profile to migrate.
    if ($Copy -and !(Test-Path -LiteralPath (Join-Path $Root 'agent.json'))) { $runtime += [IO.Path]::GetFullPath((Join-Path $Root 'WebView2')) }
    foreach ($item in @(Get-DotVoiceTree $Root $runtime)) {
        if (!(Test-DotVoiceAcl (Get-Acl -LiteralPath $item.FullName -ErrorAction Stop))) { throw '管理员副本权限不安全：普通账户仍可修改文件。请检查 Windows 文件夹权限。' }
    }
}

function New-DotVoiceProtectedAcl {
    param([switch]$Directory, [switch]$Runtime)
    $admin = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-544')
    $system = [Security.Principal.SecurityIdentifier]::new('S-1-5-18')
    $users = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-545')
    $acl = if ($Directory) { [Security.AccessControl.DirectorySecurity]::new() } else { [Security.AccessControl.FileSecurity]::new() }
    $acl.SetAccessRuleProtection($true, $false)
    $acl.SetOwner($admin)
    $inherit = if ($Directory) { [Security.AccessControl.InheritanceFlags]'ContainerInherit, ObjectInherit' } else { [Security.AccessControl.InheritanceFlags]::None }
    foreach ($sid in @($admin, $system)) { $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($sid, 'FullControl', $inherit, 'None', 'Allow')) }
    $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new($users, 'ReadAndExecute', $inherit, 'None', 'Allow'))
    # Runtime files may be user-owned. OWNER RIGHTS removes the owner's implicit DACL write.
    if ($Runtime) { $acl.AddAccessRule([Security.AccessControl.FileSystemAccessRule]::new([Security.Principal.SecurityIdentifier]::new('S-1-3-4'), 'ReadAndExecute', $inherit, 'None', 'Allow')) }
    return $acl
}

function New-DotVoiceProtectedDirectory {
    param([string]$Path, [switch]$Runtime)
    if (Test-Path -LiteralPath $Path) { throw '管理员副本暂存目录已存在，请重试。' }
    [void][IO.Directory]::CreateDirectory($Path, (New-DotVoiceProtectedAcl -Directory -Runtime:$Runtime))
}

function New-DotVoiceProtectedParents {
    param([string]$Root, [string]$Destination)
    $parent = [IO.Path]::GetDirectoryName($Destination)
    $relative = $parent.Substring($Root.Length).TrimStart('\')
    $current = $Root
    foreach ($part in @($relative -split '\\' | Where-Object { $_ })) {
        $current = Join-Path $current $part
        if (!(Test-Path -LiteralPath $current)) { New-DotVoiceProtectedDirectory $current }
    }
}

function Open-DotVoiceProtectedFile {
    param([string]$Path)
    return [IO.FileStream]::new($Path, [IO.FileMode]::CreateNew, [Security.AccessControl.FileSystemRights]::Write, [IO.FileShare]::None, 81920, [IO.FileOptions]::None, (New-DotVoiceProtectedAcl))
}

function Copy-DotVoiceProtectedFile {
    param([string]$Source, [string]$Destination)
    $inputStream = [IO.File]::Open($Source, [IO.FileMode]::Open, [IO.FileAccess]::Read, [IO.FileShare]::Read)
    try {
        $outputStream = Open-DotVoiceProtectedFile $Destination
        try { $inputStream.CopyTo($outputStream) } finally { $outputStream.Dispose() }
    } finally { $inputStream.Dispose() }
}

function Write-DotVoiceProtectedText {
    param([string]$Path, [string]$Text)
    $stream = Open-DotVoiceProtectedFile $Path
    try { $bytes=[Text.Encoding]::UTF8.GetBytes($Text); $stream.Write($bytes, 0, $bytes.Length) } finally { $stream.Dispose() }
}

function Read-DotVoicePinnedList {
    param([string]$Root)
    $path = Join-Path $Root 'pinned.json'
    Assert-DotVoiceNoReparse $path
    $pin = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($pin -isnot [pscustomobject] -or $pin.version -isnot [string] -or $pin.manifest_sha256 -isnot [string] -or $pin.manifest_sha256 -notmatch '^[0-9a-fA-F]{64}$' -or $pin.files -isnot [array] -or !$pin.files.Count) { throw '管理员副本的固定清单无效。' }
    [void](Compare-DotVoiceVersion $pin.version $pin.version)
    return $pin
}

function Get-DotVoicePin {
    param([string]$Root, [switch]$AclChecked)
    if (!$AclChecked) { Assert-DotVoiceProtectedAcl $Root -Copy }
    $pin = Read-DotVoicePinnedList $Root
    if ([string]$pin.manifest_sha256 -notmatch '^[0-9a-fA-F]{64}$' -or (Get-FileHash -LiteralPath (Join-Path $Root 'installed-files.json') -Algorithm SHA256).Hash -ne $pin.manifest_sha256) { throw '管理员副本的固定清单校验失败。' }
    $parsed = Get-Content -LiteralPath (Join-Path $Root 'installed-files.json') -Raw -Encoding UTF8 | ConvertFrom-Json
    $manifest = @($parsed)
    if (($manifest | ConvertTo-Json -Depth 5 -Compress) -ne ($pin.files | ConvertTo-Json -Depth 5 -Compress)) { throw '管理员副本的固定清单不一致。' }
    Test-DotVoiceManifestFiles $Root @($pin.files)
    return $pin
}

function Get-DotVoiceVerificationState {
    param([string]$Root)
    $pin = Join-Path $Root 'pinned.json'
    $manifest = Join-Path $Root 'installed-files.json'
    Assert-DotVoiceNoReparse $pin
    Assert-DotVoiceNoReparse $manifest
    $prefix = [IO.Path]::GetFullPath($Root).TrimEnd('\') + '\'
    $files = @{}
    foreach ($item in @(Get-DotVoiceTree $Root @((Join-Path $Root 'Temp')))) {
        if (!$item.PSIsContainer) { $files[$item.FullName.Substring($prefix.Length)] = $item }
    }
    $names = [string[]]@($files.Keys)
    [Array]::Sort($names, [StringComparer]::Ordinal)
    $metadata = foreach ($name in $names) {
        $item = $files[$name]
        [pscustomobject]@{ path=$name; length=$item.Length; last_write_utc_ticks=$item.LastWriteTimeUtc.Ticks; creation_utc_ticks=$item.CreationTimeUtc.Ticks }
    }
    $sha = [Security.Cryptography.SHA256]::Create()
    try { $fingerprint = [BitConverter]::ToString($sha.ComputeHash([Text.Encoding]::UTF8.GetBytes((ConvertTo-Json @($metadata) -Compress)))).Replace('-', '') } finally { $sha.Dispose() }
    return [pscustomobject]@{ schema=1; pinned_sha256=(Get-FileHash -LiteralPath $pin -Algorithm SHA256).Hash; manifest_sha256=(Get-FileHash -LiteralPath $manifest -Algorithm SHA256).Hash; files_sha256=$fingerprint }
}

function Assert-DotVoiceVerificationCachePath {
    param([string]$Root)
    $temp = Join-Path $Root 'Temp'
    Assert-DotVoiceNoReparse $temp
    if (!(Get-Item -LiteralPath $temp -Force -ErrorAction Stop).PSIsContainer -or !(Test-DotVoiceAcl (Get-Acl -LiteralPath $temp -ErrorAction Stop))) { throw '管理员验证缓存目录权限不安全。' }
    $cache = Join-Path $temp 'verified.json'
    if (Test-Path -LiteralPath $cache -ErrorAction Stop) {
        Assert-DotVoiceNoReparse $cache
        if ((Get-Item -LiteralPath $cache -Force -ErrorAction Stop).PSIsContainer -or !(Test-DotVoiceAcl (Get-Acl -LiteralPath $cache -ErrorAction Stop))) { throw '管理员验证缓存权限不安全。' }
    }
    return $cache
}

function Test-DotVoiceVerificationCache {
    param([string]$Root, $State)
    try {
        $path = Assert-DotVoiceVerificationCachePath $Root
        if ((Get-Item -LiteralPath $path -Force -ErrorAction Stop).Length -gt 4096) { return $false }
        $cache = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($cache -isnot [pscustomobject] -or ($cache.schema -isnot [int] -and $cache.schema -isnot [long]) -or $cache.schema -ne 1 -or @($cache.PSObject.Properties).Count -ne 4) { return $false }
        foreach ($key in @('pinned_sha256', 'manifest_sha256', 'files_sha256')) {
            if ($cache.$key -isnot [string] -or $cache.$key -notmatch '^[0-9a-fA-F]{64}$' -or $cache.$key -ne $State.$key) { return $false }
        }
        return $true
    } catch { return $false }
}

function Test-DotVoiceIsAdministrator {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    return ([Security.Principal.WindowsPrincipal]::new($identity)).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
}

function Write-DotVoiceVerificationCache {
    param([string]$Root, $State)
    if (!(Test-DotVoiceIsAdministrator)) { return }
    $temporary = $null
    try {
        $cache = Assert-DotVoiceVerificationCachePath $Root
        $temporary = Join-Path ([IO.Path]::GetDirectoryName($cache)) ('verified-' + [Guid]::NewGuid().ToString('N') + '.tmp')
        Write-DotVoiceProtectedText $temporary ($State | ConvertTo-Json -Compress)
        Assert-DotVoiceNoReparse $temporary
        [void](Assert-DotVoiceVerificationCachePath $Root)
        if (Test-Path -LiteralPath $cache) { [IO.File]::Replace($temporary, $cache, $null) }
        else { [IO.File]::Move($temporary, $cache) }
    } catch {
        # Cache failure never weakens the full pin verification that already succeeded.
    } finally {
        if ($temporary -and (Test-Path -LiteralPath $temporary)) {
            Assert-DotVoiceNoReparse $temporary
            [IO.File]::Delete($temporary)
        }
    }
}

function Get-DotVoiceAgentProtocol {
    param([string]$Root, [object[]]$Entries)
    $marker = Resolve-DotVoiceManifestPath $Root 'agent.json'
    $entry = @($Entries | Where-Object { [string]$_.path -ieq 'agent.json' })
    if ($entry.Count -ne 1) { return $null }
    if ($entry[0] -isnot [pscustomobject] -or $entry[0].path -isnot [string] -or $entry[0].sha256 -isnot [string] -or $entry[0].sha256 -notmatch '^[0-9a-fA-F]{64}$') { throw '管理员代理能力标识校验值无效。' }
    Assert-DotVoiceNoReparse $marker
    if ((Get-FileHash -LiteralPath $marker -Algorithm SHA256).Hash -ne $entry[0].sha256) { throw '管理员代理能力标识校验失败。' }
    $capability = Get-Content -LiteralPath $marker -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($capability -isnot [pscustomobject] -or ($capability.agent_protocol -isnot [int] -and $capability.agent_protocol -isnot [long]) -or $capability.agent_protocol -ne 1) { throw '管理员代理协议不受支持，请重新加固。' }
    return 1
}

function Test-DotVoiceAgentCapability {
    param($Paths)
    try {
        $pin = Get-DotVoicePin $Paths.Protected
        return ((Get-DotVoiceAgentProtocol $Paths.Protected @($pin.files)) -eq 1)
    } catch { return $false }
}

function Get-DotVoiceScheduler {
    $scheduler = New-Object -ComObject 'Schedule.Service'
    $scheduler.Connect()
    return $scheduler.GetFolder('\')
}

function Get-DotVoiceTaskInfo {
    param($Paths)
    $folder = Get-DotVoiceScheduler
    $task = $null
    try { $task = $folder.GetTask('DotVoice (管理员)') } catch {
        $failure = $_.Exception
        while ($failure.InnerException) { $failure = $failure.InnerException }
        if ($failure.HResult -notin @(-2147024894, -2147024893)) { throw }
    }
    $ours = $false; $legacy = $false; $secure = $false; $definition = $false; $enabled = $false; $command = $null
    if ($task) {
        $xml = [xml]$task.Xml
        $command = [IO.Path]::GetFullPath(([string]$xml.Task.Actions.Exec.Command).Trim('"')).Replace('/', '\')
        $ours = $command.Equals((Join-Path $Paths.Protected 'DotVoice.exe'), [StringComparison]::OrdinalIgnoreCase)
        $legacy = $command.Equals((Join-Path $Paths.Source 'DotVoice.exe'), [StringComparison]::OrdinalIgnoreCase)
        try { $secure = Test-DotVoiceTaskSecurity ($task.GetSecurityDescriptor(5)) } catch { }
        $enabled = ($task.Enabled -is [bool] -and $task.Enabled)
        $principal = $xml.Task.Principals.Principal
        $exec = $xml.Task.Actions.Exec
        $sid = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
        $definition = (@($xml.Task.Actions.ChildNodes).Count -eq 1 -and @($xml.Task.Principals.ChildNodes).Count -eq 1 -and [string]$exec.Arguments -ceq '--hidden --elevated-task' -and [string]$principal.UserId -eq $sid -and [string]$principal.LogonType -eq 'InteractiveToken' -and [string]$principal.RunLevel -eq 'HighestAvailable' -and [IO.Path]::GetFullPath([string]$exec.WorkingDirectory).Equals($Paths.Protected, [StringComparison]::OrdinalIgnoreCase))
    }
    return [pscustomobject]@{ task_exists=($null -ne $task); task_ours=($ours -and $secure -and $definition); task_enabled=$enabled; protected_task=$ours; task_secure=$secure; legacy_task=$legacy; task_path=$command; task=$task }
}

function Get-DotVoiceProtectedStatus {
    param($Paths)
    $result = [ordered]@{ protected_root=$Paths.Protected; protected_version=$null; source_version=$null; pin_ok=$false; agent_protocol=$null; agent_capable=$false; source_verified=$false; refresh_available=$false; current=$false; task_exists=$false; task_ours=$false; task_enabled=$false; protected_task=$false; task_secure=$false; task_path=$null; legacy_task=$false; ui_failure=$null; ui_failure_invalid=$false; error=$null }
    try {
        $task = Get-DotVoiceTaskInfo $Paths
        foreach ($key in @('task_exists', 'task_ours', 'task_enabled', 'protected_task', 'task_secure', 'task_path', 'legacy_task')) { $result[$key] = $task.$key }
    } catch { $result.error = '无法读取管理员启动任务。' }
    # A fault of the ordinary install folder says nothing about the administrator copy: it is reported
    # (below), and nothing is offered from that folder.
    $sourceError = $null
    try { $source = Get-DotVoiceSource $Paths.Source; $result.source_version=$source.version; $result.source_verified=$true } catch { $sourceError = $_.Exception.Message }
    if (Test-Path -LiteralPath $Paths.Protected) {
        try {
            $pinPath = Join-Path $Paths.Protected 'pinned.json'
            Assert-DotVoiceNoReparse $pinPath
            $version = (Get-Content -LiteralPath $pinPath -Raw -Encoding UTF8 | ConvertFrom-Json).version
            [void](Compare-DotVoiceVersion $version $version)
            $result.protected_version = $version
            $pin = Get-DotVoicePin $Paths.Protected
            $result.protected_version=$pin.version; $result.pin_ok=$true
            $result.agent_protocol = Get-DotVoiceAgentProtocol $Paths.Protected @($pin.files)
            $result.agent_capable = ($result.agent_protocol -eq 1)
        } catch { $result.error = $_.Exception.Message }
    }
    if ($result.source_verified -and $result.pin_ok) {
        $comparison = Compare-DotVoiceVersion $result.source_version $result.protected_version
        $result.current = ($comparison -eq 0)
        $result.refresh_available = ($comparison -gt 0)
    }
    if ($result.error) { $result.agent_capable=$false }
    if ($result.protected_task -and !$result.task_secure) { $result.pin_ok=$false; $result.agent_capable=$false; $result.current=$false; $result.refresh_available=$false; $result.error='管理员启动任务权限不安全，建议重新加固。' }
    if (!$result.error) { $result.error = $sourceError }
    try {
        $failurePath = Join-Path $Paths.Protected 'Temp\ui-failure.json'
        if (Test-Path -LiteralPath $failurePath -ErrorAction Stop) {
            Assert-DotVoiceProtectedAcl $failurePath
            $failure = Get-Content -LiteralPath $failurePath -Raw -Encoding UTF8 | ConvertFrom-Json
            if ($failure -isnot [pscustomobject] -or $failure.version -isnot [string] -or $failure.runtime -isnot [string] -or !$failure.runtime -or $failure.runtime.Length -gt 128 -or $failure.runtime -match '[\\/\x00-\x1f]' -or $failure.error -isnot [string] -or $failure.at -is [string] -or [string]$failure.at -notmatch '^\d+$') { throw '管理员副本的状态文件无效。' }
            [void](Compare-DotVoiceVersion $failure.version $failure.version)
            $timestamp = [uint64]0
            if (![uint64]::TryParse([string]$failure.at, [ref]$timestamp)) { throw '管理员副本的状态文件无效。' }
            $result.ui_failure = $failure
        }
    } catch { $result.ui_failure_invalid=$true }
    return [pscustomobject]$result
}

function Get-DotVoiceAgentStatus {
    param($Paths, [switch]$Verify)
    $result = [ordered]@{ protected_root=$Paths.Protected; protected_version=$null; pin_ok=$false; agent_protocol=$null; agent_capable=$false; task_exists=$false; task_ours=$false; task_enabled=$false; protected_task=$false; task_secure=$false; task_path=$null; legacy_task=$false; error=$null }
    if ($Verify) { $result.cache_hit=$false } else { $result.quick=$true }
    try {
        $task = Get-DotVoiceTaskInfo $Paths
        foreach ($key in @('task_exists', 'task_ours', 'task_enabled', 'protected_task', 'task_secure', 'task_path', 'legacy_task')) { $result[$key] = $task.$key }
    } catch { $result.error = '无法读取管理员启动任务。' }
    try {
        if (Test-Path -LiteralPath $Paths.Protected) {
            if ($Verify) {
                Assert-DotVoiceProtectedAcl $Paths.Protected -Copy
                $state = $null
                try { $state = Get-DotVoiceVerificationState $Paths.Protected } catch { }
                $result.cache_hit = ($null -ne $state -and (Test-DotVoiceVerificationCache $Paths.Protected $state))
                if ($result.cache_hit) {
                    $pin = Read-DotVoicePinnedList $Paths.Protected
                    # Runtime files are deliberately absent from the metadata fingerprint.
                    if (@($pin.files | Where-Object { $_.path -match '^Temp[\\/]' }).Count) { $result.cache_hit=$false }
                }
                if (!$result.cache_hit) {
                    $pin = Get-DotVoicePin $Paths.Protected -AclChecked
                    if ($state -and !@($pin.files | Where-Object { $_.path -match '^Temp[\\/]' }).Count) {
                        $after = Get-DotVoiceVerificationState $Paths.Protected
                        foreach ($key in @('pinned_sha256', 'manifest_sha256', 'files_sha256')) {
                            if ($state.$key -ne $after.$key) { throw '管理员副本在校验期间发生了变化，请重试。' }
                        }
                        Write-DotVoiceVerificationCache $Paths.Protected $after
                    }
                }
            } else { $pin = Read-DotVoicePinnedList $Paths.Protected }
            $result.protected_version = $pin.version
            $result.agent_protocol = Get-DotVoiceAgentProtocol $Paths.Protected @($pin.files)
            $result.agent_capable = ($result.agent_protocol -eq 1)
            $result.pin_ok = ($Verify -or $result.agent_capable)
        }
    } catch { $result.error = $_.Exception.Message; $result.pin_ok=$false; if ($Verify) { $result.cache_hit=$false } }
    if ($result.error) { $result.agent_capable=$false }
    if ($result.protected_task -and !$result.task_secure) { $result.pin_ok=$false; $result.agent_capable=$false; $result.error='管理员启动任务权限不安全，建议重新加固。' }
    return [pscustomobject]$result
}

function Get-DotVoiceQuickStatus {
    param($Paths)
    return (Get-DotVoiceAgentStatus $Paths)
}

function Get-DotVoiceVerifyStatus {
    param($Paths)
    return (Get-DotVoiceAgentStatus $Paths -Verify)
}

function Test-DotVoiceTaskSecurity {
    param([string]$Sddl)
    try {
        $descriptor = [Security.AccessControl.RawSecurityDescriptor]::new($Sddl)
        $trusted = @('S-1-5-32-544', 'S-1-5-18', 'S-1-5-80-956008885-3418522649-1831038044-1853292631-2271478464')
        if ($descriptor.Owner.Value -notin $trusted -or !$descriptor.DiscretionaryAcl -or !$descriptor.DiscretionaryAcl.Count) { return $false }
        foreach ($ace in $descriptor.DiscretionaryAcl) {
            if ($ace.AceQualifier -eq [Security.AccessControl.AceQualifier]::AccessDenied) { continue }
            if ($ace.AceQualifier -ne [Security.AccessControl.AceQualifier]::AccessAllowed) { return $false }
            # A normal account may query and run the task, but cannot change or delete it. The
            # scheduler stores GRGX as file rights (0x1200a9) and adds FR for the task's user, so
            # reading attributes and extended attributes (0x80, 0x8) is reading too.
            if ($ace.SecurityIdentifier.Value -notin $trusted -and ([int64]$ace.AccessMask -band 0x5FEDFF56)) { return $false }
        }
        return $true
    } catch { return $false }
}

function Set-DotVoiceTask {
    param($Paths, [string]$UserSid)
    $sid = [Security.SecurityElement]::Escape($UserSid)
    $exe = [Security.SecurityElement]::Escape((Join-Path $Paths.Protected 'DotVoice.exe'))
    $working = [Security.SecurityElement]::Escape($Paths.Protected)
    # Priority 4 is a normal process, as the old task had: the scheduler's default 7 would run
    # the pen, the microphone and the core below normal.
    $xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task"><RegistrationInfo><Author>DotVoice</Author><Description>点声 DotVoice：登录 Windows 时从受保护的管理员副本在后台启动，让模拟点击和输入也能用于以管理员权限运行的窗口。在点声 设置 → 通用 → 兼容管理员权限窗口 关闭，或卸载点声，会删除此任务。</Description></RegistrationInfo><Triggers><LogonTrigger><Enabled>true</Enabled><UserId>$sid</UserId></LogonTrigger></Triggers><Principals><Principal id="Author"><UserId>$sid</UserId><LogonType>InteractiveToken</LogonType><RunLevel>HighestAvailable</RunLevel></Principal></Principals><Settings><Enabled>false</Enabled><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy><DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries><StopIfGoingOnBatteries>false</StopIfGoingOnBatteries><ExecutionTimeLimit>PT0S</ExecutionTimeLimit><StartWhenAvailable>true</StartWhenAvailable><Priority>4</Priority></Settings><Actions Context="Author"><Exec><Command>$exe</Command><Arguments>--hidden --elevated-task</Arguments><WorkingDirectory>$working</WorkingDirectory></Exec></Actions></Task>
"@
    # A restricted task DACL prevents a medium-integrity process from changing its action.
    $taskAcl = 'O:BAG:BAD:P(A;;FA;;;SY)(A;;FA;;;BA)(A;;GRGX;;;' + $UserSid + ')'
    $task = (Get-DotVoiceScheduler).RegisterTask('DotVoice (管理员)', $xml, 6, $UserSid, $null, 3, $taskAcl)
    if (!(Test-DotVoiceTaskSecurity ($task.GetSecurityDescriptor(5)))) { throw '管理员启动任务权限不安全，设置未更改。' }
}

function Get-DotVoiceSessionId {
    $process = [Diagnostics.Process]::GetCurrentProcess()
    try { return $process.SessionId } finally { $process.Dispose() }
}

function Get-DotVoiceProtectedProcesses {
    param($Paths, [switch]$AllSessions)
    $session = Get-DotVoiceSessionId
    $allowed = @((Join-Path $Paths.Protected 'DotVoice.exe'), (Join-Path $Paths.Protected 'core\dotvoice-core.exe'))
    return @(Get-Process -Name DotVoice, dotvoice-core -ErrorAction SilentlyContinue | ForEach-Object {
        $image = $_.Path
        if (!$image) { throw '无法确认点声进程位置，管理员副本未更改。' }
        if (($AllSessions -or $_.SessionId -eq $session) -and $image -in $allowed) { $_ }
    })
}

function Get-DotVoiceLegacyWebViewProcesses {
    param($Paths)
    # Migration only: older administrator copies may leave their WebView profile open.
    $session = Get-DotVoiceSessionId
    $data = (Join-Path $Paths.Protected 'WebView2') + '\'
    return @(Get-CimInstance -ClassName Win32_Process -Filter "Name = 'msedgewebview2.exe'" -ErrorAction SilentlyContinue | Where-Object { $_.SessionId -eq $session -and $_.CommandLine -and $_.CommandLine.IndexOf($data, [StringComparison]::OrdinalIgnoreCase) -ge 0 })
}

function Get-DotVoiceWaitMilliseconds {
    return [int64]([Diagnostics.Stopwatch]::GetTimestamp() * 1000.0 / [Diagnostics.Stopwatch]::Frequency)
}

function Get-DotVoiceSessionState {
    param($Paths)
    $path = Join-Path $Paths.Protected 'Temp\session-state.json'
    Assert-DotVoiceProtectedAcl $path
    $state = Get-Content -LiteralPath $path -Raw -Encoding UTF8 | ConvertFrom-Json
    if ([string]$state.pid -notmatch '^[1-9]\d*$' -or [string]$state.phase -notin @('starting', 'recording', 'processing', 'idle', 'disconnected', 'error', 'stopped') -or $state.maintenance -isnot [bool]) { throw '管理员副本的会话状态无效。' }
    if (($state.PSObject.Properties.Name -contains 'started') -and ($state.started -is [string] -or [string]$state.started -notmatch '^[1-9]\d*$')) { throw '管理员副本的会话状态无效。' }
    foreach ($flag in @('ui_ready', 'recovery')) {
        if (($state.PSObject.Properties.Name -contains $flag) -and $state.$flag -isnot [bool]) { throw '管理员副本的会话状态无效。' }
    }
    return $state
}

function Wait-DotVoiceProtectedIdle {
    param($Paths)
    $started = Get-DotVoiceWaitMilliseconds
    while ($true) {
        $shell = Join-Path $Paths.Protected 'DotVoice.exe'
        $shells = @(Get-DotVoiceProtectedProcesses $Paths | Where-Object { $_.Path -eq $shell })
        if (!$shells.Count) { return }
        try {
            $state = Get-DotVoiceSessionState $Paths
            if ($state.maintenance -is [bool] -and $state.maintenance -and $state.phase -in @('idle', 'disconnected', 'error') -and !@($shells | Where-Object { $_.Id -ne $state.pid }).Count) { return }
        } catch { }
        if (((Get-DotVoiceWaitMilliseconds) - $started) -ge 120000) { throw '点声仍在录音或识别，请结束后重试。管理员副本未更改。' }
        Start-Sleep -Milliseconds 250
    }
}

function Stop-DotVoiceProtectedCopy {
    param($Paths)
    $info = Get-DotVoiceTaskInfo $Paths
    $state = [pscustomobject]@{ WasRunning=$false; TaskXml=$null; TaskSddl=$null; WasEnabled=$true; Paths=$Paths }
    if ($info.task_exists) {
        $state.TaskXml = $info.task.Xml
        $state.TaskSddl = $info.task.GetSecurityDescriptor(5)
        $state.WasEnabled = $info.task.Enabled
    }
    # Stop the logon trigger before any replacement or waiting; restored old copies stay disabled.
    if ($info.protected_task -or $info.legacy_task) { $info.task.Enabled = $false }
    try {
        $running = @(Get-DotVoiceProtectedProcesses $Paths -AllSessions)
        $foreign = @($running | Where-Object { $_.SessionId -ne (Get-DotVoiceSessionId) })
        if ($foreign.Count) { throw '其他 Windows 会话仍在使用管理员组件，请退出后重试。' }
        # A damaged running payload cannot reach legacy force-stop. An already stopped tree may
        # still be removed after the independent no-process proof, so damage never traps uninstall.
        if ($running.Count -and (Test-Path -LiteralPath $Paths.Protected)) { $previousPin=Get-DotVoicePin $Paths.Protected; [void](Get-DotVoiceAgentProtocol $Paths.Protected @($previousPin.files)) }
        if (Test-DotVoiceAgentCapability $Paths) {
            # The ordinary client has already requested ordered maintenance shutdown. Never force
            # an agent/core off: that would bypass its input/device cleanup and job ownership.
            $started = Get-DotVoiceWaitMilliseconds
            while (@(Get-DotVoiceProtectedProcesses $Paths -AllSessions).Count) {
                $state.WasRunning=$true
                if (((Get-DotVoiceWaitMilliseconds) - $started) -ge 15000) { throw '管理员核心尚未停止，请退出点声后重试。' }
                Start-Sleep -Milliseconds 100
            }
        } else {
            # One-time migration of an old administrator UI, after its maintenance idle check.
            Wait-DotVoiceProtectedIdle $Paths
            foreach ($process in @(Get-DotVoiceProtectedProcesses $Paths)) {
                $state.WasRunning=$true
                Stop-Process -Id $process.Id -Force -ErrorAction Stop
                if (!$process.WaitForExit(15000)) { throw '管理员副本仍在运行，文件未更改。' }
            }
            $started = Get-DotVoiceWaitMilliseconds
            while (@(Get-DotVoiceLegacyWebViewProcesses $Paths).Count -and ((Get-DotVoiceWaitMilliseconds) - $started) -lt 15000) { Start-Sleep -Milliseconds 250 }
            foreach ($process in @(Get-DotVoiceLegacyWebViewProcesses $Paths)) { Stop-Process -Id $process.ProcessId -Force -ErrorAction SilentlyContinue }
        }
        if (@(Get-DotVoiceProtectedProcesses $Paths -AllSessions).Count) { throw '管理员组件仍在运行，文件未更改。' }
    } catch {
        if ($info.protected_task -or $info.legacy_task) { Resume-DotVoiceProtectedCopy $state }
        throw
    }
    return $state
}

function Resume-DotVoiceProtectedCopy {
    param($State)
    if (!$State) { return }
    $paths = if ($State.Paths) { $State.Paths } else { Get-DotVoicePaths }
    $info = Get-DotVoiceTaskInfo $paths
    # Both enabling and Run are gated. A restored pre-agent payload must never start its old UI.
    $capable = ($info.task_ours -and $info.task_secure -and (Test-DotVoiceAgentCapability $paths))
    if (!$info.task_exists) { return }
    $info.task.Enabled = ($State.WasEnabled -and $capable)
    if ($State.WasRunning -and $State.WasEnabled -and $capable) { [void]$info.task.Run($null) }
}

function Restore-DotVoiceTask {
    param($State, [string]$UserSid, [switch]$DeferResume)
    if ($State -and $State.TaskXml) {
        $xml = [xml]$State.TaskXml
        $settings = $xml.DocumentElement.SelectSingleNode('*[local-name()="Settings"]')
        $enabled = $settings.SelectSingleNode('*[local-name()="Enabled"]')
        if (!$enabled) { $enabled = $xml.CreateElement('Enabled', $xml.Task.NamespaceURI); [void]$settings.AppendChild($enabled) }
        $enabled.InnerText = 'false'
        [void](Get-DotVoiceScheduler).RegisterTask('DotVoice (管理员)', $xml.OuterXml, 6, $UserSid, $null, 3, $State.TaskSddl)
        if (!$DeferResume) { Resume-DotVoiceProtectedCopy $State }
    }
}

function Remove-DotVoiceProtectedTree {
    param([string]$Root, [string]$Parent)
    $full = [IO.Path]::GetFullPath($Root)
    if (![IO.Path]::GetDirectoryName($full).Equals([IO.Path]::GetFullPath($Parent), [StringComparison]::OrdinalIgnoreCase) -or [IO.Path]::GetFileName($full) -notmatch '^DotVoice($|-(stage|backup)-[a-f0-9]{32}$)') { throw '拒绝移除未知管理员目录。' }
    Assert-DotVoiceNoReparse $full
    [void]@(Get-DotVoiceTree $full)
    # .NET deletes a tree only after every entry was checked for links.
    [IO.Directory]::Delete($full, $true)
}

function Remove-DotVoiceOldBackups {
    # Left by an update that could not delete the files it had replaced, or the copy it had staged
    # (a scanner held one open). Until 0.14.12 a staged copy was never removed.
    param($Paths)
    foreach ($old in @(Get-ChildItem -LiteralPath $Paths.Parent -Directory -Force -ErrorAction SilentlyContinue | Where-Object { $_.Name -match '^DotVoice-(backup|stage)-[a-f0-9]{32}$' })) {
        try { Remove-DotVoiceProtectedTree $old.FullName $Paths.Parent } catch { }
    }
}

function Install-DotVoiceProtectedCopy {
    param($Paths, $Source, [string]$UserSid)
    Assert-DotVoiceNoReparse $Paths.Parent
    if (!(Test-DotVoiceAcl (Get-Acl -LiteralPath $Paths.Parent))) { throw 'Windows 程序文件目录权限不安全，无法创建管理员副本。' }
    $stage = Join-Path $Paths.Parent ('DotVoice-stage-' + [Guid]::NewGuid().ToString('N'))
    $backup = Join-Path $Paths.Parent ('DotVoice-backup-' + [Guid]::NewGuid().ToString('N'))
    $hadPrevious = $false; $published = $false; $stopped = $null
    try {
        New-DotVoiceProtectedDirectory $stage
        foreach ($directory in @('Temp')) { New-DotVoiceProtectedDirectory (Join-Path $stage $directory) -Runtime }
        foreach ($entry in $Source.files) {
            $destination = Resolve-DotVoiceManifestPath $stage $entry.path
            New-DotVoiceProtectedParents $stage $destination
            Copy-DotVoiceProtectedFile (Resolve-DotVoiceManifestPath $Paths.Source $entry.path) $destination
        }
        Copy-DotVoiceProtectedFile (Join-Path $Paths.Source 'installed-files.json') (Join-Path $stage 'installed-files.json')
        Write-DotVoiceProtectedText (Join-Path $stage 'pinned.json') ($Source | ConvertTo-Json -Depth 5 -Compress)
        Write-DotVoiceProtectedText (Join-Path $stage 'installed.json') (@{ version=$Source.version; scope='protected' } | ConvertTo-Json -Compress)
        [void](Get-DotVoicePin $stage)
        $stopped = Stop-DotVoiceProtectedCopy $Paths
        if (Test-Path -LiteralPath $Paths.Protected) {
            Assert-DotVoiceProtectedAcl $Paths.Protected -Copy
            Move-Item -LiteralPath $Paths.Protected -Destination $backup -ErrorAction Stop
            $hadPrevious = $true
        }
        Move-Item -LiteralPath $stage -Destination $Paths.Protected -ErrorAction Stop
        $published = $true
        [void](Get-DotVoicePin $Paths.Protected)
        Set-DotVoiceTask $Paths $UserSid
    } catch {
        if ($stopped) {
            if ($stopped.TaskXml) { Restore-DotVoiceTask $stopped $UserSid -DeferResume }
            elseif ((Get-DotVoiceTaskInfo $Paths).task_exists) { (Get-DotVoiceScheduler).DeleteTask('DotVoice (管理员)', 0) }
        }
        if ($published) {
            # A file the scanner still holds must not stop the old copy coming back: what is left of
            # the new one moves aside (to the stage name, cleaned below or by a later update).
            try { Remove-DotVoiceProtectedTree $Paths.Protected $Paths.Parent }
            catch { if (Test-Path -LiteralPath $Paths.Protected) { Move-Item -LiteralPath $Paths.Protected -Destination $stage -ErrorAction SilentlyContinue } }
        }
        if ($hadPrevious) { Move-Item -LiteralPath $backup -Destination $Paths.Protected -ErrorAction Stop }
        if ($stopped -and $stopped.TaskXml) { Resume-DotVoiceProtectedCopy $stopped }
        throw
    } finally {
        # Never in place of the reason the update failed (until 0.14.12 a held file's "access denied"
        # replaced it, and the staged copy stayed in Program Files).
        if (Test-Path -LiteralPath $stage) { try { Remove-DotVoiceProtectedTree $stage $Paths.Parent } catch { } }
    }
    # Committed: nothing from here on is a failed update, and none may read as one ("设置未更改"). Old files
    # that cannot go now go with the next update, or when the switch is turned off. And this was asked
    # for: a task that had been disabled before (by hand, by a rollback) is to run again.
    if ($stopped) { $stopped.WasEnabled = $true }
    try {
        if ($hadPrevious) { try { Remove-DotVoiceProtectedTree $backup $Paths.Parent } catch { } }
        Remove-DotVoiceOldBackups $Paths
    } finally { Resume-DotVoiceProtectedCopy $stopped }
}

function Assert-DotVoiceAdministrator {
    param([string]$UserSid)
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    $principal = [Security.Principal.WindowsPrincipal]::new($identity)
    if (!$principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator) -or !$UserSid -or $UserSid -ne $identity.User.Value) { throw '需要当前 Windows 账户的管理员确认。' }
}

function Invoke-DotVoiceProtectedCopy {
    param([ValidateSet('Enable', 'Refresh', 'Remove', 'Status', 'Quick', 'Verify')][string]$Action, [string]$SourceRoot, [string]$UserSid)
    $ErrorActionPreference = 'Stop'
    $paths = Get-DotVoicePaths $SourceRoot
    if ($Action -eq 'Status') { return (Get-DotVoiceProtectedStatus $paths | ConvertTo-Json -Compress) }
    if ($Action -eq 'Quick') { return (Get-DotVoiceQuickStatus $paths | ConvertTo-Json -Compress) }
    if ($Action -eq 'Verify') { return (Get-DotVoiceVerifyStatus $paths | ConvertTo-Json -Compress) }
    Assert-DotVoiceAdministrator $UserSid
    $task = Get-DotVoiceTaskInfo $paths
    if ($task.task_exists -and !$task.protected_task -and !$task.legacy_task) { throw '同名启动任务属于其他程序，设置未更改。' }
    if ($Action -eq 'Remove') {
        if (Test-Path -LiteralPath $paths.Protected) { Assert-DotVoiceProtectedAcl $paths.Protected -Copy }
        $stopped = Stop-DotVoiceProtectedCopy $paths
        try {
            if ($task.task_exists) { (Get-DotVoiceScheduler).DeleteTask('DotVoice (管理员)', 0) }
            if (Test-Path -LiteralPath $paths.Protected) { Remove-DotVoiceProtectedTree $paths.Protected $paths.Parent }
        } catch { Restore-DotVoiceTask $stopped $UserSid; throw }
        Remove-DotVoiceOldBackups $paths
    } else {
        $source = Get-DotVoiceSource $paths.Source
        if ($Action -eq 'Refresh') {
            $pin = Get-DotVoicePin $paths.Protected
            if ((Compare-DotVoiceVersion $source.version $pin.version) -lt 0) { throw '不能将管理员组件更新到较旧版本。' }
        }
        Install-DotVoiceProtectedCopy $paths $source $UserSid
    }
    $status = Get-DotVoiceProtectedStatus $paths
    if ($Action -eq 'Remove') { $status | Add-Member -NotePropertyName was_running -NotePropertyValue $stopped.WasRunning }
    return ($status | ConvertTo-Json -Compress)
}
