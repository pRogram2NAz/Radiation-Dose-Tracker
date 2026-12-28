@echo off
REM Rebuilds the demo database with 50 FAKE patients. Deletes any exams you entered.
cd /d "%~dp0"
set "PY="
py -3 -m pip --version >nul 2>&1
if not errorlevel 1 set "PY=py -3"
if not defined PY (
  python -m pip --version >nul 2>&1
  if not errorlevel 1 set "PY=python"
)
if not defined PY (
  for %%V in (314 313 312 311 310) do (
    if exist "%LocalAppData%\Programs\Python\Python%%V\python.exe" (
      if not defined PY set "PY=%LocalAppData%\Programs\Python\Python%%V\python.exe"
    )
  )
)
if not defined PY (
  echo No usable Python found. Install Python from python.org first.
  pause
  exit /b 1
)
%PY% -m pip install -r requirements.txt
%PY% seed_demo.py
echo.
echo Demo data rebuilt. Now start the app with run_app.bat
pause
