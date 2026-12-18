@echo off
setlocal
rem Run pre-flight 75-second scan across ATSC Low-VHF channels 2-6 (1.024 MS/s).
set "PYTHONEXE=python"
set "SCANNER=%~dp0scan_dtv_pilots.py"
"%PYTHONEXE%" -B "%SCANNER%" %*
set "SCAN_ERR=%ERRORLEVEL%"
echo.
if not "%SCAN_ERR%"=="0" echo Scan exited with error code %SCAN_ERR%.
pause
exit /b %SCAN_ERR%
