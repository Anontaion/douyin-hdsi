@echo off
setlocal
cd /d "%~dp0.."
set "PY=%~dp0..\runtime\python\python.exe"
if not exist "%PY%" set "PY=python"
"%PY%" "%~dp0setup.py" %*
if errorlevel 1 (
  echo.
  echo Setup failed. Run deploy\diagnose.bat and send the output.
  pause
)
