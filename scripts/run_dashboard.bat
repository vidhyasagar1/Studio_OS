@echo off
rem Runs the StudioOS dashboard in THIS window (Ctrl+C stops it) on http://localhost:8501, localhost only.
rem For a background dashboard that stop.bat can stop, use scripts\start.bat instead.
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
"%PY%" -c "import streamlit" >nul 2>&1
if errorlevel 1 (
  echo [ERROR] streamlit is not installed for %PY%. Run scripts\setup.bat.
  set RC=1
  goto :end
)
"%PY%" -m streamlit run src\studioos\dashboard\app.py --server.address 127.0.0.1 --browser.gatherUsageStats false
set RC=%errorlevel%
:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
