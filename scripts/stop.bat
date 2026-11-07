@echo off
rem Stops the dashboard that start.bat started. It only ever terminates the process recorded by start.bat (pid AND creation time must
rem match), so a stale record or a reused process id can never make it kill another program. Exit code 0 = ok (even if nothing ran).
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
"%PY%" -m studioos.studio.main dashboard-stop
set RC=%errorlevel%
:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
