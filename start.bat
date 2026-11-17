@echo off
chcp 65001 >nul
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" main.py %*
) else (
    python main.py %*
)
if errorlevel 1 (
    echo.
    echo Startup failed. See logs\crash.log or logs\pet.log.
    echo Install dependencies in .venv using requirements/runtime.lock.
    pause
)
endlocal
