[CmdletBinding()]
param(
    [string]$ApiUrl = "http://localhost:9001"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$apiPython = Join-Path $repoRoot "tools\VectCutAPI\.venv\Scripts\python.exe"
$entrypoint = Join-Path $repoRoot "tools\VectCutAPI\capcut_server.py"

if (-not (Test-Path $apiPython)) {
    throw "VectCutAPI Python executable is missing. Run .\scripts\setup_capcut.ps1 first."
}
if (-not (Test-Path $entrypoint)) {
    throw "VectCutAPI entrypoint is missing. Run .\scripts\setup_capcut.ps1 first."
}

try {
    $uri = [Uri]$ApiUrl
    if (-not $uri.IsAbsoluteUri -or $uri.Scheme -notin @("http", "https")) {
        throw "ApiUrl must be an absolute HTTP or HTTPS URL."
    }
} catch {
    throw "Invalid ApiUrl '$ApiUrl'."
}

$env:PORT = $uri.Port.ToString()
Write-Host "Starting VectCutAPI at $ApiUrl"
& $apiPython $entrypoint
exit $LASTEXITCODE
