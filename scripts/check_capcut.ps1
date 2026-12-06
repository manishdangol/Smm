[CmdletBinding()]
param(
    [string]$ApiUrl = "http://localhost:9001"
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$mcpEntrypoint = Join-Path $repoRoot "tools\capcut-mcp-server\dist\index.js"
$apiEntrypoint = Join-Path $repoRoot "tools\VectCutAPI\capcut_server.py"
$apiPython = Join-Path $repoRoot "tools\VectCutAPI\.venv\Scripts\python.exe"
$openCodeConfig = Join-Path $repoRoot "opencode.json"

function Require-Path([string]$Path, [string]$Description) {
    if (-not (Test-Path $Path)) {
        throw "$Description is missing: $Path. Run .\scripts\setup_capcut.ps1 first."
    }
}

Require-Path $mcpEntrypoint "CapCut MCP build"
Require-Path $apiEntrypoint "VectCutAPI entrypoint"
Require-Path $apiPython "VectCutAPI Python executable"
Require-Path $openCodeConfig "OpenCode configuration"

$config = Get-Content -Raw -Path $openCodeConfig | ConvertFrom-Json
$server = $config.mcp.servers.capcut
if ($server.command[1] -ne "tools/capcut-mcp-server/dist/index.js") {
    throw "OpenCode configuration points to an unexpected CapCut MCP entrypoint."
}

try {
    $uri = [Uri]$ApiUrl
    if (-not $uri.IsAbsoluteUri -or $uri.Scheme -notin @("http", "https")) {
        throw "ApiUrl must be an absolute HTTP or HTTPS URL."
    }
} catch {
    throw "Invalid ApiUrl '$ApiUrl'."
}

try {
    # The MCP HTTP mode exposes /health; VectCutAPI itself is checked at its base URL.
    $response = Invoke-WebRequest -Method Get -Uri $ApiUrl -UseBasicParsing
    $statusCode = [int]$response.StatusCode
} catch {
    if ($_.Exception.Response) {
        $statusCode = [int]$_.Exception.Response.StatusCode
    } else {
        throw "VectCutAPI is unreachable at $ApiUrl."
    }
}

Write-Host "CapCut MCP build: ready"
Write-Host "VectCutAPI files: ready"
Write-Host "OpenCode configuration: ready"
Write-Host "VectCutAPI GET $ApiUrl returned HTTP $statusCode"
Write-Host "CapCut integration health check passed."
