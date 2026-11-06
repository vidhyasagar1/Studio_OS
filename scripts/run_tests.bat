@echo off
rem Runs the automated test suite. Extra arguments are passed to pytest, e.g. run_tests.bat -k workflow
rem Exit code is pytest's (0 = all passed).
setlocal
cd /d "%~dp0\.."
set RC=0
set "PY=.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [ERROR] .venv not found. Run scripts\setup.bat first.
  set RC=1
  goto :end
)
"%PY%" -c "import pytest" >nul 2>&1
if errorlevel 1 (
  echo [ERROR] pytest is not installed in .venv. Run scripts\setup.bat.
  set RC=1
  goto :end
)
"%PY%" -m pytest -q %*
set RC=%errorlevel%
:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
