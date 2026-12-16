#Requires -Version 5.1
<#
  在【现有的图片机】上运行：把 MOSS 出图需要的模型、插件、ComfyUI 核心和 Python 依赖打包到 NAS

  只读本机 ComfyUI 目录，往 NAS 的 _工具\图片机环境包\ 里写一份副本。
  不装东西、不改配置、不重启 ComfyUI，正在出图也能跑（只是会占点带宽）。

  用法：
    双击「② 在图片机上导出环境.bat」
    或 powershell -ExecutionPolicy Bypass -File 导出环境.ps1 -ComfyRoot "E:\comfyui\ComfyUI-aki-v1.6"
#>
[CmdletBinding()]
param(
    [string]$ComfyRoot = '',
    [string]$Dest = '',
    [switch]$DryRun
)

$ErrorActionPreference = 'Stop'
$Kit = $PSScriptRoot
$Log = New-Object System.Collections.ArrayList

function Say($t = '', $c = 'Gray') {
    Write-Host $t -ForegroundColor $c
    [void]$Log.Add([string]$t)
}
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

function Get-CoreVersionFile($path) {
    if (-not (Test-Path -LiteralPath $path)) { return '' }
    $m = [regex]::Match((Get-Content -LiteralPath $path -Raw -Encoding UTF8), '__version__\s*=\s*["'']([^"'']+)["'']')
    if ($m.Success) { return $m.Groups[1].Value.Trim() }
    return ''
}

function Get-RemoteVersion {
    try {
        $st = Invoke-RestMethod -Uri 'http://127.0.0.1:8188/system_stats' -TimeoutSec 5
        return [string]$st.system.comfyui_version
    } catch { return '' }
}

Say '============================================================'
Say ('  导出图片机环境   计算机 ' + $env:COMPUTERNAME + '   ' + (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'))
Say '============================================================'
if ($DryRun) { Warn '演练模式（-DryRun）：只算大小，不真的拷贝' }

# ---------- 1 ComfyUI 位置 ----------
Say ''
Say '=== 1/4 定位 ComfyUI ==='
if (-not $ComfyRoot) { $ComfyRoot = Find-ComfyRoot }
if (-not $ComfyRoot -or -not (Test-Path (Join-Path $ComfyRoot 'ComfyUI\main.py'))) {
    Bad '没找到 ComfyUI 目录（应含 ComfyUI\main.py）'
    Warn '先启动一次 ComfyUI，或这样指定路径：'
    Say '    powershell -ExecutionPolicy Bypass -File 导出环境.ps1 -ComfyRoot "E:\comfyui\ComfyUI-aki-v1.6"'
    Read-Host '按回车退出'
    exit 1
}
$Comfy = Join-Path $ComfyRoot 'ComfyUI'
Ok ('ComfyUI 根目录 = ' + $ComfyRoot)
$ver = Get-RemoteVersion
$coreVer = Get-CoreVersionFile (Join-Path $Comfy 'comfyui_version.py')
if ($ver) { Ok ('ComfyUI 版本 = ' + $ver) } else { Warn 'ComfyUI 没在 8188 响应（不影响导出）' }
if ($coreVer) { Ok ('磁盘核心版本 = ' + $coreVer) } else { Warn '读不到 ComfyUI\comfyui_version.py，核心版本未知' }
$py = Find-Python $ComfyRoot
if ($py) { Ok ('python = ' + $py) } else { Warn '找不到 ComfyUI 的 python（wheelhouse 可能无法补新依赖）' }

# ---------- 2 目标 ----------
Say ''
Say '=== 2/4 检查 NAS 目标 ==='
if (-not $Dest) {
    $Dest = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\_工具\图片机环境包'
}
$parent = Split-Path -Parent $Dest
if (-not (Test-Path $parent)) {
    Bad ('NAS 上找不到 _工具 目录：' + $parent)
    Warn '确认这台机器能打开 \\192.168.202.11\设计素材交付专用'
    Read-Host '按回车退出'
    exit 2
}
try {
    New-Item -ItemType Directory -Path $Dest -Force | Out-Null
    $probe = Join-Path $Dest ('write-test-' + $env:COMPUTERNAME + '.tmp')
    Set-Content -LiteralPath $probe -Value 'ok' -Encoding ASCII
    Remove-Item -LiteralPath $probe -Force
    Ok ('目标可写：' + $Dest)
} catch {
    Bad ('目标写不进去：' + $_.Exception.Message)
    Read-Host '按回车退出'
    exit 2
}

# ---------- 3 清单 ----------
Say ''
Say '=== 3/4 拷贝核心、模型与插件 ==='
$files = @(
    @{ Label = '主模型 UNET'; Rel = 'ComfyUI\models\diffusion_models\moss_image_sft_int8_convrot.safetensors' },
    @{ Label = '文本编码器'; Rel = 'ComfyUI\models\text_encoders\qwen3.5_9b_int8_convrot.safetensors' },
    @{ Label = 'VAE'; Rel = 'ComfyUI\models\vae\flux2-vae_small.safetensors' }
)
# 插件既可能是目录，也可能是单个 .py 文件（ComfyUI 两种都认）
$plugins = @(
    @{ Label = 'Spectrum-MOSS 节点';       Names = @('ComfyUI-Spectrum-MOSS'); Key = 'SpectrumMOSSImageAdaptive' },
    @{ Label = '存图节点 SaveImageFree';   Names = @('save_image_custom');     Key = 'SaveImageFree' },
    @{ Label = '存图节点 SaveImagesByName'; Names = @('image_save_by_name');  Key = 'SaveImagesByName' },
    @{ Label = 'rgthree 节点';             Names = @('rgthree-comfy');         Key = 'rgthree' },
    @{ Label = 'Easy-Use 节点';            Names = @('comfyui-easy-use');      Key = 'easy cleanGpuUsed' }
)

$manifest = @{ host = $env:COMPUTERNAME; comfy_root = $ComfyRoot; comfy_version = $ver;
    core_version = $coreVer; exported_at = (Get-Date -Format 'yyyy-MM-dd HH:mm:ss');
    files = @(); dirs = @(); wheelhouse = @() }
$fail = 0
$totalMB = 0

foreach ($f in $files) {
    $src = Join-Path $ComfyRoot $f.Rel
    if (-not (Test-Path -LiteralPath $src)) {
        Bad ($f.Label + ' 缺文件：' + $f.Rel)
        $fail++
        continue
    }
    $size = (Get-Item -LiteralPath $src).Length
    $dstDir = Join-Path $Dest (Split-Path $f.Rel -Parent)
    New-Item -ItemType Directory -Path $dstDir -Force | Out-Null
    Say ('  拷贝 ' + $f.Label + '（' + [math]::Round($size / 1GB, 2) + ' GB）...')
    if ($DryRun) {
        Say ('    [演练] 不实际拷贝') 'DarkGray'
        $totalMB += [math]::Round($size / 1MB, 1)
        $manifest.files += @{ rel = $f.Rel; size = $size }
        continue
    }
    & robocopy (Split-Path $src -Parent) $dstDir (Split-Path $src -Leaf) /Z /NJH /NJS /NP /R:2 /W:3 | Out-Null
    $rc = $LASTEXITCODE
    if ($rc -ge 8) { Bad ($f.Label + ' 拷贝失败，robocopy 返回 ' + $rc); $fail++ }
    else {
        Ok ($f.Label + ' 已导出')
        $totalMB += [math]::Round($size / 1MB, 1)
        $manifest.files += @{ rel = $f.Rel; size = $size }
    }
}

# ComfyUI 核心程序（不含模型/插件/用户数据），新机核心太旧时 ③ 用它升级
$coreDst = Join-Path $Dest 'ComfyUI-core'
Say ('  导出 ComfyUI 核心程序（' + $(if ($coreVer) { $coreVer } else { '版本未知' }) + '，不含 models / custom_nodes / 用户数据）...')
if ($DryRun) {
    Say '    [演练] 不实际拷贝核心' 'DarkGray'
} else {
    & robocopy $Comfy $coreDst /MIR /Z /NJH /NJS /NP /R:2 /W:3 `
        /XD models text_encoders custom_nodes input output temp user .git .github .ci __pycache__ tests tests-unit `
        /XF *.log *.pyc *.bak *.bak_* | Out-Null
    $rc = $LASTEXITCODE
    if ($rc -ge 8) { Bad ('ComfyUI 核心导出失败，robocopy 返回 ' + $rc); $fail++ }
    else { Ok ('ComfyUI 核心已导出（' + $coreVer + '）') }
}

function Find-PluginSource($cn, $p) {
    foreach ($n in $p.Names) {
        $hitD = @(Get-ChildItem -LiteralPath $cn -Directory -ErrorAction SilentlyContinue |
                  Where-Object { $_.Name -ieq $n })
        if ($hitD.Count -gt 0) { return $hitD[0] }
        $hitF = @(Get-ChildItem -LiteralPath $cn -File -ErrorAction SilentlyContinue |
                  Where-Object { $_.Extension -eq '.py' -and $_.BaseName -ieq $n })
        if ($hitF.Count -gt 0) { return $hitF[0] }
    }
    if ($p.Key) {
        $hitF = @(Get-ChildItem -LiteralPath $cn -File -ErrorAction SilentlyContinue |
                  Where-Object { $_.Extension -eq '.py' -and
                      (Select-String -LiteralPath $_.FullName -Pattern $p.Key -SimpleMatch -Quiet -ErrorAction SilentlyContinue) })
        if ($hitF.Count -gt 0) { return $hitF[0] }
        foreach ($dir in @(Get-ChildItem -LiteralPath $cn -Directory -ErrorAction SilentlyContinue)) {
            $sub = @(Get-ChildItem -LiteralPath $dir.FullName -File -Filter *.py -ErrorAction SilentlyContinue |
                     Where-Object { Select-String -LiteralPath $_.FullName -Pattern $p.Key -SimpleMatch -Quiet -ErrorAction SilentlyContinue })
            if ($sub.Count -gt 0) { return $dir }
        }
    }
    return $null
}

$cn = Join-Path $Comfy 'custom_nodes'
foreach ($p in $plugins) {
    $item = Find-PluginSource $cn $p
    if (-not $item) {
        Bad ($p.Label + ' 找不到（' + ($p.Names -join ' / ') + '，目录或 .py 都没有），新机上会缺节点')
        Say '        目录插件要整个文件夹；单文件插件只要一个 .py 直接放进 custom_nodes' 'Yellow'
        $fail++
        continue
    }
    $isFile = ($item -is [System.IO.FileInfo])
    $leaf = $item.Name
    if ($isFile) {
        $sz = $item.Length
    } else {
        $sz = (Get-ChildItem -LiteralPath $item.FullName -Recurse -File -ErrorAction SilentlyContinue |
               Where-Object { $_.FullName -notmatch '\\(\.git|__pycache__|models)\\' } |
               Measure-Object -Property Length -Sum).Sum
    }
    $dst = Join-Path $Dest 'ComfyUI\custom_nodes'
    New-Item -ItemType Directory -Path $dst -Force | Out-Null
    Say ('  拷贝 ' + $p.Label + '（' + [math]::Round($sz / 1MB, 1) + ' MB）...')
    if ($DryRun) {
        Say '    [演练] 不实际拷贝' 'DarkGray'
        $totalMB += [math]::Round($sz / 1MB, 1)
        $manifest.dirs += @{ rel = 'ComfyUI\custom_nodes\' + $leaf; size = [int64]$sz }
        continue
    }
    if ($isFile) {
        Copy-Item -LiteralPath $item.FullName -Destination (Join-Path $dst $leaf) -Force
        $rc = 0
    } else {
        & robocopy $item.FullName (Join-Path $dst $leaf) /E /Z /NJH /NJS /NP /R:2 /W:3 /XD .git __pycache__ models /XF *.pyc | Out-Null
        $rc = $LASTEXITCODE
    }
    if ($rc -ge 8) {
        Bad ($p.Label + ' 拷贝失败，返回 ' + $rc)
        $fail++
    } else {
        Ok ($p.Label + ' 已导出（' + $leaf + '）')
        $totalMB += [math]::Round($sz / 1MB, 1)
        $manifest.dirs += @{ rel = 'ComfyUI\custom_nodes\' + $leaf; size = [int64]$sz }
    }
}

# Python 依赖离线包（仅供新机核心升级后补齐新版 comfy-kitchen 等依赖）
Say ''
Say '=== 3.5/4 检查 Python 依赖离线包 ==='
$wheelDst = Join-Path $Dest 'wheelhouse'
if ($DryRun) {
    Say '    [演练] 不检查/不下载 wheelhouse' 'DarkGray'
} else {
    New-Item -ItemType Directory -Path $wheelDst -Force | Out-Null
    if ($py) {
        $reqFile = Join-Path $Comfy 'requirements.txt'
        $pipSpecs = @()
        if (Test-Path -LiteralPath $reqFile) {
            foreach ($line in (Get-Content -LiteralPath $reqFile -Encoding UTF8)) {
                $t = $line.Trim()
                if ($t -match '^(comfy-kitchen|comfy-aimdo|comfy-angle|blake3|simpleeval|PyOpenGL|glfw)\b') { $pipSpecs += $t }
            }
        }
        foreach ($spec in $pipSpecs) {
            $pkg = ($spec -split '[=<>~! ]')[0]
            $prefix = ($pkg.ToLower() -replace '-', '_') + '-'
            $have = @(Get-ChildItem -LiteralPath $wheelDst -Filter '*.whl' -ErrorAction SilentlyContinue |
                      Where-Object { $_.Name.ToLower().StartsWith($prefix) })
            if ($have.Count -gt 0) { continue }
            Say ('  下载依赖 wheel：' + $spec + ' ...')
            try {
                & $py -m pip download --only-binary=:all: --disable-pip-version-check -d $wheelDst $spec 2>&1 | Out-Null
            } catch {}
        }
    }
    $wheels = @(Get-ChildItem -LiteralPath $wheelDst -Filter '*.whl' -ErrorAction SilentlyContinue)
    if ($wheels.Count -gt 0) {
        Ok ('Python 依赖离线包：' + $wheels.Count + ' 个 wheel')
        $manifest.wheelhouse = @($wheels | ForEach-Object { $_.Name })
    } else {
        Warn 'wheelhouse 为空：新机核心升级后若缺 comfy-kitchen 等依赖会起不来（需联网 pip install）'
    }
}

# ---------- 4 记账 ----------
Say ''
Say '=== 4/4 写清单 ==='
$manifest.fail = $fail
$utf8 = New-Object System.Text.UTF8Encoding($false)
if ($DryRun) {
    Ok '演练模式，不写清单、不写日志'
} else {
    [System.IO.File]::WriteAllText((Join-Path $Dest 'manifest.json'), ($manifest | ConvertTo-Json -Depth 6), $utf8)
    Ok ('清单已写：' + (Join-Path $Dest 'manifest.json'))
}
Say ('  本次共 ' + $(if ($DryRun) { '统计' } else { '导出' }) + ' ' + [math]::Round($totalMB / 1024, 2) + ' GB（不含 ComfyUI 核心与 wheel）')

# 日志留一份到 NAS 诊断目录
if (-not $DryRun) {
    try {
        $diag = '\\192.168.202.11\设计素材交付专用\素材Agent\_监控\诊断'
        if (Test-Path $diag) {
            $lp = Join-Path $diag ($env:COMPUTERNAME + '-导出图片环境-' + (Get-Date -Format 'MMdd-HHmm') + '.log')
            [System.IO.File]::WriteAllLines($lp, $Log, $utf8)
            Say ''
            Say ('  过程记录：' + $lp) 'DarkGray'
        }
    } catch {}
}

Say ''
Say '============================================================'
if ($DryRun) {
    Say ('  演练完成：合计 ' + [math]::Round($totalMB / 1024, 2) + ' GB，没有写任何文件。') 'Green'
    Say '  确认没问题后去掉 -DryRun 再跑一次就会真的导出。'
} elseif ($fail -eq 0) {
    Say '  导出完成，全部齐了。' 'Green'
    Say '  接下来去【新电脑】双击「③ 在新机上导入环境.bat」'
    Say '  （新版 ③ 会自动升级旧核心、补依赖，装完记得重启 ComfyUI）'
} else {
    Say ('  有 ' + $fail + ' 项没导出成功，请看上面的 [失败] 行。') 'Yellow'
    Say '  先把这些补齐（通常是文件改名了或插件没装），再重跑一次。'
}
Say '============================================================'
Read-Host '按回车退出'
if ((-not $DryRun) -and $fail -gt 0) { exit 1 }
exit 0
