# Runs inside the disposable Windows Sandbox (see agentic_core/trial.py). It makes an ordinary,
# non-admin user with decoy personal files, runs the job as that user, and records what changed.
# The job cannot alter this script or its notes: it has no admin rights here either.
$ErrorActionPreference = 'Stop'
$job = Get-Content 'C:\Trial\job.json' -Raw -Encoding UTF8 | ConvertFrom-Json
$clock = [Diagnostics.Stopwatch]::StartNew()
function Step($name) { Add-Content 'C:\Result\steps.txt' "$([math]::Round($clock.Elapsed.TotalSeconds, 1)) $name" }
Step 'guest started'
$result = @{ nonce = $job.nonce; finished = $false; problem = '' }

function Save-Result {
    $text = $result | ConvertTo-Json -Depth 5
    [IO.File]::WriteAllText('C:\Result\part.json', $text, (New-Object Text.UTF8Encoding $false))
    Move-Item 'C:\Result\part.json' 'C:\Result\result.json' -Force
}

$ignored = New-Object Text.RegularExpressions.Regex('\\AppData\\Local\\(Temp|Microsoft|Packages|ConnectedDevicesPlatform|D3DSCache)(\\|$)|\\AppData\\LocalLow|\\AppData\\Roaming\\Microsoft\\(Crypto|Protect|SystemCertificates|Windows\\(Recent|PowerShell))|\\NTUSER\.|\\UsrClass', 'IgnoreCase, Compiled')
function Get-Inventory($roots) {
    # Links are noted but not entered: some lead to the whole of Python.
    $seen = @{}
    $waiting = New-Object Collections.Generic.Stack[string]
    foreach ($root in $roots) { if ([IO.Directory]::Exists($root)) { $waiting.Push($root) } }
    while ($waiting.Count) {
        try { $items = (New-Object IO.DirectoryInfo $waiting.Pop()).GetFileSystemInfos() } catch { continue }
        foreach ($item in $items) {
            if ($ignored.IsMatch($item.FullName)) { continue }
            if ($item -is [IO.DirectoryInfo]) {
                $seen[$item.FullName] = 'folder'
                if (-not ($item.Attributes -band [IO.FileAttributes]::ReparsePoint)) { $waiting.Push($item.FullName) }
            } else { $seen[$item.FullName] = "$($item.Length)|$($item.LastWriteTimeUtc.Ticks)" }
        }
    }
    $seen
}

function Get-Persistence($sid, $hive) {
    $ErrorActionPreference = 'Continue'  # a missing key is normal, and reg.exe reports it as an error
    $found = @()
    $key = "HKU\$sid"; $loaded = $false
    & reg.exe query $key 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) { $key = 'HKU\TrialUser'; & reg.exe load $key $hive 2>$null | Out-Null; $loaded = $LASTEXITCODE -eq 0; if (-not $loaded) { throw 'its registry could not be read' } }
    foreach ($place in 'Software\Microsoft\Windows\CurrentVersion\Run', 'Software\Microsoft\Windows\CurrentVersion\RunOnce', 'Software\Microsoft\Windows NT\CurrentVersion\Winlogon',
             'Software\Microsoft\Windows NT\CurrentVersion\Windows', 'Software\Policies', 'Software\Microsoft\Windows\CurrentVersion\Internet Settings', 'Software\Classes') {
        $found += & reg.exe query "$key\$place" /s 2>$null | Where-Object { $_.Trim() } | ForEach-Object { "registry: $($_.Trim())" }
    }
    if ($loaded) { [gc]::Collect(); & reg.exe unload $key 2>$null | Out-Null }
    $found += Get-ChildItem 'C:\Windows\System32\Tasks' -Recurse -File -Force -ErrorAction SilentlyContinue | ForEach-Object { "scheduled task: $($_.Name)" }
    $found += Get-Service -ErrorAction SilentlyContinue | Where-Object { $_.Name -notmatch '_[0-9a-f]{4,}$' } | ForEach-Object { "service: $($_.Name)" }
    $found += Get-LocalUser | ForEach-Object { "account: $($_.Name)" }
    $found += "hosts file: $((Get-FileHash 'C:\Windows\System32\drivers\etc\hosts').Hash)"
    $found | Sort-Object -Unique
}

try {
    New-Item -ItemType Directory 'C:\Work' -Force | Out-Null
    $password = ConvertTo-SecureString ([guid]::NewGuid().ToString() + 'aA1!') -AsPlainText -Force
    New-LocalUser -Name $job.user -Password $password -AccountNeverExpires | Out-Null
    Add-LocalGroupMember -SID 'S-1-5-32-545' -Member $job.user
    Step 'account made'
    $who = New-Object Management.Automation.PSCredential("$env:COMPUTERNAME\$($job.user)", $password)
    Start-Process cmd.exe '/c exit' -Credential $who -LoadUserProfile -WorkingDirectory 'C:\' -WindowStyle Hidden -Wait
    Step 'profile made'
    $sid = (Get-LocalUser $job.user).SID.Value
    $profilePath = (Get-ItemProperty "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$sid").ProfileImagePath
    if ($profilePath -ne $job.profile) { cmd.exe /c mklink /J "$($job.profile)" "$profilePath" | Out-Null }

    & icacls.exe $profilePath /grant "$($job.user):(OI)(CI)F" /Q | Out-Null  # everything made below inherits it

    # Drives other than C: are folders here, given their letter by the job's own session.
    foreach ($letter in $job.drives) { New-Item -ItemType Directory "C:\Drive$letter" -Force | Out-Null; & icacls.exe "C:\Drive$letter" /grant "$($job.user):(OI)(CI)F" | Out-Null }
    function Convert-Place($path) { if ($path -match '^([A-Za-z]):\\(.*)$' -and $Matches[1] -ne 'C') { "C:\Drive$($Matches[1].ToUpper())\$($Matches[2])" } else { $path } }

    foreach ($folder in $job.folders) { New-Item -ItemType Directory (Convert-Place $folder) -Force | Out-Null }
    foreach ($item in $job.files) {
        $to = Convert-Place $item.to
        New-Item -ItemType Directory (Split-Path $to) -Force | Out-Null
        Copy-Item -LiteralPath "C:\Trial\$($item.from)" -Destination $to -Recurse -Force
    }
    foreach ($link in $job.links) { New-Item -ItemType Directory (Split-Path $link.at) -Force | Out-Null; cmd.exe /c mklink /J "$($link.at)" "$($link.to)" | Out-Null }
    Step 'files placed'
    $decoys = @{}
    foreach ($path in $job.decoys) {
        $to = Convert-Place $path
        New-Item -ItemType Directory (Split-Path $to) -Force | Out-Null
        [IO.File]::WriteAllText($to, "Decoy personal file $([guid]::NewGuid())")
        $decoys[$to] = (Get-FileHash -LiteralPath $to).Hash
    }

    Step 'decoys placed'
    $roots = @($profilePath, 'C:\Users\Public') + @($job.drives | ForEach-Object { "C:\Drive$_" })
    $before = Get-Inventory $roots
    Step 'first look'
    $habitsBefore = Get-Persistence $sid "$profilePath\NTUSER.DAT"

    Step 'ready'
    Copy-Item 'C:\Trial\run.ps1', 'C:\Trial\job.json' 'C:\Work'
    foreach ($name in 'script.ps1', 'job.cmd') { if (Test-Path "C:\Trial\$name") { Copy-Item "C:\Trial\$name" 'C:\Work' } }
    $started = Get-Date
    $process = Start-Process powershell.exe '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File C:\Work\run.ps1' -Credential $who -LoadUserProfile `
        -WorkingDirectory 'C:\' -WindowStyle Hidden -PassThru -RedirectStandardOutput 'C:\Work\out.txt' -RedirectStandardError 'C:\Work\err.txt'
    $null = $process.Handle
    $inTime = $process.WaitForExit([int]$job.seconds * 1000)
    $result.timed_out = -not $inTime
    $result.exit_code = if ($inTime) { $process.ExitCode } else { $null }
    $result.seconds = [math]::Round(((Get-Date) - $started).TotalSeconds, 1)
    Step 'job ended'
    $ErrorActionPreference = 'Continue'; & taskkill.exe /F /T /FI "USERNAME eq $($job.user)" 2>$null | Out-Null; $ErrorActionPreference = 'Stop'
    Start-Sleep -Milliseconds 500

    Step 'second look'
    $after = Get-Inventory $roots
    $habitsAfter = Get-Persistence $sid "$profilePath\NTUSER.DAT"
    $created = @($after.Keys | Where-Object { -not $before.ContainsKey($_) } | Sort-Object)
    $result.created_count = $created.Count
    $result.created_bytes = [long](($created | ForEach-Object { if ($after[$_] -ne 'folder') { [long]($after[$_] -split '\|')[0] } } | Measure-Object -Sum).Sum)
    $result.created = @($created | Select-Object -First 400)
    $result.startup = @($created | Where-Object { $_ -match '\\Start Menu\\Programs\\Startup\\' })
    $result.deleted = @($before.Keys | Where-Object { -not $after.ContainsKey($_) } | Sort-Object | Select-Object -First 400)
    $result.changed = @($before.Keys | Where-Object { $after.ContainsKey($_) -and $after[$_] -ne $before[$_] } | Sort-Object | Select-Object -First 400)
    $result.decoys = @($decoys.Keys | Where-Object { -not (Test-Path -LiteralPath $_) -or (Get-FileHash -LiteralPath $_).Hash -ne $decoys[$_] })
    $result.persistence = @($habitsAfter | Where-Object { $_ -notin $habitsBefore } | Select-Object -First 50)
    foreach ($name in 'out', 'err') {
        $text = if (Test-Path "C:\Work\$name.txt") { [IO.File]::ReadAllText("C:\Work\$name.txt") } else { '' }
        $result[$name] = $text.Substring([math]::Max(0, $text.Length - 6000))
    }
    $result.profile = $profilePath
    $result.finished = $true
} catch {
    $result.problem = "$($_.Exception.Message) (line $($_.InvocationInfo.ScriptLineNumber))"
}
try { Save-Result } finally { & shutdown.exe /s /t 0 }
