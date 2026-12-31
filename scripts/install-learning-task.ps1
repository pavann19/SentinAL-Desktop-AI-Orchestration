param([switch]$Register, [switch]$Unregister)
$ErrorActionPreference = 'Stop'
$taskName = 'SentinAL Local Learning'
$projectRoot = Split-Path $PSScriptRoot -Parent
$pythonPath = Join-Path $projectRoot 'venv\Scripts\pythonw.exe'
$learningData = Join-Path $projectRoot 'data\learning'
if ($Unregister) {
    Unregister-ScheduledTask -TaskName $taskName -Confirm:$false -ErrorAction SilentlyContinue
    return
}
if (-not (Test-Path -LiteralPath $pythonPath)) { throw 'Project Python environment is missing.' }
$action = New-ScheduledTaskAction -Execute $pythonPath -Argument ('-m agentic_core.learning.worker --data "' + $learningData + '"') -WorkingDirectory $projectRoot
$trigger = New-ScheduledTaskTrigger -AtLogOn -User ([System.Security.Principal.WindowsIdentity]::GetCurrent().Name)
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
if ($Register) {
    $reportPath = Join-Path $learningData 'acceptance.json'
    if (-not (Test-Path -LiteralPath $reportPath)) { throw 'Run and record implementation acceptance before registration.' }
    $report = Get-Content -LiteralPath $reportPath -Raw | ConvertFrom-Json
    if ($report.software_passed -ne $true) { throw 'Implementation acceptance has not passed.' }
    Register-ScheduledTask -TaskName $taskName -Action $action -Trigger $trigger -Settings $settings -RunLevel Limited -Description 'Local idle-only SentinAL research; requires an assistant heartbeat; reviewed code activation only.' -Force
} else {
    [pscustomobject]@{Task=$taskName; Python=$pythonPath; Data=$learningData; Registration='dry run; use -Register after acceptance'}
}
