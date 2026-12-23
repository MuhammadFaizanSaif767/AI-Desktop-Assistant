@echo off
setlocal
cd /d "%~dp0"
echo ========================================
echo        ULTRON Dependency Setup
echo ========================================
echo.
where py >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python Launcher was not found.
    echo Install Python 3.12 and enable the Python Launcher, then run this file again.
    pause
    exit /b 1
)
py -3.12 --version >nul 2>nul
if errorlevel 1 (
    echo ERROR: Python 3.12 was not found.
    echo Install Python 3.12, then run this file again.
    pause
    exit /b 1
)
echo [1/3] Updating pip...
py -3.12 -m venv "%~dp0.venv"
if errorlevel 1 goto failed
echo.
echo [2/3] Installing ULTRON dependencies...
"%~dp0.venv\Scripts\python.exe" -m pip install --upgrade pip
if errorlevel 1 goto failed
"%~dp0.venv\Scripts\python.exe" -m pip install -r "%~dp0ULTRON_requirements.txt"
if errorlevel 1 goto failed
echo.
echo [3/3] Verifying important document and UI libraries...
"%~dp0.venv\Scripts\python.exe" -c "import PySide6, numpy, requests, pyttsx3, sounddevice, docx, openpyxl, pptx, pypdf, reportlab, odf, PIL, pyautogui, pyperclip, pygetwindow, psutil, pywinauto, send2trash, pytesseract, playwright; print('All listed ULTRON dependencies imported successfully.')"
if errorlevel 1 goto failed
echo.
echo Installing Chromium for project-local Playwright browser automation...
set "PLAYWRIGHT_BROWSERS_PATH=%~dp0.browsers"
"%~dp0.venv\Scripts\python.exe" -m playwright install chromium
if errorlevel 1 (
    echo WARNING: Playwright Chromium could not be installed. Browser automation will report setup requirements.
) else (
    echo Playwright Chromium was installed under the ULTRON project.
)
where tesseract >nul 2>nul
if errorlevel 1 (
    echo WARNING: Tesseract executable was not found. OCR will remain unavailable until Tesseract is installed.
) else (
    echo Tesseract executable detected.
)
echo.
echo SUCCESS: ULTRON project dependencies were installed or their missing components were reported.
echo You can now start ULTRON using UITRON.bat.
pause
exit /b 0
:failed
echo.
echo SETUP FAILED. Read the error above. Do not ignore failed package installations.
pause
exit /b 1
