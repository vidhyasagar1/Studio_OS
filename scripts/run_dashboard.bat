@echo off
rem Starts the StudioOS dashboard (Streamlit) on http://localhost:8501
setlocal
cd /d "%~dp0\.."
set RC=0
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] .venv not found. Run scripts\setup.bat first.
  set RC=1
  goto :end
)
"%PY%" -c "import streamlit" >nul 2>&1
if errorlevel 1 (
  echo [ERROR] streamlit is not installed in .venv. Run scripts\setup.bat.
  set RC=1
  goto :end
)
"%PY%" -m streamlit run src\studioos\dashboard\app.py --server.address localhost
set RC=%errorlevel%
:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
