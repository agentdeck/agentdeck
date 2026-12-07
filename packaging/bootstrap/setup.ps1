# SPEC-LOCAL-SETUP. PowerShell/.NET only; never changes execution policy.
[CmdletBinding()]
param(
    [string]$Version,
    [string]$DataDir = $env:AGENTDECK_HOME,
    [string]$Pins,
    [string]$Archive,
    [switch]$PrintTarget
)
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$stage = $null
$lockStream = $null
$pointer = $null

function Fail([string]$Message) { throw "AgentDeck setup: $Message" }
function Get-ArchiveSha256([string]$Path) {
    # Use the platform cryptography API directly: optional module autoloading
    # is not reliable when bootstrap intentionally has a restricted PATH.
    $algorithm = [Security.Cryptography.SHA256]::Create()
    $stream = [IO.File]::OpenRead($Path)
    try {
        return [BitConverter]::ToString($algorithm.ComputeHash($stream)).Replace('-', '').ToLowerInvariant()
    } finally {
        $stream.Dispose()
        $algorithm.Dispose()
    }
}
function Invoke-PrivatePython([string]$Executable, [string]$FixedArguments) {
    $info = New-Object Diagnostics.ProcessStartInfo
    $info.FileName = $Executable
    $info.Arguments = $FixedArguments
    $info.UseShellExecute = $false
    $info.CreateNoWindow = $true
    $info.RedirectStandardOutput = $true
    $info.RedirectStandardError = $true
    $info.StandardOutputEncoding = New-Object Text.UTF8Encoding($false)
    $info.StandardErrorEncoding = New-Object Text.UTF8Encoding($false)
    $process = New-Object Diagnostics.Process
    $process.StartInfo = $info
    try {
        $process.Start() | Out-Null
        $stdoutTask = $process.StandardOutput.ReadToEndAsync()
        $stderrTask = $process.StandardError.ReadToEndAsync()
        if (!$process.WaitForExit(120000)) { $process.Kill(); Fail 'Bundled interpreter validation timed out.' }
        $stdout = $stdoutTask.GetAwaiter().GetResult()
        $stderrTask.GetAwaiter().GetResult() | Out-Null
        return [PSCustomObject]@{ ExitCode = $process.ExitCode; Stdout = $stdout }
    } finally { $process.Dispose() }
}
function Test-Runtime([string]$Root, [string]$ExpectedVersion) {
    $python = Join-Path $Root 'python/python.exe'
    if (!(Test-Path -LiteralPath $python -PathType Leaf) -or
        !(Test-Path -LiteralPath (Join-Path $Root 'agentdeck.ps1') -PathType Leaf) -or
        !(Test-Path -LiteralPath (Join-Path $Root 'runtime-manifest.json') -PathType Leaf)) { return $false }
    if (!(Test-Path -LiteralPath (Join-Path $Root 'VERSION') -PathType Leaf)) { return $false }
    if ((Get-Content -LiteralPath (Join-Path $Root 'VERSION') -Raw).Trim() -cne $ExpectedVersion) { return $false }
    $imports = Invoke-PrivatePython $python '-I -B -X utf8 -c "import agentdeck, yaml, openai, anthropic; import google.genai; hasattr(agentdeck, ''OllamaPlayer'') and __import__(''ollama'')"'
    if ($imports.ExitCode -ne 0) { return $false }
    $doctor = Invoke-PrivatePython $python '-I -B -X utf8 -m agentdeck doctor --json'
    if ($doctor.ExitCode -ne 0 -or !$doctor.Stdout) { return $false }
    $report = $doctor.Stdout | ConvertFrom-Json
    return $report.ok -eq $true -and $report.data.agentdeck_version -ceq $ExpectedVersion -and $report.data.documentation.ok -eq $true
}

try {
    if (!$Pins) { $Pins = Join-Path $PSScriptRoot 'runtime-pins.tsv' }
    if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
        Fail 'This bootstrap requires native Windows. Use setup.sh in WSL, Linux, or macOS.'
    }
    $architecture = $env:PROCESSOR_ARCHITEW6432
    if (!$architecture) { $architecture = $env:PROCESSOR_ARCHITECTURE }
    if ($architecture -ne 'AMD64') { Fail "Unsupported Windows architecture: $architecture" }
    $target = 'windows-x86_64'
    if ($PrintTarget) { Write-Output $target; return }
    if (!$Version) { $Version = (Get-Content -LiteralPath (Join-Path $PSScriptRoot 'runtime-version.txt') -Raw).Trim() }
    if ($Version -notmatch '^[A-Za-z0-9][A-Za-z0-9._+\-]*$' -or $Version.Contains('..')) { Fail 'Invalid version.' }
    if (!$DataDir) {
        if (!$env:LOCALAPPDATA) { Fail 'LOCALAPPDATA is unavailable; select an explicit data directory.' }
        $DataDir = Join-Path $env:LOCALAPPDATA 'AgentDeck'
    }
    if (!(Test-Path -LiteralPath $Pins -PathType Leaf)) { Fail 'No trusted runtime pins. Supply reviewed pins for a built runtime.' }
    $matches = @(Get-Content -LiteralPath $Pins | Where-Object { $_ -and !$_.StartsWith('#') } |
        ForEach-Object { ,($_ -split "`t") } |
        Where-Object { $_.Count -eq 5 -and $_[0] -ceq $Version -and $_[1] -ceq $target })
    if ($matches.Count -ne 1) { Fail "No unique trusted pin for $Version / $target." }
    $pin = $matches[0]
    $url = [Uri]$pin[2]
    $expected = $pin[3]
    $filename = $pin[4]
    if ($url.Scheme -cne 'https' -or $url.UserInfo -or !$url.IsAbsoluteUri) { Fail 'Runtime pin must use credential-free HTTPS.' }
    if (!$url.AbsoluteUri.StartsWith('https://github.com/agentdeck/agentdeck/releases/download/', [StringComparison]::Ordinal)) { Fail 'Runtime pin must use the official AgentDeck HTTPS release location.' }
    if ($expected -cnotmatch '^[0-9a-f]{64}$') { Fail 'Invalid pinned SHA-256.' }
    if ($filename -cnotmatch '^[A-Za-z0-9][A-Za-z0-9._+\-]*\.zip$') { Fail 'Invalid Windows runtime ZIP filename.' }
    if ($url.Segments[-1] -cne $filename) { Fail 'Runtime URL and archive filename differ.' }
    $DataDir = [IO.Path]::GetFullPath($DataDir)
    $versionRoot = Join-Path (Join-Path $DataDir 'runtimes') $Version
    $lockRoot = Join-Path $DataDir 'locks'
    [IO.Directory]::CreateDirectory($versionRoot) | Out-Null
    [IO.Directory]::CreateDirectory($lockRoot) | Out-Null
    $dest = Join-Path $versionRoot $target
    $lockPath = Join-Path $lockRoot "$Version-$target.lock"
    for ($attempt = 0; $attempt -lt 60; $attempt++) {
        try { $lockStream = [IO.File]::Open($lockPath, 'OpenOrCreate', 'ReadWrite', 'None'); break }
        catch [IO.IOException] { if ($attempt -eq 59) { Fail 'Installation lock timeout; another setup may be active.' }; Start-Sleep -Seconds 1 }
    }
    if (Test-Path -LiteralPath $dest) {
        $receipt = Join-Path $dest '.archive-sha256'
        if (!(Test-Path -LiteralPath $receipt -PathType Leaf) -or
            (Get-Content -LiteralPath $receipt -Raw).Trim() -cne $expected) { Fail 'Existing runtime receipt differs from trusted pin; prior files were preserved.' }
        if (!(Test-Runtime $dest $Version)) { Fail 'Existing runtime validation failed; prior files were preserved.' }
    } else {
        $stage = Join-Path $versionRoot ('.prepare-' + [Guid]::NewGuid().ToString('N'))
        [IO.Directory]::CreateDirectory($stage) | Out-Null
        $download = Join-Path $stage 'download.zip'
        if ($Archive) {
            if (!(Test-Path -LiteralPath $Archive -PathType Leaf)) { Fail 'Local runtime archive is missing.' }
            [IO.File]::Copy([IO.Path]::GetFullPath($Archive), $download)
        } else {
            # Manual redirect handling prevents a public HTTPS URL downgrading to HTTP.
            Add-Type -AssemblyName System.Net.Http
            $handler = New-Object Net.Http.HttpClientHandler
            $handler.AllowAutoRedirect = $false
            $client = New-Object Net.Http.HttpClient($handler)
            $client.Timeout = [TimeSpan]::FromSeconds(600)
            try {
                $next = $url
                for ($redirects = 0; $redirects -le 10; $redirects++) {
                    $response = $client.GetAsync($next, [Net.Http.HttpCompletionOption]::ResponseHeadersRead).GetAwaiter().GetResult()
                    if ([int]$response.StatusCode -ge 300 -and [int]$response.StatusCode -lt 400) {
                        $location = $response.Headers.Location
                        if (!$location) { Fail 'Runtime download returned an invalid redirect.' }
                        $next = New-Object Uri($next, $location)
                        $response.Dispose()
                        if ($next.Scheme -cne 'https' -or $next.UserInfo) { Fail 'Runtime download rejected an insecure redirect.' }
                        continue
                    }
                    $response.EnsureSuccessStatusCode() | Out-Null
                    $output = [IO.File]::Create($download)
                    try { $response.Content.CopyToAsync($output).GetAwaiter().GetResult() } finally { $output.Dispose(); $response.Dispose() }
                    break
                }
                if (!(Test-Path -LiteralPath $download -PathType Leaf)) { Fail 'Too many runtime download redirects.' }
            } catch { Fail 'Runtime download failed. Check network access and release availability; no installation was activated.' }
            finally { $client.Dispose(); $handler.Dispose() }
        }
        if ((Get-ArchiveSha256 $download) -cne $expected) { Fail 'Runtime checksum mismatch; prior installation preserved.' }
        Add-Type -AssemblyName System.IO.Compression.FileSystem
        $zip = [IO.Compression.ZipFile]::OpenRead($download)
        try {
            if (!$zip.Entries.Count) { Fail 'Empty runtime archive.' }
            $seen = New-Object 'System.Collections.Generic.HashSet[string]' ([StringComparer]::OrdinalIgnoreCase)
            $kinds = @{}
            $totalBytes = [long]0
            foreach ($entry in $zip.Entries) {
                $name = $entry.FullName.TrimEnd('/')
                if (!$name -or $name -cnotmatch '^[A-Za-z0-9_+./-]+$' -or $name.StartsWith('/') -or $name.Contains('//')) { Fail 'Unsafe archive path.' }
                foreach ($part in ($name -split '/')) {
                    if ($part -in '.', '..', '' -or $part.EndsWith('.') -or $part -match '^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(\.|$)') { Fail 'Unsafe archive path segment.' }
                }
                if (!$seen.Add($name)) { Fail 'Duplicate archive member.' }
                $isDirectory = $entry.FullName.EndsWith('/')
                $kind = ($entry.ExternalAttributes -shr 16) -band 0xF000
                if ($kind -ne 0 -and $kind -ne 0x8000 -and $kind -ne 0x4000) { Fail 'Unsafe archive member type (links and special files are forbidden).' }
                if (($kind -eq 0x4000 -and !$isDirectory) -or (($entry.ExternalAttributes -band 0x400) -ne 0)) { Fail 'Unsafe archive member attributes.' }
                $kinds[$name] = $isDirectory
                $totalBytes += $entry.Length
                if ($totalBytes -gt 2147483648 -or $zip.Entries.Count -gt 100000) { Fail 'Runtime archive exceeds extraction safety limits.' }
            }
            foreach ($name in $kinds.Keys) {
                $parent = $name
                while ($parent.Contains('/')) {
                    $parent = $parent.Substring(0, $parent.LastIndexOf('/'))
                    if ($kinds.ContainsKey($parent) -and !$kinds[$parent]) { Fail 'Archive file/directory conflict.' }
                }
            }
            $runtime = Join-Path $stage 'runtime'
            [IO.Directory]::CreateDirectory($runtime) | Out-Null
            foreach ($entry in $zip.Entries) {
                $path = Join-Path $runtime $entry.FullName.Replace('/', [IO.Path]::DirectorySeparatorChar)
                if ($entry.FullName.EndsWith('/')) { [IO.Directory]::CreateDirectory($path) | Out-Null; continue }
                [IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($path)) | Out-Null
                $source = $entry.Open()
                $output = [IO.File]::Open($path, 'CreateNew', 'Write', 'None')
                try { $source.CopyTo($output) } finally { $source.Dispose(); $output.Dispose() }
            }
        } finally { $zip.Dispose() }
        if (!(Test-Runtime $runtime $Version)) { Fail 'Bundled interpreter validation failed; prior installation preserved.' }
        [IO.File]::WriteAllText((Join-Path $runtime '.archive-sha256'), $expected + "`n")
        [IO.Directory]::Move($runtime, $dest)
    }
    $pointer = Join-Path $DataDir ('.current-runtime-' + [Guid]::NewGuid().ToString('N'))
    [IO.File]::WriteAllText($pointer, $dest + "`n")
    $current = Join-Path $DataDir 'current-runtime.txt'
    if ([IO.File]::Exists($current)) {
        # Windows PowerShell 5 can bind $null as an empty backup-path string.
        # Give Replace a real sibling path so activation remains atomic.
        $backup = Join-Path $DataDir ('.previous-runtime-' + [Guid]::NewGuid().ToString('N'))
        [IO.File]::Replace($pointer, $current, $backup)
        [IO.File]::Delete($backup)
    }
    else { [IO.File]::Move($pointer, $current) }
    $pointer = $null
    Write-Output (Join-Path $dest 'agentdeck.ps1')
    exit 0
} catch {
    # No exception dump: network diagnostics may carry sensitive environment data.
    $message = [string]$_.Exception.Message
    if (!$message.StartsWith('AgentDeck setup:')) { $message = 'AgentDeck setup: preparation failed; check permissions, archive format, and native host support.' }
    [Console]::Error.WriteLine($message)
    exit 1
} finally {
    if ($stage -and [IO.Directory]::Exists($stage)) { Remove-Item -LiteralPath $stage -Recurse -Force }
    if ($pointer -and [IO.File]::Exists($pointer)) { [IO.File]::Delete($pointer) }
    if ($lockStream) { $lockStream.Dispose() }
}
