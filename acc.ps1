$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $MyInvocation.MyCommand.Path
$entry = Join-Path $root "prototype\acc.py"
$candidates = @(
  (Join-Path $root ".venv\Scripts\python.exe"),
  (Join-Path $root "venv\Scripts\python.exe")
)
$py = $candidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
if (-not $py) {
  $cmd = Get-Command python -ErrorAction SilentlyContinue
  if ($cmd) { $py = $cmd.Source }
}
if ($py) {
  & $py $entry @args
  exit $LASTEXITCODE
}
$pyLauncher = Get-Command py -ErrorAction SilentlyContinue
if ($pyLauncher) {
  & $pyLauncher.Source -3 $entry @args
  exit $LASTEXITCODE
}
Write-Error "未找到 Python，请先安装 Python 3 或设置 PATH。"
exit 1