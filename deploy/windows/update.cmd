@echo off
rem One-command update: backup, stop, git pull, dependencies, CSS, migrations, start, check.
rem Run it from the copy in %SCM_OPS%, not from the checkout: git pull may replace this file.
rem
rem   update.cmd                  the newest main
rem   update.cmd v1.5.1           this release
rem   update.cmd v1.5.1 SHA       this release, only if its tag is this full commit (40 digits)
rem
rem What a failure does (the exit code is never 0 then):
rem   tag or commit not right     nothing changed, the server was not touched.
rem   the server does not stop    nothing changed: no git pull, no migration. What runs is said;
rem                               a server that did stop is started again.
rem   backup, git pull            nothing changed; the version that was running is started again.
rem   dependencies, CSS build     the code and its dependencies go back to the commit that was
rem                               running, and that version is started. No migration was applied.
rem   migrations                  the server is NOT started: the database may be changed in part.
rem                               The backup of step 1 and the commands to go back are printed.
rem From step 2 until the start the scheduled task is switched off, so that it cannot start
rem the server in the middle; after failed migrations it stays off, also after a restart of
rem the PC. If this window was closed half way, run update.cmd again.
rem "Server is up" is printed only for the version this run meant to install, answering from a
rem process that was started by this run.
setlocal
if not defined SCM_APP set SCM_APP=%USERPROFILE%\club-manager
if not defined SCM_OPS set SCM_OPS=%USERPROFILE%\club-manager-ops
if not defined SCM_PORT set SCM_PORT=8100
if not defined SCM_TASK set SCM_TASK=ClubManager
set PATH=%USERPROFILE%\.local\bin;%PATH%
cd /d "%SCM_APP%" || exit /b 1
rem server.ps1 beside this file does the stop and the checks of the process.
set "HELPER=%~dp0server.ps1"
if not exist "%HELPER%" copy /y "%SCM_APP%\deploy\windows\server.ps1" "%HELPER%" >nul 2>&1
if not exist "%HELPER%" goto no_helper

rem The commit that is running now: where a failed update goes back to.
set OLD=
for /f "delims=" %%C in ('git rev-parse HEAD') do set "OLD=%%C"
if not defined OLD goto no_version

rem The release that was asked for, checked while nothing is touched yet.
set "TAG=%~1"
set "SHA=%~2"
set TARGET=
if not defined TAG goto backup
powershell -NoProfile -Command "if ($env:TAG -cnotmatch '^v\d+\.\d+\.\d+([.-][0-9A-Za-z.-]+)?$' -or ($env:SHA -and $env:SHA -notmatch '^[0-9a-f]{40}$')) { exit 1 }"
if errorlevel 1 goto bad_arguments
rem A tag that is here already and was moved on the server is refused by git.
git fetch origin "refs/tags/%TAG%:refs/tags/%TAG%"
if errorlevel 1 goto no_tag
for /f "delims=" %%C in ('git rev-list -n 1 "refs/tags/%TAG%"') do set "TARGET=%%C"
if not defined TARGET goto no_tag
if defined SHA if /i not "%SHA%"=="%TARGET%" goto wrong_commit
git merge-base --is-ancestor %OLD% %TARGET%
if errorlevel 1 goto not_ahead

:backup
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
rem 0: the task was on; 3: it was off already (failed migrations), then no failure starts it.
set HELD=1
call :server hold
if errorlevel 3 set HELD=0
if errorlevel 4 goto hold_failed
if errorlevel 3 goto stop
if errorlevel 1 goto hold_failed
:stop
call :server stop
if errorlevel 1 goto stop_failed

echo [3/6] git pull
if defined TARGET goto release
git pull --ff-only
if errorlevel 1 goto pull_failed
goto pulled
:release
git merge --ff-only %TARGET%
if errorlevel 1 goto pull_failed
:pulled
set NEW=
for /f "delims=" %%C in ('git rev-parse HEAD') do set "NEW=%%C"
if not defined NEW set "NEW=%OLD%"
set "WHY=the check of the installed commit"
if defined TARGET if not "%NEW%"=="%TARGET%" goto back

echo [4/6] Dependencies and CSS
set "WHY=uv sync (dependencies)"
uv sync --no-dev
if errorlevel 1 goto back
set "WHY=the CSS build"
uv run --no-dev python scripts\tailwind.py build
if errorlevel 1 goto back

echo [5/6] Migrations
rem Minutes have passed: once more, no old server may work while the database changes.
set "WHY=the check that no server runs"
call :server stop
if errorlevel 1 goto back
uv run --no-dev python -m app.cli db upgrade
if errorlevel 1 goto migration_failed

echo [6/6] Start server
call :start
if errorlevel 1 goto new_silent
if defined TARGET echo This is %TAG%.
if "%NEW%"=="%OLD%" echo Nothing new to install: version %NEW% is running. Server is up.
if not "%NEW%"=="%OLD%" echo Updated from %OLD% to %NEW%. Server is up.
exit /b 0


:no_version
echo UPDATE NOT STARTED: "git rev-parse HEAD" gave nothing in %SCM_APP%. Is it the checkout?
echo Nothing changed, the server was not touched.
exit /b 1

:no_helper
echo UPDATE NOT STARTED: server.ps1 is missing. Copy it from deploy\windows to %~dp0
echo Nothing changed, the server was not touched.
exit /b 1

:bad_arguments
echo UPDATE NOT STARTED. Usage: update.cmd [vX.Y.Z [full commit SHA, 40 digits]]
echo Nothing changed, the server was not touched.
exit /b 1

:no_tag
echo UPDATE NOT STARTED: the tag %TAG% could not be fetched (the error is above).
echo Nothing changed, the server was not touched.
exit /b 1

:wrong_commit
echo UPDATE NOT STARTED: the tag %TAG% is another commit than expected.
echo   expected %SHA%
echo   the tag  %TARGET%
echo Nothing changed, the server was not touched.
exit /b 1

:not_ahead
echo UPDATE NOT STARTED: %TAG% (%TARGET%) does not come after
echo the installed version (%OLD%). An older version needs the backup of
echo its time: docs\backup-restore.md. Nothing changed, the server was not touched.
exit /b 1

:hold_failed
echo.
echo UPDATE NOT STARTED: the scheduled task %SCM_TASK% could not be switched off.
echo Nothing changed: the code, the dependencies and the database are as they were.
call :server status
exit /b 1

:stop_failed
echo.
echo UPDATE FAILED: the server could not be stopped (the reason is above). Nothing changed:
echo the code (%OLD%), the dependencies and the database are as they were.
if "%HELD%"=="1" call :server release
call :server status
rem 3: it did stop in the end.
if not errorlevel 3 exit /b 1
if errorlevel 4 exit /b 1
if "%HELD%"=="0" goto stays_off
echo Starting the version that was running.
call :start
if errorlevel 1 goto old_silent
echo The version from before the update (%OLD%) is running again. It was NOT updated.
exit /b 1

:stays_off
echo The task %SCM_TASK% was switched off before this update (failed migrations?), so the
echo server is NOT started. Remove the cause and run update.cmd again.
exit /b 1

:backup_failed
type "%SCM_BACKUP_OUT%"
del "%SCM_BACKUP_OUT%" >nul 2>&1
echo UPDATE NOT STARTED: the backup failed. Nothing changed, the server was not touched.
exit /b 1

:backup_unnamed
echo UPDATE NOT STARTED: the backup did not say which file it made.
echo Nothing changed, the server was not touched.
exit /b 1

:pull_failed
echo.
echo UPDATE FAILED: git pull did not work. Nothing changed: the code, the dependencies and
echo the database are as they were.
if "%HELD%"=="0" goto stays_off
echo Starting the version that was running (%OLD%).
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
if "%HELD%"=="0" goto stays_off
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
echo   schtasks /Change /TN %SCM_TASK% /ENABLE
echo   schtasks /Run /TN %SCM_TASK%
exit /b 1

:migration_failed
echo.
echo UPDATE FAILED: the migrations did not finish. The server is NOT started: the database
echo may be changed in part, and neither the new version nor the old one fits it for sure.
echo The task %SCM_TASK% is switched off, so it does not start by itself either.
echo The backup made before this update:
echo   %BACKUP%
echo Either remove the cause (the error is above) and run update.cmd again, or go back to
echo the version that was running, with the data of that backup. In %SCM_APP%:
echo   git reset --keep %OLD%
echo   uv sync --no-dev
echo   uv run --no-dev python scripts\tailwind.py build
echo   uv run --no-dev python -m app.cli backup restore "%BACKUP%" --yes
echo   uv run --no-dev python -m app.cli db upgrade
echo   schtasks /Change /TN %SCM_TASK% /ENABLE
echo   schtasks /Run /TN %SCM_TASK%
echo The restore keeps the present data in data\restore-previous-^<time^>. An encrypted
echo backup opens with the key on this PC (docs\backup-restore.md).
exit /b 1

:new_silent
echo.
echo UPDATE NOT CONFIRMED: version %NEW% is installed and its migrations are applied, but
echo it was not confirmed that this version answers (the reason is above). See %SCM_OPS%\logs\server.log
echo The backup made before this update:
echo   %BACKUP%
exit /b 1

:old_silent
echo.
echo UPDATE FAILED, and it was not confirmed that the version that was running
echo (%OLD%) answers after it was started again. See %SCM_OPS%\logs\server.log
call :server status
exit /b 1


rem Start the scheduled task and wait until the program is ready: /healthz says 200 (the
rem server runs and its database is at the version of the code), and the process that listens
rem was started now, so it is not an old one that is still there.
:start
set SINCE=
for /f %%T in ('powershell -NoProfile -Command "[DateTime]::UtcNow.Ticks"') do set "SINCE=%%T"
if not defined SINCE exit /b 1
call :server release
if errorlevel 1 exit /b 1
schtasks /Run /TN "%SCM_TASK%" >nul
if errorlevel 1 exit /b 1
call :server confirm -Since %SINCE%
exit /b %ERRORLEVEL%

:server
powershell -NoProfile -ExecutionPolicy Bypass -File "%HELPER%" %*
exit /b %ERRORLEVEL%
