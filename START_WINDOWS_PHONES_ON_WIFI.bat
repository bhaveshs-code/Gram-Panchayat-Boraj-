@echo off
title Gram Panchayat Boraj - website server (phones on Wi-Fi)
cd /d "%~dp0"
set HOST=0.0.0.0
set PY=
where py >nul 2>nul
if %errorlevel%==0 set PY=py -3
if not defined PY (
  where python >nul 2>nul
  if %errorlevel%==0 set PY=python
)
if not defined PY goto nopython

echo Checking everything is ready...
%PY% server.py check
if errorlevel 1 goto problem

start "" cmd /c "timeout /t 3 >nul & start http://127.0.0.1:8000"
echo.
echo ================================================================
echo  The website is starting. Your browser will open by itself.
echo  ON YOUR PHONE: connect to the SAME Wi-Fi, then type the address
echo  shown below after "Phones on the SAME Wi-Fi can open".
echo  If Windows asks about the firewall, click ALLOW.
echo  KEEP THIS WINDOW OPEN while the website is in use.
echo  Closing this window stops the website.
echo  FIRST TIME ONLY: write down the ADMIN PASSWORD shown below.
echo ================================================================
echo.
%PY% server.py
echo.
echo The website has stopped.
pause
exit /b 0

:nopython
echo.
echo Python is not installed on this computer.
echo 1. Open https://www.python.org/downloads/ and download Python.
echo 2. In the installer TICK the box "Add python.exe to PATH", then Install.
echo 3. Run this file again.
echo.
pause
exit /b 1

:problem
echo.
echo Please fix the problem shown above (lines starting with FAIL), then run this file again.
echo If the Microsoft Store opened, install Python from https://www.python.org/downloads/ instead.
echo.
pause
exit /b 1
