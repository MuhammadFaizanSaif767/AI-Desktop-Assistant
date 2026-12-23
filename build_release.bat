@echo off
setlocal
cd /d "%~dp0"

if not exist ".venv\Scripts\python.exe" (
    echo Run ULTRON_setup.bat first.
    exit /b 1
)

".venv\Scripts\python.exe" -m pip show pyinstaller >nul 2>nul
if errorlevel 1 (
    echo Installing PyInstaller into the ULTRON project environment...
    ".venv\Scripts\python.exe" -m pip install pyinstaller
    if errorlevel 1 exit /b 1
)

if exist "dist" rmdir /s /q "dist"
if exist "build" rmdir /s /q "build"

".venv\Scripts\python.exe" -m PyInstaller --noconsole --name ULTRON ^
    --icon "ULTRON.ico" ^
    --version-file "ULTRON_version.txt" ^
    --add-data "ULTRON_requirements.txt;." ^
    --add-data "README.md;." ^
    --add-data "ULTRON_SETUP_GUIDE.md;." ^
    --collect-all faster_whisper ^
    --collect-all PySide6 ^
    main.py
if errorlevel 1 exit /b 1

mkdir "dist\ULTRON\docs" >nul 2>nul
copy "ULTRON_USER_GUIDE.md" "dist\ULTRON\docs\" >nul
copy "ULTRON_TEST_REPORT.md" "dist\ULTRON\docs\" >nul
copy "ULTRON_SETUP_GUIDE.md" "dist\ULTRON\docs\" >nul
copy "ULTRON_REQUIREMENTS.txt" "dist\ULTRON\" >nul

echo.
echo ULTRON distribution prepared in dist\ULTRON.
echo Ollama and the local model are not bundled.
exit /b 0
