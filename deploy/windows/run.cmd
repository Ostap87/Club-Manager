@echo off
rem Club-Manager on Windows without Docker: apply migrations, then serve on 127.0.0.1:8100.
rem Started at system startup by the scheduled task "ClubManager" (docs/deployment.md,
rem "Windows PC with Tailscale Funnel"). Copy deploy\windows\*.cmd to %OPS% first.
if not defined SCM_APP set SCM_APP=%USERPROFILE%\club-manager
if not defined SCM_OPS set SCM_OPS=%USERPROFILE%\club-manager-ops
if not defined SCM_PORT set SCM_PORT=8100
set LOG=%SCM_OPS%\logs\server.log
set PATH=%USERPROFILE%\.local\bin;%PATH%
if not exist "%SCM_OPS%\logs" mkdir "%SCM_OPS%\logs"
cd /d "%SCM_APP%" || exit /b 1
rem Keep one previous log once the current one passes 20 MB.
if exist "%LOG%" for %%F in ("%LOG%") do if %%~zF GTR 20000000 move /y "%LOG%" "%SCM_OPS%\logs\server.prev.log" >nul
echo ===== %DATE% %TIME% start >> "%LOG%"
uv run --no-dev python -m app.cli db upgrade >> "%LOG%" 2>&1
uv run --no-dev uvicorn app.main:create_app --factory --host 127.0.0.1 --port %SCM_PORT% --proxy-headers --forwarded-allow-ips=127.0.0.1 >> "%LOG%" 2>&1
