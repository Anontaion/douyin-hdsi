param(
  [string]$Engine = "",
  [string]$DataDir = "",
  [int]$Port = 0,
  [switch]$NoBrowser
)
# 启动桥（路径默认取自 deploy\paths.json，由“一键部署”生成）
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Set-Location $Root

$PythonExe = Join-Path $Root "runtime\python\python.exe"
if (-not (Test-Path $PythonExe)) { $PythonExe = Join-Path $Root ".venv\Scripts\python.exe" }
if (-not (Test-Path $PythonExe)) { $PythonExe = "python" }

$arguments = @((Join-Path $Root "deploy\run_bridge.py"))
if ($Engine) { $arguments += @("--engine", $Engine) }
if ($DataDir) { $arguments += @("--data-dir", $DataDir) }
if ($Port -ne 0) { $arguments += @("--port", $Port) }
if ($NoBrowser) { $arguments += "--no-open" }

& $PythonExe @arguments
