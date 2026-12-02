@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo ===== Basic environment =====
where py 2>nul
py -3 --version 2>&1
where python 2>nul
python --version 2>&1
where node 2>nul
node -v 2>&1
echo.
echo ===== Key files =====
if exist "runtime\python\python.exe" (echo [OK] bundled Python) else (echo [MISSING] bundled Python)
if exist ".venv\Scripts\python.exe" (echo [OK] .venv) else (echo [MISSING] .venv)
if exist "D:\Tools\astrbot_plugin_douyin_dm\mimi_douyin\runtime.py" (echo [OK] engine) else (echo [MISSING] engine at D:\Tools\astrbot_plugin_douyin_dm)
if exist "D:\Tools\douyin-data\bridge-token" (echo [OK] bridge-token) else (echo [NOT YET] bridge-token)
echo.
echo ===== Bridge dependency check =====
if exist "runtime\python\python.exe" (
  set "PYEXE=runtime\python\python.exe"
) else (
  set "PYEXE=.venv\Scripts\python.exe"
)
if exist "%PYEXE%" (
  "%PYEXE%" bridge\koishi_bridge.py --engine D:\Tools\astrbot_plugin_douyin_dm --data-dir D:\Tools\douyin-data --diagnose
) else (
  echo Skipped: no Python runtime
)
echo.
pause
