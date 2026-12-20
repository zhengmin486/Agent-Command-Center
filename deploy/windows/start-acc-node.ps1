<#
.SYNOPSIS
  启动 ACC v0.6 Sora Node Agent（隐藏窗口 + acc_supervise.py 守护）；可用 -RegisterTask 注册登录自启计划任务。

.EXAMPLE
  powershell -ExecutionPolicy Bypass -File deploy\windows\start-acc-node.ps1
  powershell -ExecutionPolicy Bypass -File deploy\windows\start-acc-node.ps1 -RegisterTask
#>
param(
  [string]$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path,
  [string]$Python = '',
  [string]$StateDir = (Join-Path $HOME '.acc\node'),
  [string]$WorkDir = (Join-Path $HOME '.acc\node-out'),
  [string]$LogDir = (Join-Path $HOME '.acc\logs'),
  [double]$Interval = 2,
  [switch]$RegisterTask
)

$ErrorActionPreference = 'Stop'
if (-not $Python) {
  $Python = (& python -c "import sys; print(sys.executable)").Trim()
}
if (-not (Test-Path -LiteralPath $Python)) { throw "找不到 Python：$Python" }
if (-not (Test-Path -LiteralPath (Join-Path $StateDir 'node.json'))) {
  throw "找不到 $StateDir\node.json；请先运行 acc node pair ... --confirm-pc。"
}
New-Item -ItemType Directory -Force -Path $LogDir, $WorkDir | Out-Null

$argList = @(
  'prototype\acc_supervise.py',
  '--name', 'acc-node',
  '--log-dir', $LogDir,
  '--',
  $Python, 'prototype\acc.py', 'node', 'agent',
  '--state-dir', $StateDir,
  '--workdir', $WorkDir,
  '--interval', $Interval.ToString([System.Globalization.CultureInfo]::InvariantCulture)
)

if ($RegisterTask) {
  $action = New-ScheduledTaskAction -Execute $Python -Argument ($argList -join ' ') -WorkingDirectory $RepoRoot
  $trigger = New-ScheduledTaskTrigger -AtLogOn
  $settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -Hidden -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)
  Register-ScheduledTask -TaskName 'ACC-Node-Agent' -Action $action -Trigger $trigger -Settings $settings -Force | Out-Null
  Write-Output "已注册计划任务 ACC-Node-Agent（当前用户登录时启动）。查看：Get-Content '$LogDir\acc-node.log' -Tail 20"
  exit 0
}

# 如果已有 supervisor 在运行，先提示
$supPidFile = Join-Path $LogDir 'acc-node-supervisor.pid'
if (Test-Path -LiteralPath $supPidFile) {
  $old = [int](Get-Content -LiteralPath $supPidFile -ErrorAction SilentlyContinue | Select-Object -First 1)
  if ($old -and (Get-Process -Id $old -ErrorAction SilentlyContinue)) {
    Write-Output "ACC Node supervisor 已在运行：pid=$old；日志：$LogDir\acc-node.log"
    exit 0
  }
}
$p = Start-Process -FilePath $Python -ArgumentList $argList -WorkingDirectory $RepoRoot -WindowStyle Hidden -PassThru
Start-Sleep -Seconds 3
Write-Output "ACC Node supervisor 已启动：pid=$($p.Id)；日志：$LogDir\acc-node.log"
Get-Content -LiteralPath (Join-Path $LogDir 'acc-node.log') -Tail 8 -ErrorAction SilentlyContinue