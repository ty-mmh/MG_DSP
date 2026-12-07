@echo off
setlocal
cd /d "%~dp0"
if not exist ".venv\Scripts\python.exe" (
  python -m venv .venv || goto failed
)
".venv\Scripts\python.exe" -c "import numpy, scipy.signal, sounddevice, matplotlib, tkinter" >nul 2>&1
if errorlevel 1 (
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto failed
)
where ffmpeg >nul 2>&1 || goto media
where ffprobe >nul 2>&1 || goto media
".venv\Scripts\python.exe" -m lab
if errorlevel 1 goto failed
exit /b 0
:media
echo Install FFmpeg and add ffmpeg.exe and ffprobe.exe to PATH. See README.md.
:failed
pause
exit /b 1
