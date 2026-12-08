@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
    echo ERROR: Backend virtualenv not found at %CD%\.venv
    exit /b 1
)
".venv\Scripts\python.exe" -m services.tnut_web_review_ops --source both --max-pages 12 --max-articles 8 --max-files-per-article 8 --max-downloads-per-source 2 --audit
exit /b %ERRORLEVEL%
