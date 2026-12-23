@echo off
setlocal
cd /d "%~dp0"

where py >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python Launcher was not found.
    exit /b 1
)

py -3.12 -m unittest discover -s tests -p "test_*.py" -v
exit /b %errorlevel%
