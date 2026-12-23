@echo off
cd /d "C:\Users\Josh Agrest\Desktop\agrest_analytics"
if not exist logs mkdir logs

netstat -ano | findstr ":9222" | findstr "LISTENING" >nul
if errorlevel 1 (
  start "" "C:\Program Files\Google\Chrome\Application\chrome.exe" --remote-debugging-port=9222 --user-data-dir="C:\chrome_ncaa_profile"
  timeout /t 10 /nobreak >nul
)

"C:\Path\To\python.exe" ncaa_auto.py --since 2026-11-01 >> logs\ncaa_auto.log 2>&1