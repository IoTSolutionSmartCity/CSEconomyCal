@echo off
cd /d "%~dp0"
py -3 install_gsi.py
if errorlevel 1 python install_gsi.py
pause
