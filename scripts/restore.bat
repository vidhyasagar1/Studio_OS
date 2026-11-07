@echo off
rem Restores an encrypted backup. Usage: restore.bat <backup id> [replace-live]
rem   default       writes a NEW validated copy under <backup dir>\restored\ (the live database is not touched). Needs an owner sign-in.
rem   replace-live  replaces the LIVE database after an encrypted backup of the current one; refused while the dashboard is running.
rem Both ask you to type a confirmation word first. Exit code 0 = restored.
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
if "%~1"=="" ( echo Usage: restore.bat ^<backup id^> [replace-live] & set RC=2 & goto :end )
if /i "%~2"=="replace-live" goto :live

set "CONFIRM="
set /p CONFIRM=Type RESTORE to write a restored COPY of %~1 (the live database stays as it is):
if /i not "%CONFIRM%"=="RESTORE" ( echo Cancelled. Nothing was changed. & set RC=1 & goto :end )
"%PY%" -m studioos.studio.main restore %~1 --yes
set RC=%errorlevel%
goto :end

:live
"%PY%" -m studioos.studio.main dashboard-status >nul 2>&1
if not errorlevel 1 ( echo [ERROR] The dashboard is running. Run scripts\stop.bat first - the live database must not be in use. & set RC=1 & goto :end )
set "CONFIRM="
set /p CONFIRM=Type REPLACE to replace the LIVE database with backup %~1 (the current one is backed up first):
if /i not "%CONFIRM%"=="REPLACE" ( echo Cancelled. Nothing was changed. & set RC=1 & goto :end )
"%PY%" -m studioos.studio.main restore %~1 --yes --replace-live
set RC=%errorlevel%
:end
echo %cmdcmdline% | "%SystemRoot%\System32\find.exe" /i "%~nx0" >nul && pause
endlocal & exit /b %RC%
