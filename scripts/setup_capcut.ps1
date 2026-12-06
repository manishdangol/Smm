[CmdletBinding()]
param(
    [string]$ApiUrl = "http://localhost:9001",
    [string]$PythonCommand = ""
)

$ErrorActionPreference = "Stop"
Set-StrictMode -Version Latest

$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$toolsRoot = Join-Path $repoRoot "tools"
$mcpRoot = Join-Path $toolsRoot "capcut-mcp-server"
$apiRoot = Join-Path $toolsRoot "VectCutAPI"
$apiVenv = Join-Path $apiRoot ".venv"
$mcpUrl = "https://github.com/Atx-Guy/capcut-mcp-server.git"
$apiUrlSource = "https://github.com/sun-guannan/VectCutAPI.git"

function Require-Command([string]$Name) {
    if (-not (Get-Command $Name -ErrorAction SilentlyContinue)) {
        throw "Required command '$Name' was not found on PATH."
    }
}

Require-Command "git"
Require-Command "node"
Require-Command "npm"

$pythonExplicit = [bool]$PythonCommand
if ($pythonExplicit) {
    $pythonExe = $PythonCommand
    $pythonArgs = @()
} elseif (Get-Command "py" -ErrorAction SilentlyContinue) {
    $pythonExe = "py"
    $pythonArgs = @("-3.12")
} elseif (Get-Command "python" -ErrorAction SilentlyContinue) {
    $pythonExe = "python"
    $pythonArgs = @()
} else {
    throw "Required Python command was not found. Install Python 3.12 or pass -PythonCommand."
}

try {
    $pythonVersion = (& $pythonExe @pythonArgs --version 2>&1 | Out-String).Trim()
    $pythonExitCode = $LASTEXITCODE
} catch {
    $pythonVersion = ""
    $pythonExitCode = 1
}

if (
    ($pythonExitCode -ne 0 -or $pythonVersion -notmatch "^Python 3\.(\d+)") `
    -and -not $pythonExplicit `
    -and $pythonExe -eq "py" `
    -and (Get-Command "python" -ErrorAction SilentlyContinue)
) {
    $pythonExe = "python"
    $pythonArgs = @()
    try {
        $pythonVersion = (& $pythonExe --version 2>&1 | Out-String).Trim()
        $pythonExitCode = $LASTEXITCODE
    } catch {
        $pythonVersion = ""
        $pythonExitCode = 1
    }
}

if ($pythonExitCode -ne 0 -or $pythonVersion -notmatch "^Python 3\.(\d+)") {
    throw "Python 3.12 or newer is required. Detected: $pythonVersion"
}
$pythonMinor = [int]$Matches[1]
if ($pythonMinor -lt 12) {
    throw "Python 3.12 or newer is required. Detected: $pythonVersion"
}

New-Item -ItemType Directory -Path $toolsRoot -Force | Out-Null

function Ensure-Repository([string]$Path, [string]$Url) {
    if (Test-Path $Path) {
        $resolvedPath = (Resolve-Path $Path).Path
        $repositoryRoot = (& git -C $Path rev-parse --show-toplevel 2>$null | Select-Object -First 1)
        if ($LASTEXITCODE -ne 0 -or -not $repositoryRoot) {
            throw "Refusing to overwrite existing non-repository path: $Path"
        }
        $repositoryRoot = (Resolve-Path $repositoryRoot.Trim()).Path
        if ([IO.Path]::GetFullPath($repositoryRoot) -ne [IO.Path]::GetFullPath($resolvedPath)) {
            throw "Refusing to use a parent repository as checkout: $Path"
        }
        Write-Host "Using existing repository: $Path"
        return
    }

    Write-Host "Cloning $Url"
    & git clone $Url $Path
    if ($LASTEXITCODE -ne 0) {
        throw "Could not clone $Url."
    }
}

Ensure-Repository $mcpRoot $mcpUrl
Ensure-Repository $apiRoot $apiUrlSource

Push-Location $mcpRoot
try {
    if (Test-Path "package-lock.json") {
        & npm ci
    } else {
        & npm install
    }
    if ($LASTEXITCODE -ne 0) {
        throw "CapCut MCP dependency installation failed."
    }
    & npm run build
    if ($LASTEXITCODE -ne 0) {
        throw "CapCut MCP build failed."
    }
} finally {
    Pop-Location
}

if (-not (Test-Path $apiVenv)) {
    & $pythonExe @pythonArgs -m venv $apiVenv
    if ($LASTEXITCODE -ne 0) {
        throw "Could not create the VectCutAPI virtual environment."
    }
}

$apiPython = Join-Path $apiVenv "Scripts\python.exe"
if (-not (Test-Path $apiPython)) {
    throw "VectCutAPI Python executable is missing: $apiPython"
}

$requirements = Join-Path $apiRoot "requirements.txt"
if (-not (Test-Path $requirements)) {
    throw "VectCutAPI requirements file is missing: $requirements"
}

& $apiPython -m pip install -r $requirements
if ($LASTEXITCODE -ne 0) {
    throw "VectCutAPI dependency installation failed."
}

Write-Host ""
Write-Host "CapCut integration setup complete."
Write-Host "CAPCUT_API_URL: $ApiUrl"
Write-Host "Start backend: .\scripts\start_vectcutapi.ps1 -ApiUrl $ApiUrl"
Write-Host "Check setup:  .\scripts\check_capcut.ps1 -ApiUrl $ApiUrl"
Write-Host "OpenCode config: opencode.json"
