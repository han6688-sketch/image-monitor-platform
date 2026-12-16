param(
    [string]$Tgt = "",
    [int]$WaitMinutes = 15,
    [switch]$NoRestart,
    [switch]$SkipCheck
)

$ErrorActionPreference = "Continue"
$Root = $PSScriptRoot
$Pkg = Join-Path $Root "files"
$Log = New-Object System.Collections.ArrayList

function Say($t = "", $c = "Gray") {
    $s = [string]$t
    if ($s.Length -eq 0) { $s = " " }
    Write-Host $s -ForegroundColor $c
    [void]$Log.Add([string]$t)
}
function Ok($t) { Say ("  [OK]   " + $t) "Green" }
function Warn($t) { Say ("  [注意] " + $t) "Yellow" }
function Bad($t) { Say ("  [失败] " + $t) "Red" }
function Step($t) { Say ""; Say ("=== " + $t + " ===") "Cyan" }

function Valid($p) {
    return ($p -and (Test-Path (Join-Path $p "img_config.json")) -and (Test-Path (Join-Path $p "api_workflows")))
}
function Get-Workers {
    return @(Get-CimInstance Win32_Process -ErrorAction SilentlyContinue | Where-Object {
            $_.CommandLine -and $_.CommandLine -like "*img_local_worker.py*" })
}

function Main {
    Say ""
    Say "  图片工作流更新：把竖版 / 横版换成新版本" "White"
    Say "  只动 api_workflows 两个 json 和 img_config 的种子节点，别的文件不碰。" "DarkGray"

    if (-not (Test-Path $Pkg)) {
        Bad "找不到 files 文件夹。请把整个压缩包解压后再运行，不要在压缩包里双击。"
        return 2
    }

    # ---------- 1. 工作目录 ----------
    Step "1/6 定位工作目录"
    if (-not $Tgt) {
        $cands = @()
        foreach ($p in @(Get-Workers)) {
            foreach ($m in [regex]::Matches([string]$p.CommandLine, '[A-Za-z]:\\[^"]*img_local_worker\.py')) {
                $cands += (Split-Path $m.Value -Parent)
            }
        }
        foreach ($c in @("D:\comfy-worker", "C:\comfy-worker", "E:\comfy-worker", "F:\comfy-worker")) { $cands += $c }
        foreach ($c in $cands) {
            if (Valid $c) { $script:Tgt = $c; break }
        }
    }
    if (-not (Valid $Tgt)) {
        Bad "没找到 comfy-worker 工作目录（需要同时有 img_config.json 和 api_workflows 文件夹）"
        Say "  可手工指定：powershell -ExecutionPolicy Bypass -File `"$PSCommandPath`" -Tgt D:\comfy-worker" "Yellow"
        return 2
    }
    Ok ("工作目录 = " + $Tgt)

    $cfgPath = Join-Path $Tgt "img_config.json"
    $comfyUrl = ""
    $imgInbox = ""
    try {
        $cfgs = Get-Content (Join-Path $Tgt "config.json") -Raw -Encoding UTF8 | ConvertFrom-Json
        $comfyUrl = [string]$cfgs.comfy.url
    } catch { }
    try {
        $icfg = Get-Content $cfgPath -Raw -Encoding UTF8 | ConvertFrom-Json
        $imgInbox = [string]$icfg.image.source.nas_dir
    } catch { }
    if (-not $comfyUrl) { $comfyUrl = "http://127.0.0.1:8188" }
    Say ("  ComfyUI = " + $comfyUrl)

    # ---------- 2. python ----------
    Step "2/6 找 python"
    $Py = Join-Path $Tgt ".venv\Scripts\python.exe"
    if (-not (Test-Path $Py)) { $Py = "python" }
    $Pyw = Join-Path $Tgt ".venv\Scripts\pythonw.exe"
    if (-not (Test-Path $Pyw)) { $Pyw = "pythonw" }
    Ok ("python = " + $Py)

    # ---------- 3. 校验 ----------
    Step "3/6 校验新工作流（这一步不改任何文件）"
    $rep = Join-Path $env:TEMP ("wf_check_" + (Get-Date -Format "HHmmss") + ".txt")
    if ($SkipCheck) {
        Warn "已按参数跳过校验（排障用），正式使用不要跳过"
    } else {
        & $Py (Join-Path $Pkg "wf_check.py") $Tgt $Pkg $rep 2>&1 | Out-Null
        $rc = $LASTEXITCODE
        if (Test-Path $rep) {
            foreach ($line in @(Get-Content $rep -Encoding UTF8)) {
                if ($line.Trim()) { Say $line "Gray" }
            }
        } else {
            Bad "校验脚本没产出报告，先确认 python 能正常跑"
        }
        if ($rc -ne 0) {
            Say ""
            Bad ("校验没通过（退出码 " + $rc + "），一个文件都没动。")
            Say "  把上面几行 [失败] 发我，我按缺的模型/节点处理。" "Yellow"
            return 1
        }
        Ok "校验通过"
    }

    # ---------- 4. 备份 ----------
    Step "4/6 备份现有文件"
    $bk = Join-Path $Tgt ("state\wf-backup-" + (Get-Date -Format "yyMMdd-HHmmss"))
    New-Item -ItemType Directory -Force -Path $bk | Out-Null
    $n = 0
    foreach ($f in @("api_workflows\moss_img_v_api.json", "api_workflows\moss_img_h_api.json", "img_config.json")) {
        $src = Join-Path $Tgt $f
        if (Test-Path $src) {
            Copy-Item $src (Join-Path $bk (Split-Path $f -Leaf)) -Force
            $n++
        }
    }
    Ok ("已备份 " + $n + " 个文件 -> " + $bk)

    # ---------- 5. 替换 ----------
    Step "5/6 替换工作流 + 改写种子节点"
    $bad = 0
    foreach ($f in @("moss_img_v_api.json", "moss_img_h_api.json")) {
        $src = Join-Path $Pkg ("api_workflows\" + $f)
        $dst = Join-Path $Tgt ("api_workflows\" + $f)
        try {
            Copy-Item $src $dst -Force -ErrorAction Stop
            $h1 = (Get-FileHash $src -Algorithm MD5).Hash
            $h2 = (Get-FileHash $dst -Algorithm MD5).Hash
            if ($h1 -eq $h2) { Ok ($f + " 已替换（MD5 一致）") }
            else { Bad ($f + " 复制后校验不一致"); $bad++ }
        } catch {
            Bad ($f + " 复制失败：" + $_.Exception.Message); $bad++
        }
    }

    $rep2 = Join-Path $env:TEMP ("wf_patch_" + (Get-Date -Format "HHmmss") + ".txt")
    & $Py (Join-Path $Pkg "patch_cfg.py") $Tgt $Pkg $rep2 2>&1 | Out-Null
    if (Test-Path $rep2) {
        foreach ($line in @(Get-Content $rep2 -Encoding UTF8)) {
            if ($line.Trim()) { Say ("  " + $line) "Gray" }
        }
    } else {
        Warn "配置改写脚本没产出报告"
    }

    if ($bad -gt 0) {
        Bad ("有文件没换成功，请把 " + $bk + " 里的备份手工拷回 api_workflows")
        return 3
    }

    # ---------- 6. 重启 ----------
    Step "6/6 重启图片进程（让种子节点配置生效）"
    if ($NoRestart) {
        Warn "已按参数跳过重启。工作流已生效；种子节点配置要等进程下次重启才用上。"
        return 0
    }

    $cur = @(Get-Workers)
    if ($cur.Count -eq 0) {
        Warn "图片进程当前没在跑，直接起一个"
        $c = Start-Worker "img_local_worker.py --limit 4 --interval 20" $Pyw $Tgt
        if ($c -gt 0) { Ok ("已启动，进程数 " + $c) } else { Bad "启动后没看到进程，看 logs\img_local_worker.log" }
        return 0
    }

    $argStr = "img_local_worker.py --limit 4 --interval 20"
    $m = [regex]::Match([string]$cur[0].CommandLine, 'img_local_worker\.py(.*)$')
    if ($m.Success -and $m.Groups[1].Value.Trim()) { $argStr = "img_local_worker.py" + $m.Groups[1].Value }
    Say ("  进程 " + (($cur | ForEach-Object { $_.ProcessId }) -join ",") + "  参数：" + $argStr)

    $deadline = (Get-Date).AddMinutes($WaitMinutes)
    $hit = $false
    $unknown = $false
    while ((Get-Date) -lt $deadline) {
        $idle = Test-Idle $comfyUrl $imgInbox
        if ($idle -eq $true) { $hit = $true; break }
        if ($null -eq $idle) { $unknown = $true; break }
        Say ("  " + (Get-Date -Format "HH:mm:ss") + "  还在出图，等这一单跑完…") "DarkGray"
        Start-Sleep -Seconds 10
    }

    if (-not $hit) {
        if ($unknown) { Warn "连不上 ComfyUI，判断不了是否空闲，这次不重启" }
        else { Warn ("等了 " + $WaitMinutes + " 分钟还在忙，这次不重启") }
        Say "  工作流已经换好，下一单就用新的；" "Yellow"
        Say "  但横版的随机种子要等进程重启才生效（这段时间同一提示词可能出同一张图）。" "Yellow"
        Say "  图片机空下来后再双击一次本文件即可（不会重复备份，也不会重复改配置）。" "Yellow"
        return 0
    }

    Say "  当前空闲，开始重启" "Gray"
    foreach ($p in @(Get-Workers)) {
        try {
            Stop-Process -Id $p.ProcessId -Force -ErrorAction Stop
            Say ("    已结束 PID " + $p.ProcessId) "DarkGray"
        } catch {
            Bad ("结束 PID " + $p.ProcessId + " 失败：" + $_.Exception.Message)
        }
    }
    Start-Sleep -Seconds 3
    if (@(Get-Workers).Count -gt 0) {
        Warn "还有残留进程，不再强杀。任务管理器里结束 pythonw 后重新双击本文件。"
        return 0
    }
    $c = Start-Worker $argStr $Pyw $Tgt
    if ($c -gt 0) {
        Ok ("已重启，进程数 " + $c)
        $wl = Join-Path $Tgt "logs\img_local_worker.log"
        if (Test-Path $wl) {
            foreach ($t in @(Get-Content $wl -Tail 6 -Encoding UTF8 -ErrorAction SilentlyContinue)) {
                Say ("    " + $t) "DarkGray"
            }
        }
    } else {
        Bad "重启后没看到进程，看 logs\img_local_worker.log"
        Say ("  手工启动：在 " + $Tgt + " 下执行 " + $Pyw + " img_local_worker.py") "Yellow"
    }
    return 0
}

function Test-Idle($url, $inbox) {
    try {
        $q = Invoke-RestMethod -Uri ($url.TrimEnd("/") + "/queue") -TimeoutSec 4
        if (@($q.queue_running).Count -gt 0 -or @($q.queue_pending).Count -gt 0) { return $false }
    } catch { return $null }
    if ($inbox -and (Test-Path $inbox)) {
        $wk = @(Get-ChildItem $inbox -Filter *.working -ErrorAction SilentlyContinue)
        if ($wk.Count -gt 0) { return $false }
    }
    return $true
}

function Start-Worker($argStr, $pyw, $dir) {
    Start-Process -FilePath $pyw -ArgumentList $argStr -WorkingDirectory $dir -WindowStyle Hidden
    Start-Sleep -Seconds 6
    return @(Get-Workers).Count
}

try { $Host.UI.RawUI.WindowTitle = "图片工作流更新" } catch {}
try { Set-Content -Path (Join-Path $env:TEMP "imgwf_started.flag") -Value "1" -Encoding ASCII } catch {}

$rc = Main

Say ""
Say "--------------------------------------------------" "DarkGray"
try {
    $diag = "\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断"
    if (Test-Path $diag) {
        $lf = Join-Path $diag ($env:COMPUTERNAME + "-图片工作流-" + (Get-Date -Format "MMdd-HHmm") + ".log")
        $Log | Out-File -FilePath $lf -Encoding UTF8
        Say ("过程记录：" + $lf) "DarkGray"
    }
} catch {}
Say "窗口会一直留着；有情况把上面文件名发我。" "DarkGray"
Read-Host "按回车关闭" | Out-Null
exit $rc
