@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"

echo ===================================================
echo   Starting InterviewNew Platform - Daily Launcher
echo ===================================================

set "PY=%~dp0backend\.venv\Scripts\python.exe"
if not exist "%PY%" (
    echo [WARN] backend\.venv not found. Please run setup_first_time.bat first!
    pause
    exit /b 1
)

if not exist "%~dp0frontend\node_modules" (
    echo [WARN] frontend\node_modules not found. Please run setup_first_time.bat first!
    pause
    exit /b 1
)

:: 1. Sync .env -> frontend/src/assets/env.js
pushd "%~dp0frontend"
call node scripts/sync-env.mjs
popd

:: 2. Read NGROK_DOMAIN, NGROK_AUTHTOKEN, and NGROK_EXE from .env
set "NGROK_DOMAIN="
set "NGROK_AUTHTOKEN="
set "PUBLIC_BASE_URL="
set "NGROK_EXE=%~dp0ngrok.exe"
for /f "usebackq tokens=1,* delims==" %%A in ("%~dp0.env") do (
    if "%%A"=="NGROK_DOMAIN" set "NGROK_DOMAIN=%%B"
    if "%%A"=="NGROK_AUTHTOKEN" set "NGROK_AUTHTOKEN=%%B"
    if "%%A"=="PUBLIC_BASE_URL" set "PUBLIC_BASE_URL=%%B"
    if "%%A"=="NGROK_EXE" set "NGROK_EXE=%%B"
)
if "!PUBLIC_BASE_URL!"=="" if not "!NGROK_DOMAIN!"=="" set "PUBLIC_BASE_URL=https://!NGROK_DOMAIN!"

:: 3. Seed default users silently if MongoDB is up
pushd "%~dp0backend"
"%PY%" -m app.seed
popd

:: 4. Launch Backend (7500), Bot Worker (7501), and Frontend (1903)
start "InterviewNew - Backend 7500" cmd /k "cd /d %~dp0backend && %PY% -m uvicorn app.main:app --host 0.0.0.0 --port 7500 --reload"
start "InterviewNew - Bot Worker 7501" cmd /k "cd /d %~dp0bot-worker && %PY% -m uvicorn app.main:app --host 0.0.0.0 --port 7501 --reload"
start "InterviewNew - Frontend 1903" cmd /k "cd /d %~dp0frontend && npm run dev"

:: 5. Launch Ngrok permanent tunnel using isolated ngrok.yml so old project is untouched
if not "!NGROK_DOMAIN!"=="" (
    if exist "!NGROK_EXE!" (
        echo [Ngrok] Starting isolated tunnel for !NGROK_DOMAIN! -^> localhost:1903
        if not "!NGROK_AUTHTOKEN!"=="" (
            > "%~dp0ngrok.yml" echo version: "2"
            >> "%~dp0ngrok.yml" echo authtoken: !NGROK_AUTHTOKEN!
            start "InterviewNew - Ngrok Tunnel" cmd /k ""!NGROK_EXE!" http 1903 --config "%~dp0ngrok.yml" --url !NGROK_DOMAIN!"
        ) else (
            start "InterviewNew - Ngrok Tunnel" cmd /k ""!NGROK_EXE!" http 1903 --url !NGROK_DOMAIN!"
        )
    ) else (
        echo [WARN] NGROK_EXE not found at !NGROK_EXE!
    )
)

echo [Launch] Opening http://localhost:1903 in your browser...
timeout /t 4 /nobreak >nul
start "" "http://localhost:1903"
