@echo off
setlocal
cd /d "%~dp0backend"

set "PY=%~dp0backend\.venv\Scripts\python.exe"
if not exist "%PY%" set "PY=d:\code\Interview\backend\.venv\Scripts\python.exe"

echo ===================================================
echo   Create / Update Platform Super Admin Account
echo ===================================================
"%PY%" -m app.create_super_admin
pause
