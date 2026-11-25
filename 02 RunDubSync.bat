@echo off
rem Opens the DubSync window: sync a dub (audio + subtitles) onto another release, burned-in subtitle extraction included.
cd /d "%~dp0"
python -m dubsync gui
