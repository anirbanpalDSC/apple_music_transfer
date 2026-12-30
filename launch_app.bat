@echo off
setlocal
cd /d "%~dp0"
set PORT=8765
set "PY=python"
if exist "%USERPROFILE%\anaconda3\python.exe" set "PY=%USERPROFILE%\anaconda3\python.exe"
rem If the app is already running, just open the browser tab.
netstat -ano | findstr /R /C:":%PORT% .*LISTENING" >nul
if %errorlevel%==0 (
    start "" "http://localhost:%PORT%"
    exit /b 0
)
"%PY%" -m streamlit run apple_music_transfer.py --server.port %PORT% --browser.gatherUsageStats false >> launcher.log 2>&1
