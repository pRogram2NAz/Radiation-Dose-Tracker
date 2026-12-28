@echo off
REM One-click launcher for the Patient Radiation Dose Tracker prototype.
REM Finds a Python that has pip (skips MSYS2 python), installs packages, seeds demo data, starts the app.
cd /d "%~dp0"
set "PY="

REM 1) Windows py launcher (installed by python.org installer)
py -3 -m pip --version >nul 2>&1
if not errorlevel 1 set "PY=py -3"

REM 2) plain python, only if it has pip
if not defined PY (
  python -m pip --version >nul 2>&1
  if not errorlevel 1 set "PY=python"
)

REM 3) common python.org install locations
if not defined PY (
  for %%V in (314 313 312 311 310) do (
    if exist "%LocalAppData%\Programs\Python\Python%%V\python.exe" (
      if not defined PY set "PY=%LocalAppData%\Programs\Python\Python%%V\python.exe"
    )
  )
)

if not defined PY (
  echo.
  echo No usable Python was found. The "python" on this PC is from MSYS2 and has no pip.
  echo.
  echo Fix: install Python from https://www.python.org/downloads/windows/
  echo       - during setup tick "Add python.exe to PATH"
  echo       - then double-click this file again.
  echo.
  pause
  exit /b 1
)

echo Using Python: %PY%
"%PY%" --version 2>nul || %PY% --version

echo.
echo Installing packages (first run takes a minute or two)...
%PY% -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo Package install failed. Check your internet connection and try again.
  pause
  exit /b 1
)

REM optional: OCR for dose-page images; the app still starts if this fails
%PY% -m pip install -r requirements-ocr.txt

if not exist dose_tracker.db %PY% seed_demo.py

echo.
echo Starting the app. A browser tab should open at http://localhost:8501
echo Keep this window open while you use the app.
%PY% -m streamlit run app.py
pause
