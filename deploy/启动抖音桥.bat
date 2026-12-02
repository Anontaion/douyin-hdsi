@echo off
setlocal
cd /d "%~dp0.."
set "PY=%~dp0..\runtime\python\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0..\bridge\koishi_bridge.py" --engine "D:\Tools\astrbot_plugin_douyin_dm" --data-dir "D:\Tools\douyin-data" --port 8788 --setup %*
if errorlevel 1 pause
