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
  echo 未找到 Python 3.10+。请安装 Python 并勾选 Add to PATH 后重试。
  pause
  exit /b 1
)

echo ==========================================================
echo   douyin-hdsi 一键部署（Windows）
echo ==========================================================
%PYEXE% "%~dp0setup.py" %*
if errorlevel 1 (
  echo.
  echo 部署失败。请运行 deploy\诊断.bat 把输出发给作者（QQ 2795960185）。
  pause
  exit /b 1
)
echo.
echo 部署完成。设置页会在浏览器打开；关闭本窗口不会停止桥。
pause
