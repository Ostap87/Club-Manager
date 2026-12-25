@echo off
rem Stop Club-Manager: end the scheduled task and the server on 127.0.0.1:%SCM_PORT%, and wait
rem until the process is gone and the port is free (up to 30 s).
rem Exit code 0: stopped, or it did not run. Anything else: NOT stopped, the reason is printed
rem (another program on the port, no rights to end the server, it does not end). A program
rem that is not Club-Manager is never ended. The work is done by server.ps1 beside this file.
setlocal
if not defined SCM_APP set "SCM_APP=%USERPROFILE%\club-manager"
if not defined SCM_PORT set "SCM_PORT=8100"
set "HELPER=%~dp0server.ps1"
if not exist "%HELPER%" set "HELPER=%SCM_APP%\deploy\windows\server.ps1"
if not exist "%HELPER%" goto no_helper
powershell -NoProfile -ExecutionPolicy Bypass -File "%HELPER%" stop
exit /b %ERRORLEVEL%

:no_helper
echo NOT STOPPED: server.ps1 is missing. Copy it from deploy\windows to "%~dp0"
exit /b 1
