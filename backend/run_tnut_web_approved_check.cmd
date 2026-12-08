@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" exit /b 1
".venv\Scripts\python.exe" -m services.tnut_web_approved_ingest --check
exit /b %ERRORLEVEL%
