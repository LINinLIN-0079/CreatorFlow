@echo off
chcp 65001 >nul 2>nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
title CreatorFlow

echo ============================================
echo   CreatorFlow - message to knowledge graph
echo   1 import  2 extract  3 review  4 graph  5 export
echo ============================================
echo.

rem 1) find python: bundled runtime first, then local .venv, then system python
set "PY="
if exist "runtime\python.exe" set "PY=%CD%\runtime\python.exe"
if not defined PY if exist ".venv\Scripts\python.exe" set "PY=%CD%\.venv\Scripts\python.exe"
if not defined PY set "PY=python"

"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 goto no_python

rem 2) deps: install once if missing
"%PY%" -c "import streamlit, pydantic, httpx" >nul 2>nul
if not errorlevel 1 goto deps_ok
echo [*] First run: installing dependencies (1-3 min, needs network) ...
"%PY%" -m pip install --disable-pip-version-check -q -r requirements.txt
if errorlevel 1 goto pip_failed
echo [*] Dependencies installed.

:deps_ok
rem 3) pick a free port (8501, else 8502..8510)
set "PORT="
for /f "usebackq delims=" %%p in (`"%PY%" scripts\pick_port.py`) do set "PORT=%%p"
if not defined PORT set "PORT=8501"

echo [*] Starting on http://localhost:!PORT!
echo     A separate browser window will open in a few seconds (translation disabled).
echo     If your browser still offers to translate the page, choose 'Never translate'.
echo     Close this window to stop CreatorFlow.
echo.
rem 4) 后台等健康检查通过再开浏览器（headless=true 不会自己开，见 scripts/open_browser.py）
start "" /b "%PY%" scripts\open_browser.py !PORT!

rem headless=true: 跳过 Streamlit 首次运行的"输入邮箱"提问，否则评审机第一次双击会卡住
rem 只绑本机回环：无认证的应用不能出现在局域网里（.streamlit/config.toml 也钉了同一地址）
"%PY%" -m streamlit run app.py --server.address 127.0.0.1 --server.port !PORT! --server.headless true --browser.gatherUsageStats false
echo.
echo [*] CreatorFlow stopped.
pause
exit /b 0

:no_python
echo [x] Python not found. Install Python 3.12, or use the source package per README.
echo     https://www.python.org/downloads/
pause
exit /b 1

:pip_failed
echo [x] Dependency install failed. Run this manually to see the error:
echo     "%PY%" -m pip install -r requirements.txt
pause
exit /b 1
