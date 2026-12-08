@echo off
setlocal
cd /d "%~dp0"
if exist ".venv\Scripts\python.exe" (
    ".venv\Scripts\python.exe" main.py
) else (
    echo ERROR: Project virtual environment was not found.
    echo Expected: %~dp0.venv\Scripts\python.exe
    echo Create the environment and install requirements first.
    pause
    exit /b 1
)
echo.
pause
