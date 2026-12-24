@echo off
setlocal EnableExtensions DisableDelayedExpansion
pushd "%~dp0"
if errorlevel 1 exit /b 1
set "RESULT=1"
echo [BankStat] Installing dependencies into .venv
if not exist "pyproject.toml" goto :wrongfolder
if exist ".venv\Scripts\python.exe" goto :existing
if defined BANKSTAT_PYTHON goto :custom

py -3.12 -c "import sys,struct;sys.exit(not(sys.version_info[:2]==(3,12) and struct.calcsize('P')==8))" >nul 2>&1
if not errorlevel 1 goto :launcher
where python.exe >nul 2>&1
if errorlevel 1 goto :missing
python -c "import sys,struct;sys.exit(not(sys.version_info[:2]==(3,12) and struct.calcsize('P')==8))" >nul 2>&1
if errorlevel 1 goto :missing
python -m venv ".venv"
goto :created

:launcher
py -3.12 -m venv ".venv"
goto :created

:custom
"%BANKSTAT_PYTHON%" -c "import sys,struct;sys.exit(not(sys.version_info[:2]==(3,12) and struct.calcsize('P')==8))" >nul 2>&1
if errorlevel 1 goto :missing
"%BANKSTAT_PYTHON%" -m venv ".venv"
goto :created

:created
if errorlevel 1 goto :venvfailed

:existing
".venv\Scripts\python.exe" -c "import sys,struct;sys.exit(not(sys.version_info[:2]==(3,12) and struct.calcsize('P')==8))" >nul 2>&1
if errorlevel 1 goto :venvfailed
".venv\Scripts\python.exe" -m pip --version
if errorlevel 1 goto :venvfailed
".venv\Scripts\python.exe" -m pip install --disable-pip-version-check -e ".[desktop]"
if errorlevel 1 goto :pipfailed
".venv\Scripts\python.exe" -c "import fastapi,uvicorn,pdfplumber,webview,bankstat;print('Dependency check OK')"
if errorlevel 1 goto :pipfailed
echo Installation completed. Close this window and use the application launcher.
set "RESULT=0"
goto :done

:missing
echo Python 3.12 x64 not found. Install it from:
echo https://www.python.org/downloads/release/python-31210/
echo Enable Python Launcher and pip; then retry.
goto :done

:wrongfolder
echo pyproject.toml not found. Extract the entire ZIP, then retry.
goto :done

:venvfailed
echo Could not create or use the Python 3.12 environment.
echo If .venv is incomplete or from another Python version, rename it to .venv-old and retry.
goto :done

:pipfailed
echo Dependency installation failed. Check the output above, Internet access and PyPI, then retry.
goto :done

:done
popd
if /i not "%~1"=="--no-pause" pause
exit /b %RESULT%
