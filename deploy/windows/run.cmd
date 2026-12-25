@echo off
rem Club-Manager on Windows without Docker: apply migrations, then serve on 127.0.0.1:8100.
rem Started at system startup by the scheduled task "ClubManager" (docs/deployment.md,
rem "Windows PC with Tailscale Funnel"). Copy deploy\windows\*.cmd to %OPS% first.
rem
rem When the migrations fail the server is NOT started: the code would run on a database
rem of another version. The task tries again every minute, so each try leaves one line in
rem server.log; what the migrations said is in upgrade.log, written anew by every try.
rem The same when the port is taken: an old server may still work on this database, and the
rem migrations must not run under it (stop.cmd ends it). That server holds server.log, so
rem this line goes to upgrade.log.
rem
rem update-pending.txt (update.cmd) stands for "the code and the database may be of two
rem versions". Whoever starts this file and however: before the migrations it is written there
rem that they began, and once they succeeded the two fit, so the file is put aside
rem (update-last.txt, only to look at). An update never goes back past that point.
if not defined SCM_APP set "SCM_APP=%USERPROFILE%\club-manager"
if not defined SCM_OPS set "SCM_OPS=%USERPROFILE%\club-manager-ops"
if not defined SCM_PORT set "SCM_PORT=8100"
set "LOG=%SCM_OPS%\logs\server.log"
set "UPLOG=%SCM_OPS%\logs\upgrade.log"
set "PENDING=%SCM_OPS%\update-pending.txt"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
if not exist "%SCM_OPS%\logs" mkdir "%SCM_OPS%\logs"
cd /d "%SCM_APP%" || exit /b 1
rem Keep one previous log once the current one passes 20 MB.
if exist "%LOG%" for %%F in ("%LOG%") do if %%~zF GTR 20000000 move /y "%LOG%" "%SCM_OPS%\logs\server.prev.log" >nul
netstat -ano -p TCP | findstr /r /c:"TCP  *127\.0\.0\.1:%SCM_PORT%  *0\.0\.0\.0:0 " >nul
if "%ERRORLEVEL%"=="0" goto port_taken
if not exist "%PENDING%" goto upgrade
findstr /b /c:"SCMUP_DIRTY=1" "%PENDING%" >nul
if "%ERRORLEVEL%"=="0" goto upgrade
>>"%PENDING%" echo SCMUP_DIRTY=1
rem "echo" leaves the code of the line before it: look whether the mark is there.
findstr /b /c:"SCMUP_DIRTY=1" "%PENDING%" >nul
if not "%ERRORLEVEL%"=="0" goto pending_stuck
:upgrade
uv run --no-dev python -m app.cli db upgrade > "%UPLOG%" 2>&1
rem Not "if errorlevel 1": the code of a program that crashed is negative.
if not "%ERRORLEVEL%"=="0" goto upgrade_failed
if exist "%PENDING%" move /y "%PENDING%" "%SCM_OPS%\update-last.txt" >nul
if exist "%PENDING%" goto pending_stuck
echo ===== %DATE% %TIME% start >> "%LOG%"
type "%UPLOG%" >> "%LOG%"
uv run --no-dev uvicorn app.main:create_app --factory --host 127.0.0.1 --port %SCM_PORT% --proxy-headers --forwarded-allow-ips=127.0.0.1 >> "%LOG%" 2>&1
exit /b %ERRORLEVEL%

:upgrade_failed
echo ===== %DATE% %TIME% NOT STARTED: the migrations failed (db upgrade), see "%UPLOG%" >> "%LOG%"
exit /b 1

:port_taken
echo ===== %DATE% %TIME% NOT STARTED: port %SCM_PORT% is taken, maybe by an old server: stop.cmd > "%UPLOG%"
exit /b 1

:pending_stuck
echo ===== %DATE% %TIME% NOT STARTED: cannot write or move "%PENDING%" > "%UPLOG%"
exit /b 1
