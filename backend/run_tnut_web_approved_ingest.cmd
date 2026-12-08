@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Backend virtualenv not found.
  exit /b 1
)
rem Both operations are SHA-pinned and create only INACTIVE documents/jobs.
".venv\Scripts\python.exe" -m services.tnut_web_approved_ingest --run --max-cases 2
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m services.tnut_web_version_review --run --max-cases 2
exit /b %ERRORLEVEL%
