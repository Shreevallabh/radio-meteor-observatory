@echo off
setlocal
rem Run pre-flight 75-second scan across ATSC Low-VHF channels 2-6 (1.024 MS/s).
rem
rem Optional overrides (uncomment and set your own paths if not on PATH):
rem set "PY_EXE=C:\path\to\python.exe"
rem set "RTL_SDR_EXE=C:\path\to\rtl-sdr\rtl_sdr.exe"
rem set "METEOR_DATA_DIR=C:\path\to\observations"

if not defined PY_EXE (
    where py >nul 2>nul
    if not errorlevel 1 (set "PY_EXE=py") else (set "PY_EXE=python")
)

set "SCANNER=%~dp0scan_dtv_pilots.py"
"%PY_EXE%" -B "%SCANNER%" %*
set "SCAN_ERR=%ERRORLEVEL%"
echo.
if not "%SCAN_ERR%"=="0" echo Scan exited with error code %SCAN_ERR%.
pause
exit /b %SCAN_ERR%
