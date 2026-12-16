#Requires -Version 5.1
<#
  在【新图片机】上运行：体检这台机器能不能跑 MOSS 出图

  只读，不装任何东西。
  会看：ComfyUI 在不在、版本够不够、显存、工作流节点齐不齐、3 个模型在不在、NAS 通不通。

  用法：
    双击「① 检测这台机器.bat」
#>
[CmdletBinding()]
param(
    [string]$ComfyRoot = ''
)

$ErrorActionPreference = 'Stop'
$Log = New-Object System.Collections.ArrayList

function Say($t = '', $c = 'Gray') { Write-Host $t -ForegroundColor $c; [void]$Log.Add([string]$t) }
function Ok($t) { Say ('  [OK]   ' + $t) 'Green' }
function Warn($t) { Say ('  [注意] ' + $t) 'Yellow' }
function Bad($t) { Say ('  [失败] ' + $t) 'Red' }

function Find-ComfyRoot {
    try {
        $procs = @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue |
                   Where-Object { $_.Name -match '^python' -and $_.CommandLine -and $_.CommandLine -match 'main\.py' })
        $listen = @(Get-NetTCPConnection -LocalPort 8188 -State Listen -ErrorAction SilentlyContinue)
        $owner = 0
        if ($listen.Count -gt 0) { $owner = $listen[0].OwningProcess }
        foreach ($p in ($procs | Where-Object { $_.ProcessId -eq $owner }) + $procs) {
            $m = [regex]::Match([string]$p.CommandLine, '(?i)([A-Za-z]:\\[^"\s]*)\\ComfyUI\\main\.py')
            if ($m.Success -and (Test-Path (Join-Path $m.Groups[1].Value 'ComfyUI\main.py'))) {
                return $m.Groups[1].Value
            }
        }
    } catch {}
    foreach ($d in 'C', 'D', 'E', 'F') {
        foreach ($n in 'cmofyui\ComfyUI-aki-v1.6', 'comfyui\ComfyUI-aki-v1.6', 'ComfyUI-aki-v1.6', 'comfyui') {
            $c = Join-Path ($d + ':\') $n
            if (Test-Path (Join-Path $c 'ComfyUI\main.py')) { return $c }
        }
    }
    return $null
}

function Find-Python($root) {
    foreach ($p in (Join-Path $root 'python\python.exe'),
                    (Join-Path $root '.venv\Scripts\python.exe')) {
        if (Test-Path $p) { return $p }
    }
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    return $null
}

Say '============================================================'
Say ('  图片机体检   计算机 ' + $env:COMPUTERNAME + '   ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
Say '============================================================'

Say ''
Say '=== 1/3 定位 ComfyUI 与 Python ==='
if (-not $ComfyRoot) { $ComfyRoot = Find-ComfyRoot }
if (-not $ComfyRoot) {
    Bad '没找到 ComfyUI 目录（应含 ComfyUI\main.py）'
    Say '  请先手动启动一次 ComfyUI，再重跑本检测；或指定路径：'
    Say '    powershell -ExecutionPolicy Bypass -File 检测.ps1 -ComfyRoot "D:\comfyui\ComfyUI-aki-v1.6"'
    Read-Host '按回车退出'
    exit 1
}
Ok ('ComfyUI 根目录 = ' + $ComfyRoot)
$py = Find-Python $ComfyRoot
if (-not $py) {
    Bad '找不到 python（ComfyUI 的 python\python.exe 和 PATH 里都没有）'
    Read-Host '按回车退出'
    exit 1
}
Ok ('python = ' + $py)

Say ''
Say '=== 2/3 检查版本 / 节点 / 模型 / NAS ==='
Say '  正在读 ComfyUI 的节点定义（大机要 10~30 秒，请稍等）...'
$script = Join-Path $PSScriptRoot 'files\check_image_env.py'
$report = Join-Path $env:TEMP ('img_env_' + $env:COMPUTERNAME + '.txt')
if (-not (Test-Path $script)) {
    Bad ('包里缺 files\check_image_env.py，解压不完整')
    Read-Host '按回车退出'
    exit 1
}
& $py $script --report $report --comfy-root $ComfyRoot 2>&1 | Out-Null
$code = $LASTEXITCODE
if (Test-Path $report) {
    Get-Content $report -Encoding UTF8 | ForEach-Object {
        if ($_ -eq '') { Say '' } else { Say ('  ' + $_) }
    }
} else {
    Bad '没生成检测报告，python 可能跑不起来'
}

Say ''
Say '=== 3/3 结论 ==='
if ($code -eq 0) {
    Say '  这台机器环境齐全，可以装接单程序了：双击「④ 安装接单程序.bat」' 'Green'
} else {
    Say '  上面标 [失败] 的就是缺的东西。' 'Yellow'
    Say '  · 缺节点 / ComfyUI 核心版本太旧（ModelAttentionBackend、SpectrumMOSSImageAdaptive 等）：'
    Say '    回 NAS 接入包重新双击「③ 在新机上导入环境.bat」（新版会连同 ComfyUI 核心一起升级），'
    Say '    装完【必须重启 ComfyUI】，再跑一次 ① 检测。'
    Say '  · 提示「磁盘已是新版、当前运行的是旧版」：说明只是还没重启 ComfyUI，重启后再跑 ①。'
    Say '  · 缺模型：回【现有图片机】双击「② 在图片机上导出环境.bat」，再回这台机器双击 ③。'
    Say '  · 生图库打不开：在资源管理器地址栏粘贴提示里的路径确认能进；'
    Say '    进不去就让管理员给这台机器登录的账号授予共享权限。'
}
Say ('  过程记录：' + $report) 'DarkGray'
Say '============================================================'
try {
    $diag = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断'
    if (Test-Path $diag) {
        $lp = Join-Path $diag ($env:COMPUTERNAME + '-图片机体检-' + (Get-Date -Format 'MMdd-HHmm') + '.log')
        [System.IO.File]::WriteAllLines($lp, $Log, (New-Object System.Text.UTF8Encoding($false)))
    }
} catch {}
Read-Host '按回车退出'
if ($code -eq 0) { exit 0 } else { exit 2 }
