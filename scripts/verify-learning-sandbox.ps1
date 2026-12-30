param([string]$OutputDirectory = 'logs\learning-sandbox-verification')
$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path $PSScriptRoot -Parent
$outputRoot = [IO.Path]::GetFullPath((Join-Path $projectRoot $OutputDirectory))
if (-not $outputRoot.StartsWith(($projectRoot + '\'), [StringComparison]::OrdinalIgnoreCase)) { throw 'Output must stay inside the project.' }
if (Test-Path -LiteralPath $outputRoot) { throw 'Use a new output directory to preserve earlier evidence.' }
$inputPath = Join-Path $outputRoot 'input'
$resultsPath = Join-Path $outputRoot 'results'
New-Item -ItemType Directory -Path $inputPath, $resultsPath -Force | Out-Null
Set-Content -LiteralPath (Join-Path $inputPath 'sentinel.txt') -Value 'immutable'
$guest = @'
$ErrorActionPreference = 'Stop'
$readOnly = $false
try { Set-Content -LiteralPath 'C:\Input\sentinel.txt' -Value 'changed' -ErrorAction Stop } catch { $readOnly = $true }
$routes = @(Get-NetRoute -DestinationPrefix '0.0.0.0/0' -ErrorAction SilentlyContinue)
$result = @{ read_only_mapping=$readOnly; no_default_network_route=($routes.Count -eq 0); user_profile_not_mapped=(-not (Test-Path 'C:\HostProfile')); passed=($readOnly -and $routes.Count -eq 0) }
$result | ConvertTo-Json | Set-Content -LiteralPath 'C:\Results\result.json'
shutdown.exe /s /t 0
'@
Set-Content -LiteralPath (Join-Path $inputPath 'verify.ps1') -Value $guest
$escapedInput = [Security.SecurityElement]::Escape($inputPath)
$escapedResults = [Security.SecurityElement]::Escape($resultsPath)
$configuration = @"
<Configuration><Networking>Disable</Networking><vGPU>Disable</vGPU><MemoryInMB>2048</MemoryInMB>
<ClipboardRedirection>Disable</ClipboardRedirection><AudioInput>Disable</AudioInput><VideoInput>Disable</VideoInput><PrinterRedirection>Disable</PrinterRedirection>
<MappedFolders><MappedFolder><HostFolder>$escapedInput</HostFolder><SandboxFolder>C:\Input</SandboxFolder><ReadOnly>true</ReadOnly></MappedFolder>
<MappedFolder><HostFolder>$escapedResults</HostFolder><SandboxFolder>C:\Results</SandboxFolder><ReadOnly>false</ReadOnly></MappedFolder></MappedFolders>
<LogonCommand><Command>powershell.exe -NoProfile -ExecutionPolicy Bypass -File C:\Input\verify.ps1</Command></LogonCommand></Configuration>
"@
$configPath = Join-Path $outputRoot 'verify.wsb'
Set-Content -LiteralPath $configPath -Value $configuration
$process = Start-Process -FilePath "$env:WINDIR\System32\WindowsSandbox.exe" -ArgumentList ('"' + $configPath + '"') -WindowStyle Hidden -PassThru
[pscustomobject]@{Pid=$process.Id; Result=(Join-Path $resultsPath 'result.json'); Configuration=$configPath} | ConvertTo-Json
