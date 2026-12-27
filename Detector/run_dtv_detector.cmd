@echo off
setlocal
rem Launch the narrowband ATSC 1.0 TV pilot FFT meteor detector.
rem Usage: run_dtv_detector.cmd [channel 2|3|4|5|6] [gain_db] [threshold_db]
rem Defaults: channel=5 (WGBH Boston 76.31 MHz), gain=38, threshold=10.0
rem
rem Optional overrides (uncomment and set your own paths if not on PATH):
rem set "PY_EXE=C:\path\to\python.exe"
rem set "RTL_SDR_EXE=C:\path\to\rtl-sdr\rtl_sdr.exe"
rem set "METEOR_DATA_DIR=C:\path\to\observations"

set "CH=%~1"
if "%CH%"=="" set "CH=5"
set "GAIN=%~2"
if "%GAIN%"=="" set "GAIN=38"
set "THRESH=%~3"
if "%THRESH%"=="" set "THRESH=10.0"

set "TUNE="
if "%CH%"=="2" set "TUNE=54210000"
if "%CH%"=="3" set "TUNE=60210000"
if "%CH%"=="4" set "TUNE=66210000"
if "%CH%"=="5" set "TUNE=76210000"
if "%CH%"=="6" set "TUNE=82210000"
if "%TUNE%"=="" (
    echo Unsupported channel "%CH%". Use 2, 3, 4, 5, or 6.
    exit /b 1
)

if not defined PY_EXE (
    where py >nul 2>nul
    if not errorlevel 1 (set "PY_EXE=py") else (set "PY_EXE=python")
)
if not defined RTL_SDR_EXE set "RTL_SDR_EXE=rtl_sdr.exe"

set "DET_DIR=%~dp0"
for /f %%I in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set "STAMP=%%I"
if defined METEOR_DATA_DIR (
    set "DATADIR=%METEOR_DATA_DIR%\DTV_Ch%CH%_%STAMP%"
) else (
    set "DATADIR=%DET_DIR%..\Content\Data\DTV_Ch%CH%_%STAMP%"
)

rem Note: DTV sessions write to a timestamped DTV_Ch* subfolder.
rem Launch Unreal with -MeteorDataDir="<that folder>" to view DTV triggers live.
echo Output folder: "%DATADIR%"
echo Starting %RTL_SDR_EXE% at %TUNE% Hz (Ch %CH%), 1024000 S/s, gain %GAIN% dB, threshold +%THRESH% dB...
echo.

"%RTL_SDR_EXE%" -f %TUNE% -s 1024000 -g %GAIN% - | "%PY_EXE%" -B "%DET_DIR%meteor_detector_fft.py" --channel %CH% --gain-db %GAIN% --threshold-db %THRESH% --save-iq --data-dir "%DATADIR%"
set "DET_ERR=%ERRORLEVEL%"
exit /b %DET_ERR%
