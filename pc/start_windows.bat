@echo off
setlocal
cd /d "%~dp0"
title CS Economy
echo Installing CS2 GSI cfg...
py -3 install_gsi.py
if errorlevel 1 python install_gsi.py
echo.
echo Starting CS Economy...
echo Allow Python through Windows Firewall if the screen cannot connect.
echo.
py -3 cseconomy_pc.py
if errorlevel 1 python cseconomy_pc.py
pause
