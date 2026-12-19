@echo off
rem ============================================================
rem  WS desktop battle simulator - one-click build (clean release)
rem  Requires: Python 3.10+, pyinstaller (pip install pyinstaller)
rem
rem  Packaging policy - NO card data / card images in the release:
rem    WSGame.exe    - program assets + manual + empty data dirs
rem    WSGServer.exe - manual + empty data dirs
rem    jp_data / jp_img / decks / ai_profiles are placed by the user
rem    next to the exe (or fetched from the official site), or the
rem    external EN/CN card directories are used.
rem ============================================================
cd /d "%~dp0"

echo [1/3] Building WSGame.exe ...
python -m PyInstaller --noconfirm --clean --name WSGame --onedir --windowed --paths "%~dp0." --exclude-module pytest ws_client.py
if errorlevel 1 goto :err

echo [2/3] Building WSGServer.exe ...
python -m PyInstaller --noconfirm --clean --name WSGServer --onedir --paths "%~dp0." ws_server.py
if errorlevel 1 goto :err

echo [3/3] Deploying runtime layout ...
python build_deploy.py
if errorlevel 1 goto :err

echo.
echo Build complete - clean release (no card data / card images):
echo   WSGame.exe    - dist\WSGame\WSGame.exe
echo   WSGServer.exe - dist\WSGServer\WSGServer.exe
echo Data: put jp_data / jp_img / decks next to the exe (see manual).
echo Note: EN card data directory is an external dependency, not packaged.
pause
exit /b 0

:err
echo Build FAILED - check pyinstaller (pip install pyinstaller)
pause
exit /b 1