@echo off
rem StudioOS health check. Exit code 0 = healthy, 1 = unhealthy or not set up.
setlocal
cd /d "%~dp0\.."
set RC=0
set "PY=.venv\Scripts\python.exe"
if defined STUDIOOS_PYTHON set "PY=%STUDIOOS_PYTHON%"
if not exist "%PY%" (
  echo [ERROR] Python interpreter not found: %PY%. Run scripts\setup.bat first.
  set RC=1
  goto :end
)
set "PYTHONPATH=%CD%\src"
"%PY%" -m studioos.studio.main health
if errorlevel 1 set RC=1
:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
