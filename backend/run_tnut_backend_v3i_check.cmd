@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Backend virtualenv is missing.
  exit /b 1
)
".venv\Scripts\python.exe" -m unittest discover -s tests -p test_web_backend_v3i.py -q
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m services.tnut_web_approved_ingest --check
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m services.tnut_web_version_review --check
if errorlevel 1 exit /b 1
".venv\Scripts\python.exe" -m alembic current
if errorlevel 1 exit /b 1
echo V3I_CHECK_COMPLETED: verify current Alembic revision is c9d8f0a127ac
exit /b 0
