param(
    [string]$Times = "09:00,13:00,19:00",
    [ValidateRange(15, 20)][int]$CommentInterval = 20,
    [string]$TaskPrefix = "SMM"
)

$ErrorActionPreference = "Stop"

function Fail([string]$Message) {
    Write-Error $Message
    exit 1
}

function Escape-Xml([string]$Value) {
    return [System.Security.SecurityElement]::Escape($Value)
}

if ($TaskPrefix -notmatch '^[A-Za-z0-9_-]+$') {
    Fail "TaskPrefix may only contain letters, digits, '_' and '-'."
}

$slots = @($Times -split "," | ForEach-Object { $_.Trim() })
if ($slots.Count -ne 3) {
    Fail "Times must contain exactly 3 HH:MM values, e.g. 09:00,13:00,19:00."
}
foreach ($slot in $slots) {
    if ($slot -notmatch '^([01]\d|2[0-3]):[0-5]\d$') {
        Fail "Invalid post time '$slot'; use 24-hour HH:MM."
    }
}

$repoRoot = Split-Path -Parent $PSScriptRoot
$pythonExe = Join-Path $repoRoot ".venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $pythonExe)) {
    Fail "Python not found at $pythonExe. Create the venv first (see README.md)."
}

function Write-TaskXml {
    param(
        [string]$Path,
        [string]$Name,
        [string]$Arguments,
        [string]$StartBoundary,
        [string]$RepetitionXml
    )

    $commandXml = Escape-Xml $pythonExe
    $workdirXml = Escape-Xml $repoRoot
    $argumentsXml = Escape-Xml $Arguments
    $descriptionXml = Escape-Xml "SMM scheduled job $Name"

    $xml = @"
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.4" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>$descriptionXml</Description>
  </RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>$StartBoundary</StartBoundary>
      <Enabled>true</Enabled>
      $RepetitionXml
      <ScheduleByDay>
        <DaysInterval>1</DaysInterval>
      </ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <!-- Missed slots are skipped, never replayed as a catch-up burst. -->
    <StartWhenAvailable>false</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT1H</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>$commandXml</Command>
      <Arguments>$argumentsXml</Arguments>
      <WorkingDirectory>$workdirXml</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"@

    [System.IO.File]::WriteAllText(
        $Path,
        $xml,
        [System.Text.Encoding]::Unicode
    )
}

function Register-Task {
    param([string]$Name, [string]$XmlPath)

    $output = & schtasks /Create /TN $Name /XML $XmlPath /F 2>&1
    $code = $LASTEXITCODE
    if ($output) {
        $output | ForEach-Object { Write-Host $_ }
    }
    if ($code -ne 0) {
        Fail "schtasks /Create failed for $Name (exit code $code)."
    }
    Write-Host "Registered: $Name"
}

$today = Get-Date
$definitions = @()
for ($index = 0; $index -lt $slots.Count; $index++) {
    $parsed = [datetime]::ParseExact(
        $slots[$index],
        "HH:mm",
        [System.Globalization.CultureInfo]::InvariantCulture
    )
    $start = [datetime]::new(
        $today.Year, $today.Month, $today.Day,
        $parsed.Hour, $parsed.Minute, 0
    ).ToString("yyyy-MM-ddTHH:mm:ss")
    $definitions += @{
        Name       = "$TaskPrefix-Post-$($index + 1)"
        Arguments  = "-m smm run-post"
        Start      = $start
        Repetition = ""
    }
}

$commentStart = (Get-Date).AddMinutes(1).ToString("yyyy-MM-ddTHH:mm:ss")
$repetition = "<Repetition><Interval>PT{0}M</Interval><Duration>PT24H</Duration><StopAtDurationEnd>false</StopAtDurationEnd></Repetition>" -f $CommentInterval
$definitions += @{
    Name       = "$TaskPrefix-Comments"
    Arguments  = "-m smm run-comments"
    Start      = $commentStart
    Repetition = $repetition
}

foreach ($definition in $definitions) {
    $xmlPath = Join-Path (
        [System.IO.Path]::GetTempPath()
    ) ("smm-{0}-{1}.xml" -f $TaskPrefix, $definition.Name)
    try {
        Write-TaskXml `
            -Path $xmlPath `
            -Name $definition.Name `
            -Arguments $definition.Arguments `
            -StartBoundary $definition.Start `
            -RepetitionXml $definition.Repetition
        Register-Task -Name $definition.Name -XmlPath $xmlPath
    }
    finally {
        if (Test-Path -LiteralPath $xmlPath) {
            Remove-Item -LiteralPath $xmlPath -Force -ErrorAction SilentlyContinue
        }
    }
}

Write-Host "Working directory: $repoRoot"
Write-Host "Python: $pythonExe"
Write-Host "Comment interval: every $CommentInterval minutes"
Write-Host "Missed task slots are skipped (StartWhenAvailable=false)."
exit 0
