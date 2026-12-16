$ErrorActionPreference = "Continue"
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $isAdmin) {
    Start-Process -FilePath "powershell.exe" -Verb RunAs -ArgumentList @("-NoProfile", "-ExecutionPolicy", "Bypass", "-File", "`"$PSCommandPath`"")
    exit
}
Write-Host "`n=== 停止图片出图 ===" -ForegroundColor Cyan
$ps = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
    $_.CommandLine -and $_.CommandLine -like "*img_local_worker.py*"
})
if ($ps.Count -eq 0) { Write-Host "  没有在跑" -ForegroundColor Yellow }
foreach ($p in $ps) {
    try { Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop; Write-Host ("  已结束 PID " + $p.ProcessId) -ForegroundColor Green }
    catch { Write-Host ("  结束 PID " + $p.ProcessId + " 失败：" + $_.Exception.Message) -ForegroundColor Red }
}
Start-Sleep -Seconds 1
$left = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object { $_.CommandLine -and $_.CommandLine -like "*img_local_worker.py*" })
Write-Host ("  剩余进程：" + $left.Count)
Read-Host "按回车退出" | Out-Null
