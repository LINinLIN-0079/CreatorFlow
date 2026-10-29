#Requires -Version 7.0
<#
.SYNOPSIS
    阶段收口检查：pytest + 无 .env 启动冒烟。

.DESCRIPTION
    每个阶段结束（G0~G5）都跑这一条，避免"我觉得能跑"式的自我汇报。
    - 不读 .env：复制 .env 到 .env.bak 后临时移走，验证真正的默认路径；
    - 冒烟用真实进程 + health 轮询，而不是只看日志有没有报错。

.EXAMPLE
    pwsh -File scripts/phase_check.ps1
    pwsh -File scripts/phase_check.ps1 -Quick   # 只跑测试，不起服务
#>
[CmdletBinding()]
param(
    [switch]$Quick,
    [int]$Port = 8551
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
Set-Location $root

$py = Join-Path $root ".venv\Scripts\python.exe"
if (-not (Test-Path $py)) {
    throw "未找到虚拟环境。请先执行：uv venv --python 3.12 ; uv sync --extra dev"
}
$env:PYTHONIOENCODING = "utf-8"

Write-Host "== 1/3 解释器版本 ==" -ForegroundColor Cyan
& $py -c "import sys; print(sys.version)"
if ($LASTEXITCODE -ne 0) { throw "解释器不可用" }

Write-Host "== 2/3 测试 ==" -ForegroundColor Cyan
& $py -m pytest -q
if ($LASTEXITCODE -ne 0) { throw "pytest 未通过，先修测试再谈阶段完成" }

if ($Quick) {
    Write-Host "== 3/3 跳过启动冒烟（-Quick）==" -ForegroundColor Yellow
    return
}

Write-Host "== 3/3 无 .env 启动冒烟 ==" -ForegroundColor Cyan
$envPath = Join-Path $root ".env"
$stash = Join-Path $root ".env.phasecheck-stash"
$moved = $false
if (Test-Path $envPath) {
    Move-Item -Path $envPath -Destination $stash -Force
    $moved = $true
    Write-Host "已临时移走 .env（验证无密钥路径）"
} else {
    Write-Host "当前没有 .env（本来就是无密钥路径）"
}

$buildDir = Join-Path $root "build"
New-Item -ItemType Directory -Force -Path $buildDir | Out-Null
$outLog = Join-Path $buildDir "phase-check-streamlit.log"
$errLog = Join-Path $buildDir "phase-check-streamlit.err.log"

try {
    $proc = Start-Process -FilePath $py `
        -ArgumentList @("-m", "streamlit", "run", "app.py",
            "--server.headless", "true",
            "--server.port", "$Port",
            "--browser.gatherUsageStats", "false") `
        -PassThru -WindowStyle Hidden `
        -RedirectStandardOutput $outLog -RedirectStandardError $errLog

    $ready = $false
    for ($i = 0; $i -lt 60; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/_stcore/health" `
                -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -eq 200 -and $resp.Content.Trim() -eq "ok") { $ready = $true; break }
        } catch { }
        if ($proc.HasExited) { break }
    }
    if (-not $ready) {
        Get-Content $errLog -Encoding utf8 -ErrorAction SilentlyContinue | Select-Object -Last 20
        throw "启动冒烟失败：60 次轮询内 health 未返回 ok"
    }
    Write-Host "启动冒烟通过：http://127.0.0.1:$Port/_stcore/health -> ok" -ForegroundColor Green
}
finally {
    if ($proc -and -not $proc.HasExited) {
        $proc.Kill()
        $proc.WaitForExit(5000) | Out-Null
    }
    if ($moved) {
        Move-Item -Path $stash -Destination $envPath -Force
        Write-Host "已恢复 .env"
    }
}
