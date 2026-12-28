@echo off
cd /d "%~dp0"
echo Running checks, please wait... (output is saved to run_log.txt)
(
  echo === where is python ===
  where python
  where py
  echo === python version ===
  python --version
  py --version
  echo === folder contents ===
  dir /b
  echo === pip install ===
  python -m pip install -r requirements.txt
  echo === seed ===
  python seed_demo.py
  echo === import test ===
  python -c "import streamlit, pandas, pydicom; print('imports ok', streamlit.__version__)"
) > run_log.txt 2>&1
echo.
echo Done. Tell Claude: "log is ready".
pause
