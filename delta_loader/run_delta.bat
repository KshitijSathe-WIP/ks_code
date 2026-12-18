@echo off
REM Daily delta run. Schedule with Windows Task Scheduler (e.g. 07:30 on weekdays).
REM Edit PY if python is not on PATH.
set PY=python
cd /d "%~dp0"
%PY% delta_loader.py --config config.json %*
if errorlevel 2 (echo DELTA LOAD FAILED - see logs\ & exit /b 2)
if errorlevel 1 (echo Delta load finished with warnings - see reports\ & exit /b 1)
echo Delta load OK
