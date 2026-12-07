# Invoke with the host's normal script authorization policy.
$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false)
$OutputEncoding = [Console]::OutputEncoding

# Windows PowerShell 5 loses empty arguments and embedded quotes when splatting
# to a native executable. Encode argv using the Windows C-runtime quoting rules.
function ConvertTo-NativeArgument([string]$Value) {
    $encoded = New-Object System.Text.StringBuilder
    [void]$encoded.Append([char]34)
    $slashes = 0
    foreach ($character in $Value.ToCharArray()) {
        if ([int]$character -eq 92) {
            $slashes++
        } elseif ([int]$character -eq 34) {
            [void]$encoded.Append([char]92, 2 * $slashes + 1)
            [void]$encoded.Append([char]34)
            $slashes = 0
        } else {
            [void]$encoded.Append([char]92, $slashes)
            [void]$encoded.Append($character)
            $slashes = 0
        }
    }
    [void]$encoded.Append([char]92, 2 * $slashes)
    [void]$encoded.Append([char]34)
    return $encoded.ToString()
}

$nativeArguments = @('-X', 'utf8', '-B', '-E', '-s', (Join-Path $PSScriptRoot 'launcher.py')) + @($args)
$encodedArguments = @($nativeArguments | ForEach-Object { ConvertTo-NativeArgument ([string]$_) })
$start = New-Object System.Diagnostics.ProcessStartInfo
$start.FileName = Join-Path $PSScriptRoot 'python\python.exe'
$start.Arguments = $encodedArguments -join ' '
$start.UseShellExecute = $false
$start.WorkingDirectory = (Get-Location).ProviderPath
$process = [System.Diagnostics.Process]::Start($start)
$process.WaitForExit()
exit $process.ExitCode
