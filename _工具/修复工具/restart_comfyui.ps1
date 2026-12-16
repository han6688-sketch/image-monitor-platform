$ErrorActionPreference = 'SilentlyContinue'

function Say($t) { Write-Host $t }

Say '============================================================'
Say ('  Restart ComfyUI to load newly imported nodes   ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
Say '  Computer: ' + $env:COMPUTERNAME
Say '============================================================'

# --- 1. stop the process listening on 8188 ---
$conns = @(Get-NetTCPConnection -LocalPort 8188 -State Listen)
$pids = @($conns | ForEach-Object { $_.OwningProcess } | Sort-Object -Unique)
if ($pids.Count -eq 0) {
    Say ''
    Say '[INFO] Port 8188 is not listening. ComfyUI looks stopped already.'
} else {
    foreach ($p in $pids) {
        $proc = Get-Process -Id $p -ErrorAction SilentlyContinue
        if ($proc) {
            Say ('  Stopping PID ' + $p + ' (' + $proc.ProcessName + ') ...')
            Stop-Process -Id $p -Force
        }
    }
}

# --- 2. wait for the port to be released ---
Start-Sleep -Seconds 4

# --- 3. relaunch via start_comfyui.py --force ---
$pyw = Join-Path $PSScriptRoot '.venv\Scripts\pythonw.exe'
if (-not (Test-Path $pyw)) { $pyw = Join-Path $PSScriptRoot '.venv\Scripts\python.exe' }
if (-not (Test-Path $pyw)) { $pyw = 'pythonw' }
$starter = Join-Path $PSScriptRoot 'start_comfyui.py'
if (-not (Test-Path $starter)) {
    Say '[FAIL] start_comfyui.py not found next to this script.'
    exit 1
}
Say ''
Say '  Launching ComfyUI (force) ...'
Start-Process -FilePath $pyw -ArgumentList @('"' + $starter + '"', '--force') -WorkingDirectory $PSScriptRoot -WindowStyle Hidden

# --- 4. wait for 8188 to come back ---
Say '  Waiting for port 8188 (up to 180s) ...'
$ready = $false
for ($i = 0; $i -lt 180; $i++) {
    Start-Sleep -Seconds 1
    if (@(Get-NetTCPConnection -LocalPort 8188 -State Listen).Count -gt 0) { $ready = $true; break }
}
Say ''
if ($ready) {
    Say ('[OK] ComfyUI is back in ' + $i + 's. New plugin nodes are now loaded.')
    Say '     Please run the env checker (check ①) and confirm SpectrumMOSSImageAdaptive / SaveImagesByName are present.'
} else {
    Say '[FAIL] Port 8188 did not come back in 180s. Check comfyui_autostart.log.'
}
Say '============================================================'
