param(
  [string]$Engine = "D:\Tools\astrbot_plugin_douyin_dm",
  [string]$DataDir = "D:\Tools\douyin-data",
  [int]$Port = 8788,
  [switch]$NoBrowser
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root
$PythonExe = Join-Path $Root "runtime\python\python.exe"
if (-not (Test-Path $PythonExe)) { $PythonExe = Join-Path $Root ".venv\Scripts\python.exe" }
if (-not (Test-Path $PythonExe)) {
  Write-Host "Not initialized: Python runtime is missing. Double-click deploy\install_bridge.bat first." -ForegroundColor Red
  Read-Host "Press Enter to exit"
  exit 1
}
$extra = @()
if (-not $NoBrowser) { $extra += "--setup" }
& $PythonExe bridge\koishi_bridge.py `
  --engine $Engine --data-dir $DataDir --port $Port @extra
