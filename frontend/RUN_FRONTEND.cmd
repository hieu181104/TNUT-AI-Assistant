@echo off
setlocal
cd /d "%~dp0"
where npm >nul 2>nul
if errorlevel 1 (
  echo ERROR: Node.js/npm not found. Install Node.js LTS.
  exit /b 1
)
if not exist "node_modules" (
  echo ERROR: Dependencies missing. Run: npm install
  exit /b 1
)
npm run dev
exit /b %ERRORLEVEL%
