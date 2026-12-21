#Requires -Version 7.0
<#
.SYNOPSIS
  把 CreatorFlow 打包成单文件 exe（Windows）。

.DESCRIPTION
  两步：先用标准库生成图标（assets/creatorflow.ico），再交给 PyInstaller。
  产物在 dist_exe\CreatorFlow.exe，约 300 MB——单文件版把 Streamlit 前端与
  pandas/pyarrow 一起塞了进去，这是「一个文件」的代价；首次启动要解压到临时目录，
  比源码模式慢 5–10 秒，之后由系统缓存。

  注意：不要用 `.venv\Scripts\pyinstaller.exe`（uv 生成的 trampoline 会报
  "failed to canonicalize script path"），走 `python -m PyInstaller`。

.EXAMPLE
  pwsh -File scripts\build_exe.ps1
#>
[CmdletBinding()]
param(
    [switch]$SkipIcon
)

$ErrorActionPreference = 'Stop'
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$python = Join-Path $root '.venv\Scripts\python.exe'
if (-not (Test-Path $python)) {
    throw "找不到 .venv\Scripts\python.exe；先按 README 建好虚拟环境。"
}

if (-not $SkipIcon) {
    & $python scripts\make_icon.py
    if ($LASTEXITCODE -ne 0) { throw '生成图标失败。' }
}

& $python -m PyInstaller CreatorFlow.spec --noconfirm --distpath dist_exe --workpath build\pyi
if ($LASTEXITCODE -ne 0) { throw "PyInstaller 失败（exit $LASTEXITCODE）。" }

$exe = Join-Path $root 'dist_exe\CreatorFlow.exe'
if (-not (Test-Path $exe)) { throw '没有产出 dist_exe\CreatorFlow.exe。' }

$size = [math]::Round((Get-Item $exe).Length / 1MB, 1)
Write-Host ""
Write-Host "[ok] $exe" -ForegroundColor Green
Write-Host "     $size MB"
Write-Host "     双击即可运行；data/、exports/、logs/ 会建在 exe 旁边。" -ForegroundColor DarkGray
