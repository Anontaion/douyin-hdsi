@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

set "PYEXE="
if exist "%~dp0..\runtime\python\python.exe" set "PYEXE=%~dp0..\runtime\python\python.exe"
if not defined PYEXE if exist "%~dp0..\.venv\Scripts\python.exe" set "PYEXE=%~dp0..\.venv\Scripts\python.exe"
if not defined PYEXE (
  py -3 -V >nul 2>nul
  if not errorlevel 1 set "PYEXE=py -3"
)
if not defined PYEXE (
  python -V >nul 2>nul
  if not errorlevel 1 set "PYEXE=python"
)
if not defined PYEXE (
  echo 未初始化：请先双击 deploy\一键部署.bat。
  pause
  exit /b 1
)

echo 路径来自 deploy\paths.json，可在 deploy\一键部署.bat --engine ... --data-dir ... 重新指定。
%PYEXE% "%~dp0run_bridge.py" %*
if errorlevel 1 pause
