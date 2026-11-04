@echo off
chcp 65001 >nul 2>nul
setlocal enabledelayedexpansion
cd /d "%~dp0"
title CreatorFlow - local model

echo ============================================
echo   CreatorFlow - 本地模型模式（Ollama）
echo ============================================
echo.

rem 1) 找 python：与 start.bat 同一套顺序
set "PY="
if exist "runtime\python.exe" set "PY=%CD%\runtime\python.exe"
if not defined PY if exist ".venv\Scripts\python.exe" set "PY=%CD%\.venv\Scripts\python.exe"
if not defined PY set "PY=python"

"%PY%" -c "import sys" >nul 2>nul
if errorlevel 1 goto no_python

rem 2) 本地服务必须在：连不上就不启动，绝不让它悄悄掉回 mock（演示时"以为在跑本地"比跑不起来更糟）
set "BASE_URL=http://127.0.0.1:11434"
set "MODEL=%~1"
if not defined MODEL set "MODEL=qwen3-8b-local"

"%PY%" -c "import urllib.request,sys;
try:
    urllib.request.urlopen('%BASE_URL%/api/tags', timeout=3)
except Exception as exc:
    sys.exit(1)"
if errorlevel 1 goto no_ollama

rem 3) 四行配置：真实环境变量优先于 .env（见 config/settings.py）
set "CREATORFLOW_LLM_MODE=live"
set "CREATORFLOW_LLM_BASE_URL=%BASE_URL%/v1"
set "CREATORFLOW_LLM_API_KEY=ollama"
set "CREATORFLOW_LLM_MODEL=%MODEL%"
rem 思考型模型（Qwen3 等）必须关思考：开着思考要 json_object，content 会是空串，界面上就是"模型返回空内容"
set "CREATORFLOW_LLM_NO_THINK=1"
rem Ollama 支持 response_format=json_schema：把 schema 交给服务端约束解码，
rem 8B 模型靠提示词会把 text 写成 message，开了这个才稳（DeepSeek 不支持，别在云端打开）
set "CREATORFLOW_LLM_JSON_SCHEMA=1"
set "CREATORFLOW_LLM_ATTACH_SOURCES=1"
rem 温度给到 0.6：默认 0.4 时 8B 在同一提示上几乎逐字节复现，
rem 修复重试等于没重试；0.6 才有机会把'差一点够字数'的那次救回来
set "CREATORFLOW_LLM_TEMPERATURE=0.6"
rem 超时给足：8B 模型在 8GB 显存上出一篇策略要几十秒，30s 默认值会误判成失败
set "CREATORFLOW_LLM_TIMEOUT_S=180"
set "CREATORFLOW_LLM_MAX_ATTEMPTS=2"

echo [*] 模型：%MODEL%   地址：%CREATORFLOW_LLM_BASE_URL%
echo [*] 先自检（JSON 服从性 / 上下文 / 速度）...
echo.
"%PY%" scripts\check_local.py --base-url "%CREATORFLOW_LLM_BASE_URL%" --model "%MODEL%" --no-think
if errorlevel 1 (
  echo.
  echo [!] 自检没过。仍然启动界面，但请把上面的 ✗ 项解决后再演示。
  echo.
)

echo.
echo [*] 启动界面...
call start.bat
exit /b 0

:no_ollama
echo [x] 连不上 %BASE_URL%（Ollama 没在跑）。
echo.
echo     1) 开始菜单启动 Ollama，或在命令行执行：ollama serve
echo     2) 模型没装的话先装：ollama pull %MODEL%
echo        模型仓库慢的话，可以用本地 GGUF 导入：
echo          ollama create %MODEL% -f Modelfile.local
echo        （Modelfile.local 见 docs\local-model.md）
echo     3) 再双击本脚本
echo.
pause
exit /b 1

:no_python
echo [x] 没找到 Python。先装 Python 3.12，或用完整包里的 runtime。
pause
exit /b 1
