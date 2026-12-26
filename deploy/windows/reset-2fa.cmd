@echo off
rem Two-step sign-in off for one account, when the phone and the recovery codes are lost.
rem Runs only on the computer of the server; the change is written to the change log.
rem Usage: reset-2fa.cmd LOGIN
setlocal
if "%~1"=="" (echo Usage: reset-2fa.cmd LOGIN & exit /b 1)
if not defined SCM_APP if exist "%~dp0..\..\pyproject.toml" for %%I in ("%~dp0..\..") do set "SCM_APP=%%~fI"
if not defined SCM_APP set "SCM_APP=%USERPROFILE%\club-manager"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
cd /d "%SCM_APP%" || exit /b 1
uv run --frozen --no-dev python -m app.cli reset-2fa --username "%~1"
