# Starts the PyroDisplay server and restarts it if it exits (also how auto-updates take effect).
# If a freshly auto-updated build keeps failing to start, roll back to the previous build.
$Base = if ($env:PYRODISPLAY_DATA_DIR) { $env:PYRODISPLAY_DATA_DIR } else { Join-Path $env:LOCALAPPDATA 'PyroDisplay' }
$App = Join-Path $Base 'app'
$Pending = "${App}.pending"
$Log = Join-Path $Base 'pyrodisplay.log'
$Py = (Get-Content (Join-Path $Base 'python.txt') -ErrorAction Stop | Select-Object -First 1).Trim()
$env:PYRODISPLAY_SUPERVISED = '1'
Set-Location $Base

while ($true) {
    if (Test-Path $Pending) {
        $n = 0
        try { $n = [int](Get-Content $Pending -ErrorAction Stop | Select-Object -First 1) } catch { $n = 0 }
        $n++
        Set-Content -Path $Pending -Value $n
        if ($n -gt 3 -and (Test-Path "${App}.prev")) {
            "pyrodisplay: new build failed to start $($n - 1) times, rolling back" | Add-Content $Log
            Remove-Item -Recurse -Force "${App}.bad" -ErrorAction SilentlyContinue
            Move-Item $App "${App}.bad"
            Move-Item "${App}.prev" $App
            Remove-Item -Force $Pending -ErrorAction SilentlyContinue
        }
    }
    if ((Test-Path $Log) -and ((Get-Item $Log).Length -gt 2MB)) { Remove-Item $Log -Force -ErrorAction SilentlyContinue }
    & $Py -u (Join-Path $App 'pyrodisplay.py') 2>&1 | Out-File -FilePath $Log -Append -Encoding utf8
    Start-Sleep -Seconds 3
}
