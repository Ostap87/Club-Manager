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
rem   the new version is silent   the same commands are printed.
rem From step 2 until the start the scheduled task is switched off, so that it cannot start
rem the server in the middle; after failed migrations it stays off, also after a restart of
rem the PC. If this window was closed half way, run update.cmd again: update-pending.txt in
rem %SCM_OPS% is there while the code and the database may be of two versions. It keeps the
rem commit and the backup from before the FIRST try, so that every later try goes back to them
rem and not to a half-changed state. run.cmd deletes it when its migrations succeeded and adds
rem what it said to update-last.txt.
rem
rem A step failed when its code is not 0. "if errorlevel 1" is not enough: the code of a
rem program that crashed or was interrupted is negative. "set" changes the code, too.
rem "Server is up" is printed only for the version this run meant to install, answering from a
rem process that was started by this run.
setlocal
if not defined SCM_APP set "SCM_APP=%USERPROFILE%\club-manager"
if not defined SCM_OPS set "SCM_OPS=%USERPROFILE%\club-manager-ops"
if not defined SCM_PORT set "SCM_PORT=8100"
if not defined SCM_TASK set "SCM_TASK=ClubManager"
set "PATH=%USERPROFILE%\.local\bin;%PATH%"
set "HERE=%~dp0"

rem One update at a time: the open file is the lock. Windows closes it with the last process
rem of this update, however that ends.
set ENTERED=
call :update %* 9>>"%SCM_OPS%\update.lock"
if defined ENTERED exit /b %ERRORLEVEL%
echo UPDATE NOT STARTED: another update.cmd is working now (or "%SCM_OPS%" cannot be written).
echo Wait until it ends. This one changed nothing.
exit /b 1


:update
set ENTERED=1
cd /d "%SCM_APP%" || exit /b 1
rem server.ps1 beside this file does the stop and the checks of the process.
set "HELPER=%HERE%server.ps1"
if not exist "%HELPER%" copy /y "%SCM_APP%\deploy\windows\server.ps1" "%HELPER%" >nul 2>&1
if not exist "%HELPER%" goto no_helper

set HEAD=
for /f "delims=" %%C in ('git rev-parse HEAD') do set "HEAD=%%C"
if not defined HEAD goto no_version

rem What an update that did not end left behind: where it goes back to (OLD, BACKUP and WHEN
rem that was made), whether the task was on (HELD), and whether migrations had begun (DIRTY).
set "PENDING=%SCM_OPS%\update-pending.txt"
set SCMUP_OLD=
set SCMUP_BACKUP=
set SCMUP_WHEN=
set SCMUP_HELD=
set SCMUP_DIRTY=
set RESUMED=
set WASHELD=
if not exist "%PENDING%" goto fresh
attrib -r "%PENDING%"
for /f "usebackq delims=" %%L in ("%PENDING%") do set "%%L"
if not defined SCMUP_OLD goto pending_bad
if not defined SCMUP_BACKUP goto pending_bad
if not defined SCMUP_HELD goto pending_bad
set RESUMED=1
call :server healthy
if not "%ERRORLEVEL%"=="0" goto unfinished
rem A version runs on a database that fits it: that update is over.
set "WASHELD=%SCMUP_HELD%"
set RESUMED=
set SCMUP_DIRTY=
del "%PENDING%"
:fresh
set "SCMUP_OLD=%HEAD%"
goto arguments
:unfinished
echo An earlier update did not end; before it the version was %SCMUP_OLD%.

:arguments
rem The release that was asked for, checked while nothing is touched yet.
set "TAG=%~1"
set "SHA=%~2"
set TARGET=
if not defined TAG goto backup
powershell -NoProfile -Command "if ($env:TAG -cnotmatch '^v\d+\.\d+\.\d+([.-][0-9A-Za-z.-]+)?$' -or ($env:SHA -and $env:SHA -notmatch '^[0-9a-f]{40}$')) { exit 1 }"
if not "%ERRORLEVEL%"=="0" goto bad_arguments
rem A tag that is here already and was moved on the server is refused by git.
git fetch origin "refs/tags/%TAG%:refs/tags/%TAG%"
if not "%ERRORLEVEL%"=="0" goto no_tag
for /f "delims=" %%C in ('git rev-list -n 1 "refs/tags/%TAG%"') do set "TARGET=%%C"
if not defined TARGET goto no_tag
if defined SHA if /i not "%SHA%"=="%TARGET%" goto wrong_commit
git merge-base --is-ancestor %HEAD% %TARGET%
if not "%ERRORLEVEL%"=="0" goto not_ahead

:backup
echo [1/6] Backup
set "SCM_BACKUP_OUT=%SCM_OPS%\update-backup.txt"
rem (call) sets the code to 1: when the file after ">" cannot be opened, cmd does not run the
rem command and keeps the code from before, which could be 0.
(call)
uv run --frozen --no-dev python -m app.cli backup create > "%SCM_BACKUP_OUT%"
if not "%ERRORLEVEL%"=="0" goto backup_failed
type "%SCM_BACKUP_OUT%"
rem "Created <path> (<size>, <seconds> s)". Only the name is kept: "backup restore" finds it
rem in the folder of the backups, and letters of the path do not get lost between code pages.
set BACKUP=
for /f "usebackq delims=" %%B in (`powershell -NoProfile -Command "if ((Get-Content -LiteralPath $env:SCM_BACKUP_OUT -Raw) -match 'Created (.+\.(zip|scmenc)) \(') { Split-Path -Leaf $Matches[1] }"`) do set "BACKUP=%%B"
del "%SCM_BACKUP_OUT%" >nul 2>&1
if not defined BACKUP goto backup_unnamed

echo [2/6] Stop server
rem No migration has begun since the first try: this backup is as good and newer.
if not defined SCMUP_DIRTY set "SCMUP_BACKUP=%BACKUP%"
if not defined SCMUP_DIRTY set "SCMUP_WHEN=%DATE% %TIME:~0,5%"
if defined RESUMED goto hold
set SCMUP_HELD=1
if defined WASHELD set "SCMUP_HELD=%WASHELD%"
call :save
if not "%ERRORLEVEL%"=="0" goto not_saved
:hold
rem 0: the task was on; 3: it was off already, then a failure does not start the server
rem (unless an unfinished update had switched it off).
set SWITCHED=
call :server hold
set "CODE=%ERRORLEVEL%"
if "%CODE%"=="0" set SWITCHED=1
if not "%CODE%"=="0" if not "%CODE%"=="3" goto hold_failed
if "%CODE%"=="3" if not defined RESUMED if not defined WASHELD set SCMUP_HELD=0
call :save
if not "%ERRORLEVEL%"=="0" goto hold_failed
echo The task %SCM_TASK% is switched off until this update ends: do not close this window.
echo If it does close, run update.cmd again as administrator; until then the server stays off.
call :server stop
if not "%ERRORLEVEL%"=="0" goto stop_failed

echo [3/6] git pull
set "WHY=git pull"
rem uv of an earlier version may have rewritten this file: git would then refuse the new one.
git checkout -q HEAD -- uv.lock 2>nul
if defined TARGET goto release
git pull --ff-only
if not "%ERRORLEVEL%"=="0" goto pull_failed
goto pulled
:release
git merge --ff-only %TARGET%
if not "%ERRORLEVEL%"=="0" goto pull_failed
:pulled
set "WHY=the check of the installed commit"
set NEW=
for /f "delims=" %%C in ('git rev-parse HEAD') do set "NEW=%%C"
if not defined NEW goto back
if defined TARGET if not "%NEW%"=="%TARGET%" goto back

echo [4/6] Dependencies and CSS
set "WHY=uv sync (dependencies)"
uv sync --frozen --no-dev
if not "%ERRORLEVEL%"=="0" goto back
set "WHY=the CSS build"
uv run --frozen --no-dev python scripts\tailwind.py build
if not "%ERRORLEVEL%"=="0" goto back

echo [5/6] Migrations
rem Minutes have passed: once more, no old server may work while the database changes.
set "WHY=the check that no server runs"
call :server stop
if not "%ERRORLEVEL%"=="0" goto back
rem From here on the old code may not fit the database: written down before it is so.
set "WHY=writing update-pending.txt"
set "WASDIRTY=%SCMUP_DIRTY%"
set SCMUP_DIRTY=1
call :save
if not "%ERRORLEVEL%"=="0" goto not_marked
uv run --frozen --no-dev python -m app.cli db upgrade
if not "%ERRORLEVEL%"=="0" goto migration_failed

echo [6/6] Start server
call :start
if not "%ERRORLEVEL%"=="0" goto new_silent
:up
if exist "%PENDING%" del "%PENDING%"
if defined TARGET echo This is %TAG%.
if "%NEW%"=="%SCMUP_OLD%" echo Nothing new to install: version %NEW% is running. Server is up.
if not "%NEW%"=="%SCMUP_OLD%" echo Updated from %SCMUP_OLD% to %NEW%. Server is up.
exit /b 0


:no_version
echo UPDATE NOT STARTED: "git rev-parse HEAD" gave nothing in "%SCM_APP%". Is it the checkout?
echo Nothing changed, the server was not touched.
exit /b 1

:no_helper
echo UPDATE NOT STARTED: server.ps1 is missing. Copy it from deploy\windows to "%HERE%"
echo Nothing changed, the server was not touched.
exit /b 1

:pending_bad
echo UPDATE NOT STARTED: "%PENDING%" cannot be read. It says where an earlier update goes
echo back to. Look at it; delete it only when the server runs and is as it should be.
echo Nothing changed, the server was not touched.
call :server status
if "%ERRORLEVEL%"=="3" call :switch_on
exit /b 1

:bad_arguments
echo UPDATE NOT STARTED. Usage: update.cmd [vX.Y.Z [full commit SHA, 40 digits]]
goto untouched

:no_tag
echo UPDATE NOT STARTED: the tag %TAG% could not be fetched (the error is above).
goto untouched

:wrong_commit
echo UPDATE NOT STARTED: the tag %TAG% is another commit than expected.
echo   expected %SHA%
echo   the tag  %TARGET%
goto untouched

:not_ahead
echo UPDATE NOT STARTED: %TAG% (%TARGET%) does not come after
echo the installed version (%HEAD%). An older version needs the backup of
echo its time: docs\backup-restore.md.
goto untouched

:backup_failed
type "%SCM_BACKUP_OUT%"
del "%SCM_BACKUP_OUT%" >nul 2>&1
echo UPDATE NOT STARTED: the backup failed (the reason is above).
goto untouched

:backup_unnamed
echo UPDATE NOT STARTED: the backup did not say which file it made.
goto untouched

:not_saved
echo UPDATE NOT STARTED: "%PENDING%" cannot be written.
goto untouched

:untouched
echo This run changed nothing and did not touch the server.
if defined SCMUP_DIRTY call :way_back
exit /b 1

:hold_failed
echo.
echo UPDATE NOT STARTED: the scheduled task %SCM_TASK% could not be switched off, or that
echo could not be written down. This run did not change the code or the database.
if defined RESUMED goto still_unfinished
del "%PENDING%" >nul 2>&1
if defined SWITCHED call :server release
call :server status
exit /b 1

:stop_failed
echo.
echo UPDATE FAILED: the server could not be stopped (the reason is above). This run did not
echo change the code, the dependencies or the database.
if defined RESUMED goto still_unfinished
del "%PENDING%" >nul 2>&1
echo Nothing changed: the version is %SCMUP_OLD%.
if "%SCMUP_HELD%"=="1" call :server release
call :server status
rem 3: it did stop in the end.
if not "%ERRORLEVEL%"=="3" exit /b 1
goto start_old

rem Nothing is started or switched on: what the earlier update left may not fit together.
:still_unfinished
call :server status
echo An earlier update did not end, so the task %SCM_TASK% stays as it is. Remove the cause
echo and run update.cmd again as administrator.
if defined SCMUP_DIRTY call :way_back
exit /b 1

rem The code and the database are those from before the update.
:start_old
if "%SCMUP_HELD%"=="0" goto stays_off
echo Starting the version that was running (%SCMUP_OLD%).
call :start
if not "%ERRORLEVEL%"=="0" goto old_silent
echo The version from before the update (%SCMUP_OLD%) is running again. It was NOT updated.
exit /b 1

:stays_off
echo The server is NOT started: the task %SCM_TASK% was off before this update and stays off.
call :switch_on
exit /b 1

:pull_failed
rem An unfinished update may have left newer code or dependencies.
if defined RESUMED goto back
echo.
echo UPDATE FAILED: git pull did not work. Nothing changed: the code, the dependencies and
echo the database are as they were.
del "%PENDING%"
goto start_old

rem The database was not touched after all: this mark was not written.
:not_marked
set "SCMUP_DIRTY=%WASDIRTY%"
:back
echo.
rem Somebody may have started run.cmd by hand meanwhile: its migrations count, too.
if not exist "%PENDING%" set SCMUP_DIRTY=1
findstr /b /c:"SCMUP_DIRTY=1" "%PENDING%" >nul 2>&1
if "%ERRORLEVEL%"=="0" set SCMUP_DIRTY=1
if defined SCMUP_DIRTY goto dirty
echo UPDATE FAILED at %WHY%. No migration was applied: the database is as it was.
echo Going back to the version that was running (%SCMUP_OLD%).
git reset --keep %SCMUP_OLD%
if not "%ERRORLEVEL%"=="0" goto back_failed
uv sync --frozen --no-dev
if not "%ERRORLEVEL%"=="0" goto back_failed
uv run --frozen --no-dev python scripts\tailwind.py build
if not "%ERRORLEVEL%"=="0" goto back_failed
del "%PENDING%"
echo UPDATE FAILED at %WHY%. Remove the cause and run update.cmd once more.
goto start_old

rem An earlier try had begun the migrations: no code is put back and nothing is started.
:dirty
echo UPDATE FAILED at %WHY%. The server is NOT started: migrations had begun to change
echo the database before, so the old version does not fit it for sure.
echo The task %SCM_TASK% is switched off, so it does not start by itself either.
call :way_back
exit /b 1

:back_failed
echo.
echo UPDATE FAILED at %WHY%, and the version that was running could not be put back.
echo The server is NOT started. No migration was applied. Run update.cmd again, or by hand,
echo as administrator:
echo   pushd "%SCM_APP%"
echo   git reset --keep %SCMUP_OLD%
echo   uv sync --frozen --no-dev
echo   uv run --frozen --no-dev python scripts\tailwind.py build
echo   schtasks /Change /TN "%SCM_TASK%" /ENABLE
echo   schtasks /Run /TN "%SCM_TASK%"
exit /b 1

:migration_failed
echo.
echo UPDATE FAILED: the migrations did not finish. The server is NOT started: the database
echo may be changed in part, and neither the new version nor the old one fits it for sure.
echo The task %SCM_TASK% is switched off, so it does not start by itself either.
call :way_back
exit /b 1

:new_silent
echo.
rem A slow computer: the same proof once more before anybody is told to go back.
if not defined SINCE goto silent
set SCM_START_WAIT=1
call :server confirm -Since %SINCE%
if not "%ERRORLEVEL%"=="0" goto silent
echo The server needed longer than usual, but it answers.
goto up
:silent
echo UPDATE NOT CONFIRMED: version %NEW% is installed and its migrations are applied, but
echo it was not confirmed that this version answers (the reason is above).
echo See "%SCM_OPS%\logs\server.log" and upgrade.log beside it.
call :server status
rem Installed before this run already (a second try): going back to it changes nothing.
if "%NEW%"=="%SCMUP_OLD%" goto silent_again
call :way_back
exit /b 1

:silent_again
echo.
echo This version was installed before this run, too, so there is nothing to go back to here.
echo The versions before it, each with its backup and date, the newest last, are in
echo   "%SCM_OPS%\update-last.txt"
echo How to go back to one of them: docs\deployment.md, "Going back to an earlier version".
echo ATTENTION: what was entered after the backup is then no longer in the program.
exit /b 1

:old_silent
echo.
echo UPDATE FAILED, and it was not confirmed that the version that was running
echo (%SCMUP_OLD%) answers after it was started again. See "%SCM_OPS%\logs\server.log"
call :server status
exit /b 1


rem The commands that put the version and the data from before the first try back.
:way_back
echo.
echo The backup made before the update began, on %SCMUP_WHEN%:
echo   "%SCMUP_BACKUP%"
if defined BACKUP if not "%BACKUP%"=="%SCMUP_BACKUP%" echo The present, unfinished state is in "%BACKUP%"
echo Either remove the cause (the error is above) and run update.cmd again, or go back to
echo version %SCMUP_OLD% with the data of that backup.
echo ATTENTION: what was entered after %SCMUP_WHEN% is then no longer in the program.
echo As administrator (the commands work in cmd and in PowerShell):
echo   pushd "%SCM_APP%"
echo   schtasks /Change /TN "%SCM_TASK%" /DISABLE
echo   powershell -NoProfile -ExecutionPolicy Bypass -File "%HELPER%" stop
echo   git reset --keep %SCMUP_OLD%
echo   uv sync --frozen --no-dev
echo   uv run --frozen --no-dev python scripts\tailwind.py build
echo   uv run --frozen --no-dev python -m app.cli backup restore "%SCMUP_BACKUP%" --yes
echo   uv run --frozen --no-dev python -m app.cli db upgrade
echo   schtasks /Change /TN "%SCM_TASK%" /ENABLE
echo   schtasks /Run /TN "%SCM_TASK%"
echo The restore keeps the present data in data\restore-previous-^<time^>. An encrypted
echo backup opens with the key on this PC (docs\backup-restore.md).
exit /b 0

:switch_on
echo To switch the task on and start the server, as administrator:
echo   schtasks /Change /TN "%SCM_TASK%" /ENABLE
echo   schtasks /Run /TN "%SCM_TASK%"
exit /b 0

rem Written beside and moved, so that a half-written file never takes the place of a good one.
:save
del "%PENDING%.new" >nul 2>&1
(set SCMUP_) > "%PENDING%.new"
if not "%ERRORLEVEL%"=="0" exit /b 1
move /y "%PENDING%.new" "%PENDING%" >nul
if not "%ERRORLEVEL%"=="0" exit /b 1
exit /b 0

rem Start the scheduled task and wait until the program is ready: /healthz says 200 (the
rem server runs and its database is at the version of the code), and the process that listens
rem was started now, so it is not an old one that is still there.
:start
set SINCE=
for /f %%T in ('powershell -NoProfile -Command "[DateTime]::UtcNow.Ticks"') do set "SINCE=%%T"
if not defined SINCE exit /b 1
call :server release
if not "%ERRORLEVEL%"=="0" exit /b 1
schtasks /Run /TN "%SCM_TASK%" >nul
if not "%ERRORLEVEL%"=="0" exit /b 1
call :server confirm -Since %SINCE%
exit /b %ERRORLEVEL%

:server
powershell -NoProfile -ExecutionPolicy Bypass -File "%HELPER%" %*
exit /b %ERRORLEVEL%
