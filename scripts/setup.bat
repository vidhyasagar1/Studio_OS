@echo off
rem StudioOS setup: creates .venv only if missing, installs requirements only if imports fail,
rem then initializes the database and runs the health check. Exit code 0 = ready.
setlocal
cd /d "%~dp0\.."
set RC=0
set "PY=.venv\Scripts\python.exe"

if not exist "%PY%" (
  echo [setup] Creating virtual environment in .venv ...
  python -m venv .venv
  if errorlevel 1 ( echo [ERROR] Could not create .venv. Is Python 3.11+ on PATH? & set RC=1 & goto :end )
)

"%PY%" -c "import pydantic, yaml, streamlit, pytest" >nul 2>&1
if errorlevel 1 (
  echo [setup] Installing requirements from requirements.txt ...
  "%PY%" -m pip install -r requirements.txt
  if errorlevel 1 ( echo [ERROR] pip install failed. Check network/proxy and retry. & set RC=1 & goto :end )
) else (
  echo [setup] Required packages already installed - skipping installation.
)

if not exist ".env" echo [setup] No .env found. Optional: copy .env.example to .env (never commit it).

set "PYTHONPATH=%CD%\src"
"%PY%" -m studioos.studio.main init
if errorlevel 1 ( echo [ERROR] Database initialization failed. & set RC=1 & goto :end )
"%PY%" -m studioos.studio.main health
if errorlevel 1 ( echo [ERROR] Health check reported failures. & set RC=1 & goto :end )
"%PY%" -m studioos.studio.main operators
echo [setup] StudioOS is ready. If no operators exist, create the first owner:
echo         set PYTHONPATH=src ^&^& .venv\Scripts\python.exe -m studioos.studio.main operator-add YourName
echo         then start the dashboard with scripts\run_dashboard.bat and sign in.

:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
