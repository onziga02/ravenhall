@echo off
cd /d "%~dp0"
docker info >nul 2>&1 || (echo Docker Desktop is not running. Open it, wait until it says it is running, then try again. & pause & exit /b 1)
if not exist .env powershell -NoProfile -ExecutionPolicy Bypass -File setup.ps1
if not exist .env (echo Setup did not finish. & pause & exit /b 1)
powershell -NoProfile -ExecutionPolicy Bypass -File link.ps1
docker compose up -d --build --wait || (echo RAVENHALL could not start. Copy the text above and send it to Claude. & pause & exit /b 1)
start http://localhost:8000
