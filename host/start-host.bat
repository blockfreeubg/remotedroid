@echo off
rem ===========================================================================
rem  RemoteDroid broadcaster launcher for Windows.
rem
rem  Double-click this file, or run it from a terminal with any host.py option:
rem      start-host.bat --code MY-LONG-SECRET-CODE --max-viewers 1
rem
rem  To control programs that run as administrator (Task Manager, installers),
rem  right-click this file and choose "Run as administrator".
rem
rem  Uses the "py -3" launcher when available, otherwise "python".
rem  Requires Python 3.8 or newer: https://www.python.org/downloads/
rem ===========================================================================
setlocal EnableExtensions DisableDelayedExpansion
title RemoteDroid host

set "RD_HOST_PY=%~dp0host.py"
set "RD_EXIT=1"
if exist "%RD_HOST_PY%" goto find_python
echo [RemoteDroid] Cannot find "%RD_HOST_PY%".
echo [RemoteDroid] Keep start-host.bat in the same folder as host.py.
goto fail

:find_python
set "RD_PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
if "%ERRORLEVEL%"=="0" set "RD_PY=py -3"
if defined RD_PY goto run
python -c "import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)" >nul 2>&1
if "%ERRORLEVEL%"=="0" set "RD_PY=python"
if defined RD_PY goto run

echo [RemoteDroid] Python 3.8 or newer was not found (tried "py -3" and "python").
echo [RemoteDroid] Install it from https://www.python.org/downloads/
echo [RemoteDroid] then run this file again.
set "RD_EXIT=9009"
goto fail

:run
echo [RemoteDroid] Starting host.py with: %RD_PY%
%RD_PY% "%RD_HOST_PY%" %*
set "RD_EXIT=%ERRORLEVEL%"
rem 0 = normal exit; 130 and -1073741510 (0xC000013A) = stopped with Ctrl+C.
if "%RD_EXIT%"=="0" goto done
if "%RD_EXIT%"=="130" goto done
if "%RD_EXIT%"=="-1073741510" goto done
echo.
echo [RemoteDroid] host.py stopped with error code %RD_EXIT%.
goto fail

:done
endlocal & exit /b %RD_EXIT%

:fail
echo.
echo [RemoteDroid] Read the messages above. Press any key to close this window.
pause >nul
endlocal & exit /b %RD_EXIT%
