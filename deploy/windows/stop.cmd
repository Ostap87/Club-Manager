@echo off
rem Stop Club-Manager: end the scheduled task and the process listening on 127.0.0.1:%SCM_PORT%.
if not defined SCM_PORT set SCM_PORT=8100
schtasks /End /TN ClubManager >nul 2>&1
for /f "tokens=5" %%P in ('netstat -ano ^| findstr /r /c:"127.0.0.1:%SCM_PORT% .*LISTENING"') do taskkill /PID %%P /T /F >nul 2>&1
exit /b 0
