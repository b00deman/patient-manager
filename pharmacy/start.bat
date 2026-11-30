@echo off
chcp 65001 >nul
cd /d "%~dp0"
rem 1) the ready exe (no Python needed)
if exist "dist\Pharmacy.exe" (
    start "" "dist\Pharmacy.exe" %*
    exit /b 0
)
rem 2) fall back to Python
where python >nul 2>nul
if %errorlevel%==0 (
    python "pharmacy.py" %*
) else (
    echo dist\Pharmacy.exe is missing and Python 3 is not installed.
    echo Install Python from https://www.python.org/downloads/
    pause
)
