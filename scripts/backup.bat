@echo off
rem Creates an ENCRYPTED, verified backup (Windows DPAPI, tied to this Windows user). Asks for an operator name and passphrase
rem (or STUDIOOS_OPERATOR / STUDIOOS_OPERATOR_PASSPHRASE). Other commands: backup-list, backup-verify <id>, backup-prune --keep N.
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
if /i "%~1"=="list" ( "%PY%" -m studioos.studio.main backup-list & set RC=%errorlevel% & goto :end )
if /i "%~1"=="verify" ( "%PY%" -m studioos.studio.main backup-verify %~2 & set RC=%errorlevel% & goto :end )
"%PY%" -m studioos.studio.main backup
set RC=%errorlevel%
:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
