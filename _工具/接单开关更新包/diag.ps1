$ErrorActionPreference = 'Continue'
$hostName = $env:COMPUTERNAME
$ts = Get-Date -Format 'yyyyMMdd-HHmmss'
$nas = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断'
$out = Join-Path $nas "诊断-$hostName-$ts.log"
$L = @()
$L += "诊断时间: " + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss')
$L += "机器: $hostName   用户: $env:USERNAME"
$L += ""
$L += "=== ComfyUI 8188 /system_stats ==="
try {
  $r = Invoke-WebRequest -Uri 'http://127.0.0.1:8188/system_stats' -TimeoutSec 6 -UseBasicParsing
  $L += "HTTP " + $r.StatusCode + "  内容: " + $r.Content.Substring(0,[Math]::Min(160,$r.Content.Length))
} catch { $L += "连不上: " + $_.Exception.Message }
$L += ""
$L += "=== 接单程序进程 ==="
$p = Get-CimInstance Win32_Process -Filter "Name LIKE 'python%'" | Where-Object { $_.CommandLine -like '*img_local_worker*' -or $_.CommandLine -like '*comfy_video_worker*' }
if ($p) { $p | ForEach-Object { $L += "PID " + $_.ProcessId + "  " + $_.Name + "  启动 " + $_.CreationDate + "  " + $_.CommandLine } } else { $L += "没找到接单程序进程" }
$L += ""
$L += "=== 下班标记 ==="
$L += "D:\comfy-worker\state\STOP_AFTER_TASK 存在: " + (Test-Path 'D:\comfy-worker\state\STOP_AFTER_TASK')
$L += ""
$L += "=== img_local_worker.log 最后 60 行 ==="
$lp = 'D:\comfy-worker\logs\img_local_worker.log'
if (Test-Path $lp) { $L += (Get-Content $lp -Tail 60) } else { $L += "日志不存在: " + $lp }
$L | Out-File -FilePath $out -Encoding utf8
Write-Host "诊断结果已写到: $out"
