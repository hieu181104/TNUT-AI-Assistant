@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Backend virtualenv not found at %CD%\.venv
  exit /b 1
)
rem Bulk publish imported web documents with scope general. Default = DRY RUN.
rem   run_tnut_publish_general.cmd --admin YOUR_ADMIN_USERNAME
rem   run_tnut_publish_general.cmd --admin YOUR_ADMIN_USERNAME --apply --confirm-read-extracted-content --confirm-no-private-data --confirm-validity-and-scope
".venv\Scripts\python.exe" -m tools.publish_web_documents %*
exit /b %ERRORLEVEL%
