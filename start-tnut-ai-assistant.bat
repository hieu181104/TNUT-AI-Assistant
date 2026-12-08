@echo off
setlocal EnableExtensions DisableDelayedExpansion
title TNUT AI Assistant - Startup

rem Place this file next to the backend and frontend folders.
set "ROOT=%~dp0"
set "BACKEND=%ROOT%backend"
set "FRONTEND=%ROOT%frontend"
set "CADDY=C:\caddy\caddy.exe"

if not exist "%BACKEND%\main.py" (
    echo [ERROR] Missing backend\main.py.
    echo Put this BAT file in the tnut-ai-assistant project root.
    pause
    exit /b 1
)
if not exist "%FRONTEND%\package.json" (
    echo [ERROR] Missing frontend\package.json.
    pause
    exit /b 1
)
if not exist "%FRONTEND%\Caddyfile" (
    echo [ERROR] Missing frontend\Caddyfile.
    pause
    exit /b 1
)
if not exist "%CADDY%" (
    echo [ERROR] Caddy not found at %CADDY%.
    pause
    exit /b 1
)
if not exist "%FRONTEND%\dist\index.html" (
    echo [ERROR] Frontend build not found.
    echo Run "npm run build" once in the frontend directory first.
    pause
    exit /b 1
)
where npm.cmd >nul 2>&1
if errorlevel 1 (
    echo [ERROR] npm.cmd not found in PATH. Check Node.js installation.
    pause
    exit /b 1
)

rem Prefer the project's Python virtual environment.
if exist "%BACKEND%\.venv\Scripts\python.exe" (
    set "PYTHON=%BACKEND%\.venv\Scripts\python.exe"
) else if exist "%ROOT%.venv\Scripts\python.exe" (
    set "PYTHON=%ROOT%.venv\Scripts\python.exe"
) else (
    where python.exe >nul 2>&1
    if errorlevel 1 (
        echo [ERROR] No Python found in backend\.venv, root\.venv, or PATH.
        pause
        exit /b 1
    )
    set "PYTHON=python.exe"
    echo [NOTE] Project .venv not found. Using Python from PATH.
)

echo =============================================================
echo   TNUT AI Assistant - Starting 3 services
echo =============================================================
echo   Backend:  http://127.0.0.1:8000
echo   Caddy:    http://127.0.0.1:8080/chat
echo   Vite:     http://localhost:5173/admin/login
echo.
echo Make sure Docker Desktop and PostgreSQL are running.
echo The Cloudflare Tunnel Windows service must also be running.
echo.

start "TNUT Backend - 8000" /D "%BACKEND%" "%ComSpec%" /k ""%PYTHON%" -m uvicorn main:app --host 127.0.0.1 --port 8000"
start "TNUT Caddy - 8080" /D "%FRONTEND%" "%ComSpec%" /k ""%CADDY%" run --config Caddyfile --adapter caddyfile"
start "TNUT Frontend Vite - 5173" /D "%FRONTEND%" "%ComSpec%" /k "npm.cmd run dev"

echo Three command windows have been launched.
echo Keep them open while using the system.
echo Do not run this script twice at the same time.
echo.
pause
endlocal
