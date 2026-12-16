param([string]$Target = "")

$ErrorActionPreference = 'Continue'
Write-Host "=============================================="
Write-Host " 启动更新脚本（需要管理员权限）"
Write-Host "=============================================="
$isAdmin = $false
try {
  $id = [Security.Principal.WindowsIdentity]::GetCurrent()
  $isAdmin = [Security.Principal.WindowsPrincipal]::new($id).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
} catch { }
Write-Host (" 机器：{0}   当前用户：{1}   管理员：{2}" -f $env:COMPUTERNAME, $env:USERNAME, $isAdmin)
Write-Host ""

if (-not $Target) { $Target = Join-Path $PSScriptRoot 'update.ps1' }
Write-Host "脚本：$Target"
if (-not (Test-Path $Target)) {
  Write-Host "[X] 找不到 update.ps1，本包不完整"
  exit 9
}

try {
  $argList = @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-NoExit', '-File', ('"' + $Target + '"'))
  Write-Host "正在弹 UAC，请点「是」…"
  $p = Start-Process powershell.exe -Verb RunAs -Wait -PassThru -ArgumentList $argList
  Write-Host ""
  Write-Host ("[退出码] " + $p.ExitCode)
  if ($p.ExitCode -ne 0) { Write-Host "[注意] 非 0 表示没完全成功，看管理员窗口的最后几行" }
  exit $p.ExitCode
} catch {
  Write-Host ""
  Write-Host ("[X] 提权失败或被取消：" + $_.Exception.Message)
  Write-Host "    若一直提权不了，请右键「① 更新这台机器.bat」- 以管理员身份运行"
  exit 7
}
