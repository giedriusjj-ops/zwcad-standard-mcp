@echo off
setlocal
cd /d "%~dp0"
rem The lock file is made for Python 3.13. Look for it under its usual names.
set "PY="
py -3.13 -c "import sys" >nul 2>&1 && set "PY=py -3.13"
if not defined PY python3.13 -c "import sys" >nul 2>&1 && set "PY=python3.13"
if not defined PY python -c "import sys; raise SystemExit(sys.version_info[:2] != (3, 13))" >nul 2>&1 && set "PY=python"
if not defined PY goto nopython
%PY% -m venv .venv
if errorlevel 1 goto failed
rem Only the exact, checksummed libraries in requirements.lock are downloaded.
.venv\Scripts\python.exe -m pip install --disable-pip-version-check --require-hashes --only-binary :all: -r requirements.lock
if errorlevel 1 goto failed
.venv\Scripts\python.exe scripts\link_source.py
if errorlevel 1 goto failed
.venv\Scripts\python.exe -c "import zwcad_standard_mcp.server"
if errorlevel 1 goto failed
echo.
echo Installation complete.
echo Start ZWCAD and open a DWG, then run start.bat.
endlocal
exit /b 0

:nopython
echo [ERROR] Python 3.13, 64-bit, is required. Install it from python.org or the Microsoft Store and run install.bat again.
exit /b 1

:failed
echo [ERROR] Installation failed. Nothing outside requirements.lock was installed.
exit /b 1
