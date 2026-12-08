@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  echo ERROR: Backend virtualenv not found.
  exit /b 1
)
rem Queues NEW PDF/DOCX/PPTX attachments plus HTML-only and video-reference articles. Does NOT automatically publish scanned PDFs or version updates.
".venv\Scripts\python.exe" -m services.portal_ops --sync --import-new --sections both --include-html --include-office --list-pages 12 --max-posts 150 --max-imports 8 --max-minutes 150
exit /b %ERRORLEVEL%
