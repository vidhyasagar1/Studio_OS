@echo off
rem Starts the dashboard in the BACKGROUND (127.0.0.1 only) and records it, so stop.bat stops exactly that process.
rem Usage: start.bat [port]   (default 8501)   Exit code 0 = started and answering, 1 = failed (the reason is printed).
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
set "PORTARG="
if not "%~1"=="" set "PORTARG=--port %~1"
"%PY%" -m studioos.studio.main dashboard-start %PORTARG%
set RC=%errorlevel%
:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
