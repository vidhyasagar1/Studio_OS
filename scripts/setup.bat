@echo off
rem StudioOS setup. Exit code 0 = ready.
rem   Normal:  creates .venv only if missing, installs requirements only if imports fail, initializes the database, runs the health check.
rem   STUDIOOS_PYTHON set: uses that interpreter as it is - no virtual environment is created and NOTHING is installed; if packages are
rem   missing the script stops with an error instead.
setlocal
cd /d "%~dp0\.."
set RC=0
set "PY=.venv\Scripts\python.exe"
if defined STUDIOOS_PYTHON goto :given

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
goto :init

:given
set "PY=%STUDIOOS_PYTHON%"
echo [setup] Using the interpreter from STUDIOOS_PYTHON: %PY%
if not exist "%PY%" ( echo [ERROR] That interpreter does not exist. & set RC=1 & goto :end )
"%PY%" -c "import pydantic, yaml, streamlit" >nul 2>&1
if errorlevel 1 ( echo [ERROR] That interpreter lacks pydantic, PyYAML or streamlit; setup does not install into a given interpreter. & set RC=1 & goto :end )

:init
if not exist ".env" echo [setup] No .env found. Optional: copy .env.example to .env (never commit it).
set "PYTHONPATH=%CD%\src"
"%PY%" -m studioos.studio.main init
if errorlevel 1 ( echo [ERROR] Database initialization failed. & set RC=1 & goto :end )
"%PY%" -m studioos.studio.main health
if errorlevel 1 ( echo [ERROR] Health check reported failures. & set RC=1 & goto :end )
"%PY%" -m studioos.studio.main operators
echo [setup] StudioOS is ready. If no operators exist, create the first owner:
echo         set PYTHONPATH=src ^&^& "%PY%" -m studioos.studio.main operator-add YourName
echo         then start the dashboard with scripts\start.bat and sign in.

:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
