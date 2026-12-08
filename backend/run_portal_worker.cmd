@echo off
setlocal

cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Backend virtualenv not found.
    exit /b 1
)

".venv\Scripts\python.exe" -m services.portal_ops --worker --max-jobs 5 --max-worker-seconds 3600

exit /b %ERRORLEVEL%
