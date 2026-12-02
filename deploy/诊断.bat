@echo off
chcp 65001 >nul
cd /d "%~dp0.."
echo ===== 基础环境 =====
where py 2>nul
py -3 --version 2>&1
where python 2>nul
python --version 2>&1
where node 2>nul
node -v 2>&1
echo.
echo ===== 关键文件 =====
if exist "runtime\python\python.exe" (echo [OK] 随包 Python) else (echo [缺失] 随包 Python)
if exist ".venv\Scripts\python.exe" (echo [OK] .venv) else (echo [缺失] .venv)
if exist "D:\Tools\astrbot_plugin_douyin_dm\mimi_douyin\runtime.py" (echo [OK] 引擎) else (echo [缺失] 引擎 D:\Tools\astrbot_plugin_douyin_dm)
if exist "D:\Tools\douyin-data\bridge-token" (echo [OK] bridge-token) else (echo [未生成] bridge-token，桥还没成功启动过)
echo.
echo ===== 桥依赖体检 =====
if exist "runtime\python\python.exe" (
  set "PYEXE=runtime\python\python.exe"
) else (
  set "PYEXE=.venv\Scripts\python.exe"
)
if exist "%PYEXE%" (
  "%PYEXE%" bridge\koishi_bridge.py --engine D:\Tools\astrbot_plugin_douyin_dm --data-dir D:\Tools\douyin-data --diagnose
) else (
  echo 跳过：没有 Python 运行时
)
echo.
pause
