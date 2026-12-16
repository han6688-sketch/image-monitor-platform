#Requires -Version 5.1
<#
  在【新图片机】上运行：把 NAS 环境包里的 ComfyUI 核心、Python 依赖、模型和插件装进本机

  只往 ComfyUI 目录和 python 环境里放/升级文件，不动用户数据、不重启 ComfyUI。
  装完必须重启一次 ComfyUI 才会认新核心和新插件。

  用法：
    双击「③ 在新机上导入环境.bat」
    或 powershell -ExecutionPolicy Bypass -File 导入环境.ps1 -ComfyRoot "D:\comfyui\ComfyUI-aki-v1.6"
#>
[CmdletBinding()]
param(
    [string]$ComfyRoot = '',
    [string]$Src = ''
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

function Read-VersionFile($file) {
    if (-not (Test-Path -LiteralPath $file)) { return '' }
    $m = [regex]::Match((Get-Content -LiteralPath $file -Raw -Encoding UTF8), '__version__\s*=\s*["'']([^"'']+)["'']')
    if ($m.Success) { return $m.Groups[1].Value.Trim() }
    return ''
}

function Test-OlderVersion($local, $target) {
    if (-not $local) { return $true }
    if (-not $target) { return $false }
    try { return ([version]$local -lt [version]$target) } catch { return ($local -ne $target) }
}

Say '============================================================'
Say ('  导入图片机环境   计算机 ' + $env:COMPUTERNAME + '   ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
Say '============================================================'

# ---------- 1 ComfyUI ----------
Say ''
Say '=== 1/5 定位本机 ComfyUI 与 Python ==='
if (-not $ComfyRoot) { $ComfyRoot = Find-ComfyRoot }
if (-not $ComfyRoot -or -not (Test-Path (Join-Path $ComfyRoot 'ComfyUI\main.py'))) {
    Bad '没找到 ComfyUI 目录（应含 ComfyUI\main.py）'
    Say '  先启动一次 ComfyUI，然后重跑；或者指定路径：'
    Say '    powershell -ExecutionPolicy Bypass -File 导入环境.ps1 -ComfyRoot "D:\comfyui\ComfyUI-aki-v1.6"'
    Read-Host '按回车退出'
    exit 1
}
$Comfy = Join-Path $ComfyRoot 'ComfyUI'
Ok ('ComfyUI 根目录 = ' + $ComfyRoot)
$py = Find-Python $ComfyRoot
if (-not $py) {
    Bad '找不到 python（ComfyUI 的 python\python.exe 和 PATH 里都没有）'
    Read-Host '按回车退出'
    exit 1
}
Ok ('python = ' + $py)

# ---------- 2 源 ----------
Say ''
Say '=== 2/5 检查环境包 ==='
if (-not $Src) {
    $Src = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\_工具\图片机环境包'
}
$mf = Join-Path $Src 'manifest.json'
if (-not (Test-Path -LiteralPath $mf)) {
    Bad ('找不到环境包清单：' + $mf)
    Warn '先在【现有图片机】上双击「② 在图片机上导出环境.bat」'
    Read-Host '按回车退出'
    exit 2
}
$m = Get-Content -LiteralPath $mf -Raw -Encoding UTF8 | ConvertFrom-Json
Ok ('环境包来自 ' + $m.host + '（导出时间 ' + $m.exported_at + '，ComfyUI ' + $m.comfy_version + '）')
if ($m.fail -and $m.fail -gt 0) {
    Warn ('导出时有 ' + $m.fail + ' 项没成功，这边也会缺——导出前请先看那台机器的提示')
}
$fail = 0

# ---------- 3 核心升级 + Python 依赖 ----------
Say ''
Say '=== 3/5 升级 ComfyUI 核心与 Python 依赖 ==='
$coreSrc = Join-Path $Src 'ComfyUI-core'
$localVer = Read-VersionFile (Join-Path $Comfy 'comfyui_version.py')
$coreVer = ''
if ($m.core_version) { $coreVer = [string]$m.core_version }
if (-not $coreVer) { $coreVer = Read-VersionFile (Join-Path $coreSrc 'comfyui_version.py') }
$coreUpdated = $false
if (Test-Path -LiteralPath $coreSrc) {
    if (Test-OlderVersion $localVer $coreVer) {
        Say ('  升级 ComfyUI 核心：' + $(if ($localVer) { $localVer } else { '未知' }) + ' -> ' + $(if ($coreVer) { $coreVer } else { '环境包版本' }) + ' ...')
        & robocopy $coreSrc $Comfy /E /Z /NJH /NJS /NP /R:2 /W:3 /XD __pycache__ /XF *.pyc *.log *.bak *.bak_* | Out-Null
        $rc = $LASTEXITCODE
        if ($rc -ge 8) {
            Bad ('ComfyUI 核心升级失败，robocopy 返回 ' + $rc)
            $fail++
        } else {
            Ok ('ComfyUI 核心已升级到 ' + $coreVer + '（模型、custom_nodes、输出目录不受影响）')
            $coreUpdated = $true
        }
    } else {
        Ok ('本机 ComfyUI 核心 ' + $(if ($localVer) { $localVer } else { '未知' }) + ' 已不低于环境包 ' + $(if ($coreVer) { $coreVer } else { '版本' }) + '，保持不动')
    }
} else {
    Warn '环境包里没有 ComfyUI-core（旧版导出包）：跳过核心升级；若本机核心低于 0.42 请让图片机重跑 ②'
}

$wheelDir = Join-Path $Src 'wheelhouse'
if (Test-Path -LiteralPath $wheelDir) {
    $pkgMap = @(
        @{ Name = 'comfy-kitchen'; Glob = 'comfy_kitchen-*.whl' },
        @{ Name = 'comfy-aimdo';   Glob = 'comfy_aimdo-*.whl' },
        @{ Name = 'comfy-angle';   Glob = 'comfy_angle-*.whl' },
        @{ Name = 'blake3';        Glob = 'blake3-*.whl' },
        @{ Name = 'simpleeval';    Glob = 'simpleeval-*.whl' },
        @{ Name = 'PyOpenGL';      Glob = 'pyopengl-*.whl' },
        @{ Name = 'glfw';          Glob = 'glfw-*.whl' }
    )
    $want = @()
    foreach ($it in $pkgMap) {
        if (@(Get-ChildItem -LiteralPath $wheelDir -Filter $it.Glob -ErrorAction SilentlyContinue).Count -gt 0) { $want += $it.Name }
    }
    if ($want.Count -gt 0) {
        Say ('  安装/升级 Python 依赖（离线 wheel）：' + ($want -join '、'))
        & $py -m pip install --no-index --find-links $wheelDir --upgrade --disable-pip-version-check --no-warn-script-location --no-input @want 2>&1 | ForEach-Object { Say ('    ' + $_) }
        if ($LASTEXITCODE -eq 0) { Ok 'Python 依赖已更新' }
        else {
            Bad 'Python 依赖安装失败：看上面报错；也可联网执行 python -m pip install -r ComfyUI\requirements.txt'
            $fail++
        }
    } else {
        Warn 'wheelhouse 里没有可安装的依赖包'
    }
} else {
    Warn '环境包里没有 wheelhouse：核心升级后若启动报缺 comfy_kitchen / comfy_aimdo，请让图片机重跑 ②'
}
try {
    & $py -c "import comfy_kitchen, comfy_aimdo" 2>$null
    if ($LASTEXITCODE -eq 0) { Ok 'comfy_kitchen / comfy_aimdo 可正常导入' }
    else { Warn 'comfy_kitchen / comfy_aimdo 暂时导入不了：重启后 ComfyUI 若起不来，请让图片机重跑 ② 重新导出依赖' }
} catch {}

# ---------- 4 模型 ----------
Say ''
Say '=== 4/5 放模型 ==='
# 新版 ComfyUI 用 diffusion_models / text_encoders，老版用 unet / clip
# SrcCands：环境包里的相对位置（导出时保留了 ComfyUI\ 这一层）
# DstCands：本机 ComfyUI 下的相对位置
$plans = @(
    @{ Name = '主模型 UNET'; File = 'moss_image_sft_int8_convrot.safetensors'
       SrcCands = @('ComfyUI\models\diffusion_models', 'ComfyUI\models\unet')
       DstCands = @('models\diffusion_models', 'models\unet') },
    @{ Name = '文本编码器'; File = 'qwen3.5_9b_int8_convrot.safetensors'
       SrcCands = @('ComfyUI\models\text_encoders', 'ComfyUI\models\clip')
       DstCands = @('models\text_encoders', 'models\clip') },
    @{ Name = 'VAE'; File = 'flux2-vae_small.safetensors'
       SrcCands = @('ComfyUI\models\vae')
       DstCands = @('models\vae') }
)
foreach ($p in $plans) {
    $srcFile = $null
    foreach ($c in $p.SrcCands) {
        $try = Join-Path (Join-Path $Src $c) $p.File
        if (Test-Path -LiteralPath $try) { $srcFile = $try; break }
    }
    # 源里也可能落在别的目录，兜底全找一遍
    if (-not $srcFile) {
        $srcFile = @(Get-ChildItem -LiteralPath $Src -Recurse -File -Filter $p.File -ErrorAction SilentlyContinue |
                     Select-Object -First 1).FullName
    }
    if (-not $srcFile -or -not (Test-Path -LiteralPath $srcFile)) {
        Bad ($p.Name + ' 环境包里没有 ' + $p.File + '，先去图片机重新导出')
        $fail++
        continue
    }
    $dstRel = $null
    foreach ($c in $p.DstCands) {
        if (Test-Path (Join-Path $Comfy $c)) { $dstRel = $c; break }
    }
    if (-not $dstRel) { $dstRel = $p.DstCands[0] }
    $dstDir = Join-Path $Comfy $dstRel
    New-Item -ItemType Directory -Path $dstDir -Force | Out-Null
    $dstFile = Join-Path $dstDir $p.File

    if ((Test-Path -LiteralPath $dstFile) -and
        ((Get-Item -LiteralPath $dstFile).Length -eq (Get-Item -LiteralPath $srcFile).Length)) {
        Ok ($p.Name + ' 已存在且大小一致，跳过')
        continue
    }
    $gb = [math]::Round((Get-Item -LiteralPath $srcFile).Length / 1GB, 2)
    Say ('  拷贝 ' + $p.Name + '（' + $gb + ' GB）到 ' + $dstRel + ' ...')
    & robocopy (Split-Path $srcFile -Parent) $dstDir (Split-Path $srcFile -Leaf) /Z /NJH /NJS /NP /R:2 /W:3 | Out-Null
    if ($LASTEXITCODE -ge 8) { Bad ($p.Name + ' 拷贝失败，robocopy 返回 ' + $LASTEXITCODE); $fail++ }
    else { Ok ($p.Name + ' 已放好') }
}

# ---------- 5 插件 ----------
Say ''
Say '=== 5/5 放插件 ==='
$cnDst = Join-Path $Comfy 'custom_nodes'
New-Item -ItemType Directory -Path $cnDst -Force | Out-Null
$cnSrc = Join-Path $Src 'ComfyUI\custom_nodes'
if (-not (Test-Path -LiteralPath $cnSrc)) {
    Bad '环境包里没有 custom_nodes，先回图片机重新导出'
    $fail++
} else {
    $entries = @(Get-ChildItem -LiteralPath $cnSrc -Force -ErrorAction SilentlyContinue |
                 Where-Object { $_.Name -notmatch '^(\.|__pycache__$)' })
    $nDir = 0
    $nFile = 0
    foreach ($e in $entries) {
        $to = Join-Path $cnDst $e.Name
        if ($e -is [System.IO.DirectoryInfo]) {
            $nDir++
            if (Test-Path -LiteralPath $to) { Warn ('本机已有插件目录 ' + $e.Name + '，做增量覆盖（原文件不删）') }
            Say ('  拷贝插件目录 ' + $e.Name + ' ...')
            & robocopy $e.FullName $to /E /Z /NJH /NJS /NP /R:2 /W:3 /XD .git __pycache__ /XF *.pyc | Out-Null
            if ($LASTEXITCODE -ge 8) { Bad ('插件 ' + $e.Name + ' 拷贝失败，robocopy 返回 ' + $LASTEXITCODE); $fail++ }
            else { Ok ('插件目录 ' + $e.Name + ' 已放好') }
        } elseif ($e.Extension -eq '.py') {
            $nFile++
            if ((Test-Path -LiteralPath $to) -and ((Get-Item -LiteralPath $to).Length -eq $e.Length)) {
                Ok ('单文件插件 ' + $e.Name + ' 已存在且大小一致，跳过')
                continue
            }
            Copy-Item -LiteralPath $e.FullName -Destination $to -Force
            Ok ('单文件插件 ' + $e.Name + ' 已放好（直接放进 custom_nodes，' + [math]::Round($e.Length / 1KB, 1) + ' KB）')
        }
    }
    if ($nFile -lt 2) {
        Warn ('环境包里单文件插件只有 ' + $nFile + ' 个（应为 2 个：save_image_custom.py + image_save_by_name.py）——回图片机重跑 ② 再导入')
    }
    Say ('  插件合计：目录 ' + $nDir + ' 个，单文件 ' + $nFile + ' 个') 'DarkGray'
}

Say ''
Say '============================================================'
if ($fail -eq 0) {
    Say '  导入完成。' 'Green'
} else {
    Say ('  有 ' + $fail + ' 项没成功，请看上面的 [失败] 行。') 'Yellow'
}
Say '  重要：必须重启一次 ComfyUI（新核心和新插件都要重新加载）！' 'Yellow'
try {
    $runningVer = ''
    $isUp = $false
    try {
        $stats = Invoke-RestMethod -Uri 'http://127.0.0.1:8188/system_stats' -TimeoutSec 3
        $isUp = $true
        $runningVer = [string]$stats.system.comfyui_version
    } catch {}
    if ($isUp) {
        Warn ('检测到 ComfyUI 正在运行（当前进程版本 ' + $(if ($runningVer) { $runningVer } else { '未知' }) + '）：请关闭后重新启动它，再跑 ① 检测。')
    } else {
        Say '  ComfyUI 当前没在运行：先启动它，再跑 ① 检测。'
    }
} catch {}
Say '  重启后双击「① 检测这台机器.bat」，全绿就可以装接单程序了。'
Say '============================================================'
try {
    $diag = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断'
    if (Test-Path $diag) {
        $lp = Join-Path $diag ($env:COMPUTERNAME + '-导入图片环境-' + (Get-Date -Format 'MMdd-HHmm') + '.log')
        [System.IO.File]::WriteAllLines($lp, $Log, (New-Object System.Text.UTF8Encoding($false)))
        Say ('  过程记录：' + $lp) 'DarkGray'
    }
} catch {}
Read-Host '按回车退出'
