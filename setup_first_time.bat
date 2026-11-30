@echo off
setlocal
cd /d "%~dp0"

echo ===================================================
echo   InterviewNew - First-Time Complete Setup
echo ===================================================

:: 1. Ensure .env exists
if not exist "%~dp0.env" (
    echo [1/6] Creating .env from .env.example...
    copy "%~dp0.env.example" "%~dp0.env" >nul
) else (
    echo [1/6] .env already exists.
)

:: 2. Setup Python virtual environment (reuse existing sanctioned Interview\.venv when present)
set "PY=%~dp0backend\.venv\Scripts\python.exe"
if not exist "%PY%" (
    if exist "d:\code\Interview\backend\.venv\Scripts\python.exe" (
        echo [2/6] Using shared Python environment from Interview repo...
        set "PY=d:\code\Interview\backend\.venv\Scripts\python.exe"
    ) else (
        echo [2/6] Creating Python virtual environment in backend\.venv...
        where py >nul 2>nul && (py -3 -m venv "%~dp0backend\.venv") || (python -m venv "%~dp0backend\.venv")
        set "PY=%~dp0backend\.venv\Scripts\python.exe"
        "%PY%" -m pip install --upgrade pip
        "%PY%" -m pip install -r "%~dp0backend\requirements.txt"
        "%PY%" -m pip install -r "%~dp0bot-worker\requirements.txt"
    )
) else (
    echo [2/6] Local backend\.venv found. Installing/updating requirements...
    "%PY%" -m pip install -r "%~dp0backend\requirements.txt"
    "%PY%" -m pip install -r "%~dp0bot-worker\requirements.txt"
)

:: 3. Install frontend node_modules
echo [3/6] Installing frontend packages...
pushd "%~dp0frontend"
call npm install
if errorlevel 1 (
    echo [ERROR] npm install failed. Check Node.js installation.
    popd
    pause
    exit /b 1
)
popd

:: 4. Sync .env -> frontend/src/assets/env.js
echo [4/6] Syncing .env to frontend...
pushd "%~dp0frontend"
call node scripts/sync-env.mjs
popd

:: 5. Seed MongoDB default users (admin / student1)
echo [5/6] Seeding MongoDB default users...
pushd "%~dp0backend"
"%PY%" -m app.seed
popd

:: 6. Build production frontend bundle
echo [6/6] Building production frontend bundle...
pushd "%~dp0frontend"
call npm run build
popd

echo.
echo ===================================================
echo   First-Time Setup Complete!
echo   Next time, just run: start.bat
echo ===================================================
pause
