@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\\Scripts\\python.exe" (
  echo Creating Trade-AI Python environment...
  py -3 -m venv .venv
  if errorlevel 1 (
    echo Could not create the environment. Install Python 3.11 or newer from python.org and try again.
    pause
    exit /b 1
  )
)
echo Installing or updating Trade-AI dependencies...
".venv\\Scripts\\python.exe" -m pip install --upgrade pip
".venv\\Scripts\\python.exe" -m pip install -r requirements.txt
if errorlevel 1 (
  echo Dependency installation failed.
  pause
  exit /b 1
)
echo.
echo Starting Trade-AI locally. Keep this window open while testing.
echo On this computer: http://127.0.0.1:8000
echo On your iPhone, while on the same Wi-Fi, use this computer's local IPv4 address with :8000.
echo Press Ctrl+C to stop the server.
".venv\\Scripts\\python.exe" -m uvicorn main:app --host 0.0.0.0 --port 8000
pause
