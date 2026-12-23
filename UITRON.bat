@echo off
cd /d "%~dp0"
if exist "%~dp0.venv\Scripts\python.exe" (
    set "PLAYWRIGHT_BROWSERS_PATH=%~dp0.browsers"
    "%~dp0.venv\Scripts\python.exe" "%~dp0main.py"
) else (
    py -3.12 "%~dp0main.py"
)
pause