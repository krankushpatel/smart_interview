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
    if "%%A"=="NGROK_EXE" if not "%%B"=="" set "NGROK_EXE=%%B"
)
set "NGROK_HOST=!NGROK_DOMAIN!"
if not "!NGROK_HOST!"=="" (
    set "NGROK_HOST=!NGROK_HOST:https://=!"
    set "NGROK_HOST=!NGROK_HOST:http://=!"
    if "!NGROK_HOST:~-1!"=="/" set "NGROK_HOST=!NGROK_HOST:~0,-1!"
)
if "!PUBLIC_BASE_URL!"=="" if not "!NGROK_HOST!"=="" set "PUBLIC_BASE_URL=https://!NGROK_HOST!"

set "RESOLVED_NGROK="
if exist "!NGROK_EXE!" (
    set "RESOLVED_NGROK=!NGROK_EXE!"
) else if exist "%~dp0!NGROK_EXE!" (
    set "RESOLVED_NGROK=%~dp0!NGROK_EXE!"
) else (
    for /f "delims=" %%I in ('where "!NGROK_EXE!" 2^>nul') do (
        if not defined RESOLVED_NGROK set "RESOLVED_NGROK=%%I"
    )
)

:: 3. Seed default users silently if MongoDB is up
pushd "%~dp0backend"
"%PY%" -m app.seed
popd

:: 4. Launch Backend (7500), Bot Worker (7501), and Frontend (1903)
start "InterviewNew - Backend 7500" cmd /k "cd /d %~dp0backend && %PY% -u -m uvicorn app.main:app --host 0.0.0.0 --port 7500 --reload"
start "InterviewNew - Bot Worker 7501" cmd /k "cd /d %~dp0bot-worker && %PY% -u -m uvicorn app.main:app --host 0.0.0.0 --port 7501 --reload"
start "InterviewNew - Frontend 1903" cmd /k "cd /d %~dp0frontend && npm run dev"

:: 5. Launch Ngrok permanent tunnel using isolated ngrok.yml so old project is untouched
if not "!NGROK_HOST!"=="" (
    if defined RESOLVED_NGROK (
        echo [Ngrok] Starting isolated tunnel for !NGROK_HOST! -^> localhost:1903
        if not "!NGROK_AUTHTOKEN!"=="" (
            > "%~dp0ngrok.yml" echo version: "2"
            >> "%~dp0ngrok.yml" echo authtoken: !NGROK_AUTHTOKEN!
            start "InterviewNew - Ngrok Tunnel" cmd /k ""!RESOLVED_NGROK!" http 1903 --config "%~dp0ngrok.yml" --url !NGROK_HOST!"
        ) else (
            start "InterviewNew - Ngrok Tunnel" cmd /k ""!RESOLVED_NGROK!" http 1903 --url !NGROK_HOST!"
        )
    ) else (
        echo [WARN] NGROK_EXE not found at !NGROK_EXE!
    )
)

echo [Launch] Opening http://localhost:1903 in your browser...
timeout /t 4 /nobreak >nul
start "" "http://localhost:1903"
