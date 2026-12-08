@echo off
setlocal
cd /d "%~dp0"
rem Step 0: bounded catalog discovery; a failure does not mask binary/HTML audit.
".venv\Scripts\python.exe" -m services.tnut_web_coverage --scan --max-pages-per-source 12 --seed-file "web_coverage_seeds.json"
set "FAIL=0"
if errorlevel 1 set "FAIL=1"
set "TNUT_WEB_USE_CATALOG=1"
call "%~dp0run_tnut_web_audit_review.cmd"
if errorlevel 1 set "FAIL=1"
call "%~dp0run_tnut_web_html_audit_review.cmd"
if errorlevel 1 set "FAIL=1"
if "%FAIL%"=="1" echo WARNING: One or more collector phases failed; review logs.
exit /b %FAIL%
