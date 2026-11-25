@echo off
rem Extracts the burned-in subtitles of every video in this folder to output\<video>.srt.
rem Finished videos are skipped, so it can be stopped and run again.
cd /d "%~dp0"
python "..\tools\hsocr_batch.py" . output --workers 3
pause
