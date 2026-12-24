@echo off
rem One-command update: backup, stop, git pull, dependencies, CSS, migrations, start, check.
rem Run it from the copy in %SCM_OPS%, not from the checkout: git pull may replace this file.
rem
rem What a failure does (the exit code is never 0 then):
rem   backup, git pull            nothing changed; the version that was running is started again.
rem   dependencies, CSS build     the code and its dependencies go back to the commit that was
rem                               running, and that version is started. No migration was applied.
rem   migrations                  the server is NOT started: the database may be changed in part.
rem                               The backup of step 1 and the commands to go back are printed.
rem "Server is up" is printed only for the version this run meant to install.
setlocal
if not defined SCM_APP set SCM_APP=%USERPROFILE%\club-manager
if not defined SCM_OPS set SCM_OPS=%USERPROFILE%\club-manager-ops
if not defined SCM_PORT set SCM_PORT=8100
set PATH=%USERPROFILE%\.local\bin;%PATH%
cd /d "%SCM_APP%" || exit /b 1

rem The commit that is running now: where a failed update goes back to.
set OLD=
for /f "delims=" %%C in ('git rev-parse HEAD') do set "OLD=%%C"
if not defined OLD goto no_version

echo [1/6] Backup
set "SCM_BACKUP_OUT=%TEMP%\scm-update-backup-%RANDOM%.txt"
uv run --no-dev python -m app.cli backup create > "%SCM_BACKUP_OUT%"
if errorlevel 1 goto backup_failed
type "%SCM_BACKUP_OUT%"
rem "Created <path> (<size>, <seconds> s)": the path may have spaces.
set BACKUP=
for /f "usebackq delims=" %%B in (`powershell -NoProfile -Command "if ((Get-Content -LiteralPath $env:SCM_BACKUP_OUT -Raw) -match 'Created (.+\.(zip|scmenc)) \(') { $Matches[1] }"`) do set "BACKUP=%%B"
del "%SCM_BACKUP_OUT%" >nul 2>&1
if not defined BACKUP goto backup_unnamed

echo [2/6] Stop server
call "%SCM_OPS%\stop.cmd"

echo [3/6] git pull
git pull --ff-only
if errorlevel 1 goto pull_failed
set NEW=
for /f "delims=" %%C in ('git rev-parse HEAD') do set "NEW=%%C"
if not defined NEW set "NEW=%OLD%"

echo [4/6] Dependencies and CSS
set "WHY=uv sync (dependencies)"
uv sync --no-dev
if errorlevel 1 goto back
set "WHY=the CSS build"
uv run --no-dev python scripts\tailwind.py build
if errorlevel 1 goto back

echo [5/6] Migrations
uv run --no-dev python -m app.cli db upgrade
if errorlevel 1 goto migration_failed

echo [6/6] Start server
call :start
if errorlevel 1 goto new_silent
if "%NEW%"=="%OLD%" echo Nothing new to install: version %NEW% is running. Server is up.
if not "%NEW%"=="%OLD%" echo Updated from %OLD% to %NEW%. Server is up.
exit /b 0


:no_version
echo UPDATE NOT STARTED: "git rev-parse HEAD" gave nothing in %SCM_APP%. Is it the checkout?
echo Nothing changed, the server keeps running.
exit /b 1

:backup_failed
type "%SCM_BACKUP_OUT%"
del "%SCM_BACKUP_OUT%" >nul 2>&1
echo UPDATE NOT STARTED: the backup failed. Nothing changed, the server keeps running.
exit /b 1

:backup_unnamed
echo UPDATE NOT STARTED: the backup did not say which file it made.
echo Nothing changed, the server keeps running.
exit /b 1

:pull_failed
echo.
echo UPDATE FAILED: git pull did not work. Nothing changed: the code, the dependencies and
echo the database are as they were. Starting the version that was running (%OLD%).
call :start
if errorlevel 1 goto old_silent
echo The version from before the update (%OLD%) is running again. It was NOT updated.
exit /b 1

:back
echo.
echo UPDATE FAILED at %WHY%. No migration was applied: the database is as it was.
echo Going back to the version that was running (%OLD%).
git reset --keep %OLD%
if errorlevel 1 goto back_failed
uv sync --no-dev
if errorlevel 1 goto back_failed
uv run --no-dev python scripts\tailwind.py build
if errorlevel 1 goto back_failed
call :start
if errorlevel 1 goto old_silent
echo.
echo UPDATE FAILED at %WHY%. Nothing changed: the version from before the update
echo (%OLD%) is running again. Remove the cause and run update.cmd once more.
exit /b 1

:back_failed
echo.
echo UPDATE FAILED at %WHY%, and the version that was running could not be put back.
echo The server is NOT started. The database was not changed. By hand, in %SCM_APP%:
echo   git reset --keep %OLD%
echo   uv sync --no-dev
echo   uv run --no-dev python scripts\tailwind.py build
echo   schtasks /Run /TN ClubManager
exit /b 1

:migration_failed
echo.
echo UPDATE FAILED: the migrations did not finish. The server is NOT started: the database
echo may be changed in part, and neither the new version nor the old one fits it for sure.
echo The backup made before this update:
echo   %BACKUP%
echo Either remove the cause (the error is above) and run update.cmd again, or go back to
echo the version that was running, with the data of that backup. In %SCM_APP%:
echo   git reset --keep %OLD%
echo   uv sync --no-dev
echo   uv run --no-dev python scripts\tailwind.py build
echo   uv run --no-dev python -m app.cli backup restore "%BACKUP%" --yes
echo   uv run --no-dev python -m app.cli db upgrade
echo   schtasks /Run /TN ClubManager
echo The restore keeps the present data in data\restore-previous-^<time^>. An encrypted
echo backup opens with the key on this PC (docs\backup-restore.md).
exit /b 1

:new_silent
echo.
echo UPDATE NOT CONFIRMED: version %NEW% is installed and its migrations are applied, but
echo the server did not answer in 60 s. See %SCM_OPS%\logs\server.log
echo The backup made before this update:
echo   %BACKUP%
exit /b 1

:old_silent
echo.
echo UPDATE FAILED, and the version that was running (%OLD%) did not answer in 60 s
echo after it was started again. See %SCM_OPS%\logs\server.log
exit /b 1


rem Start the scheduled task and wait until /healthz says the program is ready: 200 means
rem the server runs and its database is at the version of the code.
:start
schtasks /Run /TN ClubManager >nul
if errorlevel 1 exit /b 1
powershell -NoProfile -Command "for($i=0;$i -lt 30;$i++){try{$r=Invoke-WebRequest http://127.0.0.1:%SCM_PORT%/healthz -UseBasicParsing -TimeoutSec 3;if($r.StatusCode -eq 200){exit 0}}catch{};Start-Sleep 2};exit 1"
exit /b %ERRORLEVEL%
