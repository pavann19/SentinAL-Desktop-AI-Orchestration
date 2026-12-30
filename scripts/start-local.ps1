param([switch]$ValidateOnly)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $projectRoot
$pythonPath = Join-Path $projectRoot 'venv/Scripts/python.exe'
$vitePath = Join-Path $projectRoot 'sentinal-ui/node_modules/vite/bin/vite.js'
if (-not (Test-Path -LiteralPath $pythonPath) -or -not (Test-Path -LiteralPath $vitePath)) {
    throw 'Dependencies missing. Run scripts/install-local.ps1 first.'
}
if ($ValidateOnly) { Write-Output 'Launch dependencies verified. No processes started.'; exit 0 }
foreach ($port in 8000,5173) {
    if (Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction SilentlyContinue) {
        throw "Port $port is already occupied. Existing services were left running."
    }
}
New-Item -ItemType Directory -Force logs | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd-HHmmss'
$backend = Start-Process -FilePath $pythonPath -ArgumentList '-u','main.py' -WorkingDirectory $projectRoot -WindowStyle Hidden -RedirectStandardOutput "logs/backend-$stamp.out.log" -RedirectStandardError "logs/backend-$stamp.err.log" -PassThru
$frontend = Start-Process -FilePath (Get-Command node).Source -ArgumentList 'node_modules/vite/bin/vite.js','--host','127.0.0.1','--port','5173','--strictPort' -WorkingDirectory (Join-Path $projectRoot 'sentinal-ui') -WindowStyle Hidden -RedirectStandardOutput (Join-Path $projectRoot "logs/frontend-$stamp.out.log") -RedirectStandardError (Join-Path $projectRoot "logs/frontend-$stamp.err.log") -PassThru
$ready = $false
for ($attempt=0; $attempt -lt 90; $attempt++) {
    try {
        $health = Invoke-RestMethod 'http://127.0.0.1:8000/health' -TimeoutSec 2
        $page = Invoke-WebRequest 'http://127.0.0.1:5173' -UseBasicParsing -TimeoutSec 2
        if ($health.status -eq 'online' -and $page.StatusCode -eq 200) { $ready=$true; break }
    } catch {}
    Start-Sleep -Seconds 1
}
if (-not $ready) { throw "Services did not become ready. Inspect logs; launch PIDs $($backend.Id), $($frontend.Id)." }
Write-Output 'Backend and frontend ready: http://127.0.0.1:5173'
