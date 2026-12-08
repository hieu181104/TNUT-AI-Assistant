@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Backend virtualenv not found at %CD%\.venv
  exit /b 1
)
rem Embeds queued documents in several rounds (10 per round, up to 6 rounds) - use right after run_tnut_web_quick.cmd.
for /L %%i in (1,1,6) do (
  echo === worker round %%i ===
  ".venv\Scripts\python.exe" -m services.portal_ops --worker --max-jobs 10 --max-worker-seconds 3000
  if errorlevel 2 echo WARN: some jobs failed in round %%i
)
exit /b 0
