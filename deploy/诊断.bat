@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0.."

echo ===== 基础环境 =====
where py 2>nul
py -3 --version 2>&1
where python 2>nul
python --version 2>&1
where node 2>nul
node -v 2>&1
where ffmpeg 2>nul
ffmpeg -version 2>&1 | findstr /b "ffmpeg version"

echo.
echo ===== 关键文件 =====
if exist "runtime\python\python.exe" (echo [OK] 随包 Python) else (echo [缺失] 随包 Python)
if exist ".venv\Scripts\python.exe" (echo [OK] .venv) else (echo [缺失] .venv)
if exist "deploy\paths.json" (echo [OK] deploy\paths.json) else (echo [未生成] deploy\paths.json)
type "deploy\paths.json" 2>nul

echo.
echo ===== 桥依赖体检 =====
set "PYEXE="
if exist "runtime\python\python.exe" set "PYEXE=runtime\python\python.exe"
if not defined PYEXE if exist ".venv\Scripts\python.exe" set "PYEXE=.venv\Scripts\python.exe"
if defined PYEXE (
  "%PYEXE%" "deploy\run_bridge.py" --diagnose
) else (
  echo 跳过：没有 Python 运行时
)
echo.
echo 反馈问题请附上以上输出：QQ 2795960185
pause
