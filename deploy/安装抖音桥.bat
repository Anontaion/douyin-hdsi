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
  echo 没有 Python 运行时，无法安装。请先双击 deploy\一键部署.bat。
  pause
  exit /b 1
)

%PYEXE% "%~dp0setup.py" --no-start %*
if errorlevel 1 pause
