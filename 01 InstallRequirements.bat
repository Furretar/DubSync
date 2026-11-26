@echo off
rem Installs the Python packages DubSync needs. ffmpeg and MKVToolNix (mkvmerge) must also be installed and on PATH.
cd /d "%~dp0"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
rem "DubSync" shortcut: starts the window with pythonw, so no console window flashes up
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0tools\make_shortcut.ps1"
pause
