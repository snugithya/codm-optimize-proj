@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo [ERROR] Python virtual environment not found at ".venv\Scripts\python.exe".
    echo Create it first with:
    echo   python -m venv .venv
    echo   .venv\Scripts\pip install pymobiledevice3
    echo.
    pause
    exit /b 1
)

echo ============================================================
echo   Thermal-Clamp Profiler  -  http://127.0.0.1:8765
echo ============================================================
echo Keep this window open while using the dashboard.
echo Press Ctrl+C (or close this window) to stop the server.
echo.

start "" /b powershell -NoProfile -Command "Start-Sleep -Milliseconds 1500; Start-Process 'http://127.0.0.1:8765'"

".venv\Scripts\python.exe" server.py
echo.
pause
