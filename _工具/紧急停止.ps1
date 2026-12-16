param([switch]$KillComfy)

$ErrorActionPreference = "SilentlyContinue"

Write-Host "[1/4] 禁用相关计划任务（防止被自动拉起）..."
$names = @("ComfyImageWorker","ComfyImageServer","ComfyImageWatchdog","ComfyVideoWorker","ComfyUIServer","ComfyWatchdog")
$any = $false
foreach ($n in $names) {
    $t = Get-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
    if ($t) {
        Stop-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue
        Disable-ScheduledTask -TaskName $n -ErrorAction SilentlyContinue | Out-Null
        Write-Host ("      已停止并禁用  " + $n)
        $any = $true
    }
}
if (-not $any) { Write-Host "      没有找到这些计划任务（可能未注册）" }
Write-Host ""

Write-Host "[2/4] 结束正在抢单的进程..."
$killed = 0
Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match '^(python|pythonw)\.exe$' -and (
        $_.CommandLine -like '*image_pipeline.py*' -or
        $_.CommandLine -like '*comfy_video_worker.py*' -or
        $_.CommandLine -like '*comfy_watchdog.py*' -or
        $_.CommandLine -like '*img_local_worker.py*')
} | ForEach-Object {
    $c = $_.CommandLine
    if ($c.Length -gt 90) { $c = $c.Substring(0, 90) }
    Write-Host ("      结束 PID " + $_.ProcessId + "  " + $c)
    Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
    $script:killed = $script:killed + 1
}
if ($killed -eq 0) { Write-Host "      没有找到匹配的进程" }
Write-Host ""

Write-Host "[3/4] 复查残留..."
Start-Sleep -Seconds 2
$left = @(Get-CimInstance Win32_Process | Where-Object {
    $_.Name -match '^(python|pythonw)\.exe$' -and (
        $_.CommandLine -like '*image_pipeline.py*' -or
        $_.CommandLine -like '*comfy_video_worker.py*' -or
        $_.CommandLine -like '*comfy_watchdog.py*')
})
if ($left.Count -gt 0) {
    Write-Host ("      还有 " + $left.Count + " 个没杀掉，请用任务管理器结束 pythonw.exe")
    foreach ($p in $left) {
        $c = $p.CommandLine
        if ($c.Length -gt 90) { $c = $c.Substring(0, 90) }
        Write-Host ("        PID " + $p.ProcessId + "  " + $c)
    }
} else {
    Write-Host "      干净了，没有接单进程在跑"
}
Write-Host ""

Write-Host "[4/4] ComfyUI..."
if ($KillComfy) {
    $conn = Get-NetTCPConnection -LocalPort 8188 -State Listen -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($conn) {
        Stop-Process -Id $conn.OwningProcess -Force -ErrorAction SilentlyContinue
        Write-Host ("      已关闭 ComfyUI，PID " + $conn.OwningProcess)
    } else {
        Write-Host "      8188 上没有进程，可能已经关了"
    }
} else {
    Write-Host "      保留 ComfyUI 运行（已无接单程序，不会再领任务）"
}
Write-Host ""
Write-Host "=================================================="
Write-Host "  完成。计划任务已禁用，重启电脑也不会自动接单。"
Write-Host "=================================================="
