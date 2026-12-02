@echo off
setlocal
cd /d "%~dp0backend"

set "PY=%~dp0backend\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [WARN] backend\.venv not found. Please run setup_first_time.bat first!
    pause
    exit /b 1
)

echo ===================================================
echo   Create / Update Platform Super Admin Account
echo ===================================================
"%PY%" -m app.create_super_admin
pause
