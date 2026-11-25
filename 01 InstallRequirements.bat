@echo off
rem Installs the Python packages DubSync needs. ffmpeg and MKVToolNix (mkvmerge) must also be installed and on PATH.
cd /d "%~dp0"
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
pause
