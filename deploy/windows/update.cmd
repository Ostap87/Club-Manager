@echo off
rem One-command update: backup, stop, git pull, dependencies, CSS, migrations, start, check.
rem Run it from the copy in %SCM_OPS%, not from the checkout: git pull may replace this file.
setlocal
if not defined SCM_APP set SCM_APP=%USERPROFILE%\club-manager
if not defined SCM_OPS set SCM_OPS=%USERPROFILE%\club-manager-ops
if not defined SCM_PORT set SCM_PORT=8100
set PATH=%USERPROFILE%\.local\bin;%PATH%
cd /d "%SCM_APP%" || exit /b 1
echo [1/6] Backup
uv run --no-dev python -m app.cli backup create || (echo Backup failed, update aborted & exit /b 1)
echo [2/6] Stop server
call "%SCM_OPS%\stop.cmd"
echo [3/6] git pull
git pull --ff-only || (echo git pull failed, starting the current version & goto start)
echo [4/6] Dependencies and CSS
uv sync --no-dev || goto start
uv run --no-dev python scripts\tailwind.py build || goto start
echo [5/6] Migrations
uv run --no-dev python -m app.cli db upgrade
:start
echo [6/6] Start server
schtasks /Run /TN ClubManager >nul
powershell -NoProfile -Command "for($i=0;$i -lt 30;$i++){try{$r=Invoke-WebRequest http://127.0.0.1:%SCM_PORT%/healthz -UseBasicParsing -TimeoutSec 3;if($r.StatusCode -eq 200){'Server is up';exit 0}}catch{};Start-Sleep 2};'Server did not answer in 60 s, see %SCM_OPS%\logs\server.log';exit 1"
