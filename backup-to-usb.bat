@echo off
chcp 65001 >nul
rem ============================================================
rem  BADAWI PROJECT - copy all data + encryption keys to a USB
rem  stick or another folder (OneDrive, another disk).
rem  ينسخ كل البيانات ومفاتيح التشفير إلى فلاشة أو مجلد آخر
rem ============================================================
setlocal
cd /d "%~dp0"

set "DEST=%~1"
if "%DEST%"=="" (
    echo.
    echo  اكتب مكان النسخة - مثال:  E:\   او   C:\Users\USER\OneDrive
    echo  Where to copy the backup - example:  E:\   or   C:\Users\USER\OneDrive
    set /p "DEST=> "
)
if "%DEST%"=="" goto :nodest
if not exist "%DEST%\" goto :nodest

for /f %%d in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd_HH-mm"') do set "STAMP=%%d"
set "OUT=%DEST%\BADAWI-BACKUP\%STAMP%"
mkdir "%OUT%" 2>nul

rem --- hospital ---
for %%F in (secret.key patients.json users.json receipts.json settings.json) do (
    if exist "%%F" copy /y "%%F" "%OUT%\" >nul
)
if exist "receipts\" robocopy "receipts" "%OUT%\receipts" /E /NFL /NDL /NJH /NJS /NP >nul
if exist "backups\"  robocopy "backups"  "%OUT%\backups"  /E /NFL /NDL /NJH /NJS /NP >nul

rem --- pharmacy ---
if exist "pharmacy\data\"      robocopy "pharmacy\data"      "%OUT%\pharmacy\data"      /E /NFL /NDL /NJH /NJS /NP >nul
if exist "pharmacy\dist\data\" robocopy "pharmacy\dist\data" "%OUT%\pharmacy\dist\data" /E /NFL /NDL /NJH /NJS /NP >nul

if not exist "%OUT%\secret.key" (
    echo.
    echo  تحذير: لم يتم العثور على secret.key - شغّل البرنامج مرة واحدة اولاً.
    echo  WARNING: secret.key not found - run the program once first.
)
echo.
echo  تم النسخ / Backup done:
echo    %OUT%
echo.
pause
exit /b 0

:nodest
echo.
echo  المكان غير موجود / Folder not found: "%DEST%"
pause
exit /b 1
