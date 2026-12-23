
@echo off
setlocal

cd /d "C:\Users\Josh Agrest\Desktop\agrest_analytics"

echo. >> "schedules_update.log"
echo ============================================================ >> "schedules_update.log"
echo Task Scheduler execution started: %DATE% %TIME% >> "schedules_update.log"
echo ============================================================ >> "schedules_update.log"

"C:\Users\Josh Agrest\AppData\Local\Programs\Python\Python313\python.exe" -u "C:\Users\Josh Agrest\Desktop\agrest_analytics\update_schedules.py" >> "schedules_update.log" 2>&1

set "PYTHON_EXIT=%ERRORLEVEL%"

echo. >> "schedules_update.log"
echo Python exit code: %PYTHON_EXIT% >> "schedules_update.log"
echo Task Scheduler execution finished: %DATE% %TIME% >> "schedules_update.log"

exit /b %PYTHON_EXIT%
