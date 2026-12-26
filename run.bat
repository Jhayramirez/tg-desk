@echo off
setlocal EnableDelayedExpansion
cd /d "%~dp0"
if not defined DESK_SCRIPT set "DESK_SCRIPT=desk.py"
title %DESK_SCRIPT%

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
call :prepare_portable
echo Installing the Telegram desk...
call :py -m pip install --upgrade pip
if errorlevel 1 goto fail
call :py -m pip install -r requirements.txt
if errorlevel 1 goto fail
call :py -m playwright install chromium
if errorlevel 1 goto fail

echo Starting %DESK_SCRIPT%...
if "%DESK_SCRIPT%"=="desk.py" echo Open http://127.0.0.1:8765 if you want the local desk page.
call :py %DESK_SCRIPT%
echo.
echo %DESK_SCRIPT% stopped.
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

call :try_python "%~dp0.python\python.exe"
if defined PYEXE goto :eof

py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if not errorlevel 1 (
  set "PYEXE=py"
  set "PYARGS=-3"
  goto :eof
)

for %%P in (python python3) do (
  %%P -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
  if not errorlevel 1 (
    for /f "delims=" %%I in ('%%P -c "import sys; print(sys.executable)" 2^>nul') do (
      echo %%I | find /i "\WindowsApps\" >nul
      if errorlevel 1 (
        set "PYEXE=%%I"
        goto :eof
      )
    )
  )
)

for /d %%D in ("%~dp0.python" "%LocalAppData%\Programs\Python\Python3*" "%LocalAppData%\Python\pythoncore-*" "%ProgramFiles%\Python3*" "%ProgramFiles(x86)%\Python3*" "C:\Python3*") do (
  call :try_python "%%~D\python.exe"
  if defined PYEXE goto :eof
)
goto :eof

:try_python
if not exist "%~1" goto :eof
"%~1" -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)" >nul 2>&1
if errorlevel 1 goto :eof
set "PYEXE=%~1"
set "PYARGS="
goto :eof

:install_python
where winget >nul 2>&1
if not errorlevel 1 (
  echo Installing Python with winget...
  winget install -e --id Python.Python.3.12 --scope user --accept-package-agreements --accept-source-agreements
  call :find_python
  if defined PYEXE goto :eof
  winget install -e --id Python.Python.3.12 --accept-package-agreements --accept-source-agreements
  call :find_python
  if defined PYEXE goto :eof
)

echo Downloading the official Python installer...
set "PYSETUP=%TEMP%\python-desk-setup.exe"
call :download "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe" "%PYSETUP%"
if exist "%PYSETUP%" (
  echo Running the Python installer...
  "%PYSETUP%" /quiet InstallAllUsers=0 PrependPath=1 Include_launcher=1 Include_pip=1 Include_test=0
  call :find_python
  if defined PYEXE goto :eof
)

echo Windows blocked the Python installer. Setting up a local Python in this folder...
call :install_portable
goto :eof

:install_portable
set "PYDIR=%~dp0.python"
set "PYZIP=%TEMP%\python-desk-embed.zip"
set "GETPIP=%TEMP%\python-desk-get-pip.py"
call :download "https://www.python.org/ftp/python/3.12.10/python-3.12.10-embed-amd64.zip" "%PYZIP%"
if not exist "%PYZIP%" goto :eof
if exist "%PYDIR%" rmdir /s /q "%PYDIR%"
mkdir "%PYDIR%" >nul 2>&1
powershell -NoProfile -ExecutionPolicy Bypass -Command "Expand-Archive -LiteralPath '%PYZIP%' -DestinationPath '%PYDIR%' -Force"
if not exist "%PYDIR%\python.exe" goto :eof
call :prepare_portable
if errorlevel 1 goto :eof
call :download "https://bootstrap.pypa.io/get-pip.py" "%GETPIP%"
if not exist "%GETPIP%" goto :eof
"%PYDIR%\python.exe" "%GETPIP%" --no-warn-script-location
goto :eof

:prepare_portable
if not exist "%~dp0.python\python.exe" goto :eof
powershell -NoProfile -ExecutionPolicy Bypass -Command "$pth = Get-ChildItem -LiteralPath '%~dp0.python' -Filter 'python*._pth' | Select-Object -First 1; if (-not $pth) { exit 1 }; $lines = @(Get-Content -LiteralPath $pth.FullName); $lines = $lines | ForEach-Object { if ($_ -match '^\s*#\s*import site\s*$') { 'import site' } else { $_ } }; foreach ($need in @('Lib\site-packages','..','import site')) { if ($lines -notcontains $need) { $lines += $need } }; Set-Content -LiteralPath $pth.FullName -Value $lines"
goto :eof

:download
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12; Invoke-WebRequest -Uri '%~1' -OutFile '%~2'"
goto :eof
