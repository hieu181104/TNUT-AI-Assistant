@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Python virtual environment not found.
  exit /b 1
)
rem HTML-only article audit. Writes ONLY local Review Inbox, never Postgres.
".venv\Scripts\python.exe" -m services.tnut_web_html_ops --source both --max-pages 12 --max-articles 8 --max-html-per-source 2 --audit
exit /b %ERRORLEVEL%
