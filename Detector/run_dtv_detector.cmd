@echo off
setlocal
rem Launch Option-A narrowband ATSC pilot FFT meteor detector.
rem Usage: run_dtv_detector.cmd [channel 2|3|4|5|6] [gain_db] [threshold_db]
rem Defaults: channel=5 (WGBH Boston 76.31 MHz), gain=38, threshold=10.0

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

for /f %%I in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd_HHmmss"') do set "STAMP=%%I"
set "PYTHONEXE=python"
set "DETECTOR=%~dp0meteor_detector_fft.py"
set "DATADIR=%USERPROFILE%\MeteorObservations\DTV_Ch%CH%_%STAMP%"

echo Output folder: "%DATADIR%"
echo Starting rtl_sdr.exe at %TUNE% Hz (Ch %CH%), 1024000 S/s, gain %GAIN% dB, threshold +%THRESH% dB...
echo.

pushd "C:\path\to\rtl-sdr" || exit /b 1
rtl_sdr.exe -f %TUNE% -s 1024000 -g %GAIN% - | "%PYTHONEXE%" -B "%DETECTOR%" --channel %CH% --gain-db %GAIN% --threshold-db %THRESH% --save-iq --data-dir "%DATADIR%"
set "DET_ERR=%ERRORLEVEL%"
popd
exit /b %DET_ERR%
