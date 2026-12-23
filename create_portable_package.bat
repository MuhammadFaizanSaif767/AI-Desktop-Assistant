@echo off
setlocal
cd /d "%~dp0"

if not exist "dist\ULTRON\ULTRON.exe" (
    echo Run build_release.bat first.
    exit /b 1
)

set "OUT=%~dp0release\ULTRON-1.0.0-portable"
if exist "%OUT%" rmdir /s /q "%OUT%"
mkdir "%OUT%" >nul
xcopy "dist\ULTRON" "%OUT%" /E /I /H /Y >nul
copy "ULTRON_RELEASE_NOTES.md" "%OUT%" >nul
copy "ULTRON_SETUP_GUIDE.md" "%OUT%\docs\" >nul 2>nul
copy "ULTRON_USER_GUIDE.md" "%OUT%\docs\" >nul 2>nul
copy "ULTRON_TEST_REPORT.md" "%OUT%\docs\" >nul 2>nul
copy "ULTRON_FINAL_RELEASE_REPORT.md" "%OUT%\docs\" >nul 2>nul

echo Portable release prepared at "%OUT%"
exit /b 0
