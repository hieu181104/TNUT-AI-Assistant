@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Backend virtualenv not found.
  exit /b 1
)
".venv\Scripts\python.exe" -m services.portal_ops --sync --sections both --list-pages 2 --max-posts 34
exit /b %ERRORLEVEL%
