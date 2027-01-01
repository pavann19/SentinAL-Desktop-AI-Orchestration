# Runs as the ordinary user inside the sandbox: the same surroundings as on the real PC, then the job.
$job = Get-Content 'C:\Work\job.json' -Raw -Encoding UTF8 | ConvertFrom-Json
$env:USERPROFILE = $job.profile; $env:HOMEDRIVE = 'C:'; $env:HOMEPATH = $job.profile.Substring(2)
$env:APPDATA = "$($job.profile)\AppData\Roaming"; $env:LOCALAPPDATA = "$($job.profile)\AppData\Local"
$env:TEMP = "$env:LOCALAPPDATA\Temp"; $env:TMP = $env:TEMP; $env:USERNAME = $job.user
$env:PATH = (@($job.path) + $env:PATH) -join ';'
$env:CI = '1'
foreach ($letter in $job.drives) { & subst.exe "${letter}:" "C:\Drive$letter" }
Set-Location -LiteralPath $job.cwd
if ($job.command) {
    & cmd.exe /d /c C:\Work\job.cmd
} else {
    # A script may end by waiting for the Enter key, and nobody is here to press it.
    & powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -Command "function Read-Host { '' }; & 'C:\Work\script.ps1'; if (-not `$?) { exit 1 }; exit `$LASTEXITCODE"
}
exit $LASTEXITCODE
