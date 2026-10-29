@echo off
chcp 65001 >nul
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ============================================
echo   CreatorFlow - AI chuanbo gongzuotai
echo   (offline demo mode, no API key needed)
echo ============================================
echo.

rem 1) 找 Python：优先随包运行时，其次本机 .venv，最后系统 python
set "PY="
if exist "runtime\python.exe" set "PY=%CD%\runtime\python.exe"
if not defined PY if exist ".venv\Scripts\python.exe" set "PY=%CD%\.venv\Scripts\python.exe"
if not defined PY set "PY=python"

"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 (
  echo [x] 找不到 Python 3.12。请先安装 Python 3.12，或用「源码包」按 README 建环境。
  echo     官网：https://www.python.org/downloads/
  pause
  exit /b 1
)

rem 2) 检查依赖，缺了就装（只装一次）
"%PY%" -c "import streamlit, pydantic, httpx" >nul 2>nul
if errorlevel 1 (
  echo [*] 首次运行，正在安装依赖（约 1-3 分钟，需要联网）...
  "%PY%" -m pip install --disable-pip-version-check -q -r requirements.txt
  if errorlevel 1 (
    echo [x] 依赖安装失败。查看上面的报错，或手动执行：
    echo     "%PY%" -m pip install -r requirements.txt
    pause
    exit /b 1
  )
  echo [*] 依赖安装完成。
)

rem 3) 挑一个空闲端口，避免 8501 被占用时直接打不开
for /f "usebackq delims=" %%p in (`"%PY%" scripts\pick_port.py`) do set "PORT=%%p"
if not defined PORT set "PORT=8501"

echo [*] 启动中... 浏览器会自动打开 http://localhost:!PORT!
echo     关闭本窗口即可停止程序。
echo.
"%PY%" -m streamlit run app.py --server.port !PORT! --browser.gatherUsageStats false

pause
