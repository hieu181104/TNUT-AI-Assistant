@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Backend virtualenv not found at %CD%\.venv
  exit /b 1
)
rem Quick collector: curated tnut.edu.vn pages + tuyen-sinh.html children + admission.tnut.edu.vn.
rem Everything is imported INACTIVE (admin publishes later). Safe to re-run: duplicates are linked, not re-created.
rem Add --dry-run to look without writing.
".venv\Scripts\python.exe" -m services.tnut_web_quick --all %*
exit /b %ERRORLEVEL%
