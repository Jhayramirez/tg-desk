@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
title Telegram desk

call :find_python
if not defined PYEXE (
  echo Python is missing or Windows is pointing at the Microsoft Store shortcut.
  echo Installing Python automatically...
  call :install_python
  call :find_python
)
if not defined PYEXE (
  echo Python could not be installed automatically.
  echo Install it from https://www.python.org/downloads/ and tick "Add python.exe to PATH".
  pause
  exit /b 1
)

echo Using Python: %PYEXE% %PYARGS%
echo Installing the Telegram desk...
call :py -m pip install --upgrade pip
if errorlevel 1 goto fail
call :py -m pip install -r requirements.txt
if errorlevel 1 goto fail
call :py -m playwright install chromium
if errorlevel 1 goto fail

echo Starting the desk...
echo Open http://127.0.0.1:8765 if you want the local desk page.
call :py desk.py
echo.
echo The desk stopped.
pause
exit /b 0

:fail
echo Install failed. Check the messages above.
pause
exit /b 1

:py
if defined PYARGS (
  "%PYEXE%" %PYARGS% %*
) else (
  "%PYEXE%" %*
)
exit /b %ERRORLEVEL%

:find_python
set "PYEXE="
set "PYARGS="

py -3 -c "import sys" >nul 2>&1
if not errorlevel 1 (
  set "PYEXE=py"
  set "PYARGS=-3"
  goto :eof
)

python -c "import sys" >nul 2>&1
if not errorlevel 1 (
  for /f "delims=" %%I in ('python -c "import sys; print(sys.executable)" 2^>nul') do set "PYEXE=%%I"
  if defined PYEXE goto :eof
)

python3 -c "import sys" >nul 2>&1
if not errorlevel 1 (
  for /f "delims=" %%I in ('python3 -c "import sys; print(sys.executable)" 2^>nul') do set "PYEXE=%%I"
  if defined PYEXE goto :eof
)

for /d %%D in ("%LocalAppData%\Programs\Python\Python3*") do (
  if exist "%%D\python.exe" (
    "%%D\python.exe" -c "import sys" >nul 2>&1
    if not errorlevel 1 (
      set "PYEXE=%%D\python.exe"
      goto :eof
    )
  )
)

for /d %%D in ("%ProgramFiles%\Python3*") do (
  if exist "%%D\python.exe" (
    "%%D\python.exe" -c "import sys" >nul 2>&1
    if not errorlevel 1 (
      set "PYEXE=%%D\python.exe"
      goto :eof
    )
  )
)

for /d %%D in ("%ProgramFiles(x86)%\Python3*") do (
  if exist "%%D\python.exe" (
    "%%D\python.exe" -c "import sys" >nul 2>&1
    if not errorlevel 1 (
      set "PYEXE=%%D\python.exe"
      goto :eof
    )
  )
)
goto :eof

:install_python
where winget >nul 2>&1
if not errorlevel 1 (
  echo Installing Python with winget...
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
  if not errorlevel 1 goto :eof
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
  if not errorlevel 1 goto :eof
)

echo Downloading the official Python installer...
set "PYSETUP=%TEMP%\python-desk-setup.exe"
powershell -NoProfile -ExecutionPolicy Bypass -Command "Invoke-WebRequest -Uri 'https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe' -OutFile '%PYSETUP%'"
if errorlevel 1 goto :eof
if not exist "%PYSETUP%" goto :eof
echo Running the Python installer...
"%PYSETUP%" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_pip=1 Include_test=0
goto :eof
