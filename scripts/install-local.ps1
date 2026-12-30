param([switch]$ValidateOnly)
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
Set-Location -LiteralPath $projectRoot
if (-not (Get-Command python -ErrorAction SilentlyContinue)) { throw 'Install Python 3.11-3.13 first.' }
if (-not (Get-Command node -ErrorAction SilentlyContinue)) { throw 'Install Node.js 22.12+ first.' }
python -c "import sys; assert (3,11) <= sys.version_info[:2] < (3,14), 'Python 3.11-3.13 required'"
if ($LASTEXITCODE -ne 0) { throw 'Unsupported Python version.' }
node -e "const [major,minor]=process.versions.node.split('.').map(Number); if(major<22 || major===22 && minor<12) process.exit(1)"
if ($LASTEXITCODE -ne 0) { throw 'Node.js 22.12+ required.' }
if ($ValidateOnly) { Write-Output 'Prerequisites verified. No files changed.'; exit 0 }
if (-not (Test-Path 'venv/Scripts/python.exe')) {
    python -m venv venv
    if ($LASTEXITCODE -ne 0) { throw 'Virtual environment creation failed.' }
}
& './venv/Scripts/python.exe' -m pip install -r requirements.txt
if ($LASTEXITCODE -ne 0) { throw 'Python dependency installation failed.' }
Push-Location sentinal-ui
try {
    npm.cmd ci --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { throw 'Frontend dependency installation failed.' }
    npm.cmd run build
    if ($LASTEXITCODE -ne 0) { throw 'Frontend build failed.' }
} finally { Pop-Location }
if (-not (Test-Path '.env')) { Copy-Item '.env.example' '.env' }
& './venv/Scripts/python.exe' scripts/prepare_voice_model.py
if ($LASTEXITCODE -ne 0) { throw 'Local voice model preparation failed.' }
Write-Output 'Installed. Configure optional services in .env, then run scripts/start-local.ps1.'
