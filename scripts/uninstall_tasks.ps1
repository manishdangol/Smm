param(
    [string]$TaskPrefix = "SMM"
)

$ErrorActionPreference = "Stop"

if ($TaskPrefix -notmatch '^[A-Za-z0-9_-]+$') {
    Write-Error "TaskPrefix may only contain letters, digits, '_' and '-'."
    exit 1
}

$names = @(
    "$TaskPrefix-Post-1",
    "$TaskPrefix-Post-2",
    "$TaskPrefix-Post-3",
    "$TaskPrefix-Comments"
)

$failed = $false
foreach ($name in $names) {
    $null = & schtasks /Query /TN $name 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Host "Not registered: $name"
        continue
    }

    $output = & schtasks /Delete /TN $name /F 2>&1
    $code = $LASTEXITCODE
    if ($output) {
        $output | ForEach-Object { Write-Host $_ }
    }
    if ($code -ne 0) {
        Write-Host "FAILED to delete $name (exit code $code)."
        $failed = $true
    }
    else {
        Write-Host "Deleted: $name"
    }
}

if ($failed) {
    exit 1
}

Write-Host "SMM scheduled tasks removed."
exit 0
