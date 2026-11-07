@echo off
rem Runs the automated test suite. Extra arguments are passed to pytest, e.g. run_tests.bat -k workflow
rem Exit code is pytest's (0 = all passed). Browser tests are opt-in: set STUDIOOS_BROWSER_TESTS=1.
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
"%PY%" -c "import pytest" >nul 2>&1
if errorlevel 1 (
  echo [ERROR] pytest is not installed for %PY%. Run scripts\setup.bat.
  set RC=1
  goto :end
)
"%PY%" -m pytest -q %*
set RC=%errorlevel%
:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
