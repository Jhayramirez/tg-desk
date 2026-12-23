@echo off
setlocal
cd /d "%~dp0"
title Telegram desk

set "PY="
where py >nul 2>&1 && set "PY=py"
if not defined PY (
  where python >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo Python is not installed.
  echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  pause
  exit /b 1
)

echo Installing the Telegram desk...
%PY% -m pip install --upgrade pip
if errorlevel 1 goto fail
%PY% -m pip install -r requirements.txt
if errorlevel 1 goto fail
%PY% -m playwright install chromium
if errorlevel 1 goto fail

echo Starting the desk...
echo Open http://127.0.0.1:8765 if you want the local desk page.
%PY% desk.py
echo.
echo The desk stopped.
pause
exit /b 0

:fail
echo Install failed. Check the messages above.
pause
exit /b 1
