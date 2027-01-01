# PyroDisplay - Windows installer
# Run from a PowerShell window in the PyroDisplay folder:
#   powershell -ExecutionPolicy Bypass -File windows\install.ps1
#   powershell -ExecutionPolicy Bypass -File windows\install.ps1 -Uninstall
param([switch]$Uninstall)
$ErrorActionPreference = 'Stop'

function Say($m)  { Write-Host $m }
function Ok($m)   { Write-Host "[OK] $m" }
function Fail($m) { Write-Host "[ERROR] $m" -ForegroundColor Red; exit 1 }

$Repo = Split-Path -Parent $PSScriptRoot
$Base = Join-Path $env:LOCALAPPDATA 'PyroDisplay'
$ConfDir = Join-Path $env:APPDATA 'PyroDisplay'
$Conf = Join-Path $ConfDir 'config.json'
$TaskName = 'PyroDisplay'
$Startup = Join-Path ([Environment]::GetFolderPath('Startup')) 'PyroDisplay.lnk'
$AppLnk = Join-Path ([Environment]::GetFolderPath('Desktop')) 'PyroDisplay Screen.lnk'

function Stop-Server {
    Stop-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
        Where-Object { $_.CommandLine -like '*pyrodisplay-run.ps1*' -or $_.CommandLine -like '*pyrodisplay.py*' -or $_.CommandLine -like '*PyroDisplay*supervisor.py*' } |
        ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
}

if ($Uninstall) {
    Stop-Server
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
    Remove-Item $Startup -Force -ErrorAction SilentlyContinue
    Remove-Item $AppLnk -Force -ErrorAction SilentlyContinue
    Remove-Item -Recurse -Force $Base -ErrorAction SilentlyContinue
    Ok "PyroDisplay removed (your settings are kept in $ConfDir)"
    exit 0
}

if (-not (Test-Path (Join-Path $Repo 'server\pyrodisplay.py'))) { Fail 'run this from a PyroDisplay folder (server\ not found)' }

# --- Python ------------------------------------------------------------------
$Py = $null
try { $Py = (& py -3 -c "import sys;print(sys.executable)" 2>$null) } catch { $Py = $null }
if (-not $Py -or $LASTEXITCODE -ne 0) {
    try { $Py = (& python -c "import sys;print(sys.executable)" 2>$null) } catch { $Py = $null }
}
if (-not $Py -or -not (Test-Path "$Py")) { Fail 'Python 3.8 or newer is required. Install it with: winget install Python.Python.3.12' }
$Py = "$Py".Trim()
& $Py -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)"
if ($LASTEXITCODE -ne 0) { Fail 'Python 3.8 or newer is required' }
Ok "Python found: $Py"

# --- program files -----------------------------------------------------------
Stop-Server
New-Item -ItemType Directory -Force -Path $Base, $ConfDir | Out-Null
foreach ($suffix in 'app', 'app.prev', 'app.pending', 'app.new', 'app.bad') {
    Remove-Item -Recurse -Force (Join-Path $Base $suffix) -ErrorAction SilentlyContinue
}
Copy-Item -Recurse (Join-Path $Repo 'server') (Join-Path $Base 'app')
Get-ChildItem (Join-Path $Base 'app') -Recurse -Directory -Filter '__pycache__' | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue
Copy-Item (Join-Path $Repo 'windows\pyrodisplay-run.ps1') (Join-Path $Base 'pyrodisplay-run.ps1') -Force
Copy-Item (Join-Path $Repo 'desktop\runtime\supervisor.py') (Join-Path $Base 'supervisor.py') -Force
[System.IO.File]::WriteAllText((Join-Path $Base 'python.txt'), $Py, (New-Object System.Text.UTF8Encoding $false))
Ok "Program installed to $Base"

# --- config ------------------------------------------------------------------
if (-not (Test-Path $Conf)) {
    Copy-Item (Join-Path $Repo 'config.example.json') $Conf
    Say ''
    Say 'Steam Web API key (free): https://steamcommunity.com/dev/apikey'
    Say 'Needed for achievements, total play time and the last played game.'
    $apiKey = Read-Host 'API key (Enter to skip)'
    Say 'SteamGridDB key (optional, art for non-Steam games): https://www.steamgriddb.com/profile/preferences/api'
    $sgdbKey = Read-Host 'SteamGridDB key (Enter to skip)'
    $env:PD_API = "$apiKey".Trim(); $env:PD_SGDB = "$sgdbKey".Trim(); $env:PD_CONF = $Conf
    & $Py -c "import json,os; p=os.environ['PD_CONF']; c=json.load(open(p, encoding='utf-8-sig')); a=os.environ['PD_API']; g=os.environ['PD_SGDB']; c.update({'steam_api_key': a} if a else {}); c.update({'steamgriddb_key': g} if g else {}); c['boot_title']='GAMING PC'; json.dump(c, open(p,'w',encoding='utf-8'), indent=2)"
    Remove-Item Env:PD_API, Env:PD_SGDB, Env:PD_CONF -ErrorAction SilentlyContinue
    Ok "Config written to $Conf"
} else {
    Ok "Keeping existing config $Conf"
}
$Port = & $Py -c "import json;print(json.load(open(r'$Conf', encoding='utf-8-sig')).get('port', 8765))"
$Port = "$Port".Trim()

# --- start at logon ----------------------------------------------------------
# pythonw.exe has no console at all, so there is no window to see or close by accident. The supervisor keeps the
# server running, restarts it if it exits and rolls back a bad update.
$Pw = Join-Path (Split-Path -Parent $Py) 'pythonw.exe'
if (Test-Path $Pw) {
    $runExe = $Pw
    $psArgs = "`"$(Join-Path $Base 'supervisor.py')`" --base `"$Base`" --python `"$Py`""
} else {
    $runScript = Join-Path $Base 'pyrodisplay-run.ps1'
    $runExe = 'powershell.exe'
    $psArgs = "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$runScript`""
}
$started = $false
try {
    $action = New-ScheduledTaskAction -Execute $runExe -Argument $psArgs
    $trigger = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME
    $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -StartWhenAvailable `
        -RestartCount 999 -RestartInterval (New-TimeSpan -Minutes 1) -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
    Start-ScheduledTask -TaskName $TaskName
    $started = $true
    Ok 'Scheduled task created: PyroDisplay starts when you log in'
} catch {
    Say "[WARN] Could not create the scheduled task ($($_.Exception.Message)); using the Startup folder instead."
}
if (-not $started) {
    $shell = New-Object -ComObject WScript.Shell
    $lnk = $shell.CreateShortcut($Startup)
    $lnk.TargetPath = $runExe
    $lnk.Arguments = $psArgs
    $lnk.WindowStyle = 7
    $lnk.Save()
    Start-Process -FilePath $runExe -ArgumentList $psArgs -WindowStyle Hidden
    Ok 'Startup shortcut created'
}

# --- desktop shortcut that opens the display as a borderless app window ---------
try {
    $edge = @("${env:ProgramFiles(x86)}\Microsoft\Edge\Application\msedge.exe", "$env:ProgramFiles\Microsoft\Edge\Application\msedge.exe",
              "$env:ProgramFiles\Google\Chrome\Application\chrome.exe", "${env:ProgramFiles(x86)}\Google\Chrome\Application\chrome.exe") |
            Where-Object { Test-Path $_ } | Select-Object -First 1
    if ($edge) {
        $sh = New-Object -ComObject WScript.Shell
        $l = $sh.CreateShortcut($AppLnk)
        $l.TargetPath = $edge
        $l.Arguments = "--app=http://localhost:$Port/ --start-fullscreen"
        $l.Save()
        Ok 'Desktop shortcut "PyroDisplay Screen" created (borderless window, F11 or Esc to leave full screen)'
    }
} catch { Say "[WARN] Could not create the desktop shortcut: $($_.Exception.Message)" }

# --- firewall ----------------------------------------------------------------
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($isAdmin) {
    Remove-NetFirewallRule -DisplayName 'PyroDisplay' -ErrorAction SilentlyContinue
    New-NetFirewallRule -DisplayName 'PyroDisplay' -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Private | Out-Null
    Ok "Firewall: port $Port opened on private networks"
} else {
    Say ''
    Say "Other devices need port $Port open. Either click Allow when Windows asks about Python,"
    Say 'or run this once in an Administrator PowerShell:'
    Say "  New-NetFirewallRule -DisplayName PyroDisplay -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Private"
}

$ip = $null
try { $ip = (Get-NetIPConfiguration | Where-Object { $_.IPv4DefaultGateway -ne $null -and $_.NetAdapter.Status -eq 'Up' } | Select-Object -First 1).IPv4Address.IPAddress } catch { $ip = $null }
if (-not $ip) { $ip = '<this-pc-ip>' }
Say ''
Ok "Done. Display address: http://${ip}:$Port"
Say "    Settings page:  http://${ip}:$Port/settings"
Say '    Temps: open MSI Afterburner and leave it running (hardware monitor must be enabled).'
Say '    Tip: give this PC a DHCP reservation so the address never changes.'
