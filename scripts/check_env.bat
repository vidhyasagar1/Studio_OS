@echo off
rem StudioOS environment check (consolidates check.bat / requirement.bat). Read-only.
setlocal
cd /d "%~dp0\.."
echo === StudioOS environment check ===
echo [git]    & git --version 2>&1
echo [python] & python --version 2>&1
echo [claude] & claude --version 2>&1
echo [sqlite] & python -c "import sqlite3; print(sqlite3.sqlite_version)" 2>&1
if exist ".venv\Scripts\python.exe" (
  echo [venv packages]
  .venv\Scripts\python.exe -c "import importlib.util as u; [print(p, 'OK' if u.find_spec(p) else 'MISSING') for p in ['streamlit','pydantic','yaml','pytest']]"
) else (
  echo [venv] MISSING - run: python -m venv .venv ^&^& .venv\Scripts\python.exe -m pip install -r requirements.txt
)
echo [node]   & node --version 2>&1
echo [dotnet] & dotnet --version 2>&1
if exist "%ProgramFiles%\Unity Hub\Unity Hub.exe" (echo [unity hub] INSTALLED) else (echo [unity hub] not at default path)
echo [git status] & git status --short 2>&1
echo [branch] & git branch --show-current 2>&1
endlocal
