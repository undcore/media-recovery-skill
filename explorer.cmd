@echo off
setlocal
python -X utf8 -B "%~dp0.agents\skills\media-recovery\scripts\explorer.py"
if errorlevel 1 (
    echo Check that Python 3.10 or newer with Tk is available as python.
    pause
    exit /b 1
)
