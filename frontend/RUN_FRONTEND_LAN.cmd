@echo off
setlocal
cd /d "%~dp0"
if not exist "node_modules" (
  echo ERROR: Dependencies missing. Run: npm install
  exit /b 1
)
echo WARNING: LAN mode is for tests only. Do NOT expose Vite to the public Internet.
npm run dev:lan
exit /b %ERRORLEVEL%
