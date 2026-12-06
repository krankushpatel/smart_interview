@echo off
cd /d "%~dp0"
set "PY=%~dp0backend\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [ERROR] backend\.venv\Scripts\python.exe not found.
    pause
    exit /b 1
)
"%PY%" "%~dp0bot-worker\tools\save_gmeet_session.py" %*
echo.
pause
