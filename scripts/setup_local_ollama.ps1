#Requires -Version 7.0
<#
.SYNOPSIS
    装 Ollama、导入本地 Qwen3 GGUF、跑一次自检。给本机和实训机共用。

.DESCRIPTION
    为什么需要这个脚本：本项目的模型调用只有一处 OpenAI 兼容地址
    （services/llm_client.py:589），所以只要有一个本地 OpenAI 兼容服务就能跑，
    Ollama 是最省事的那种。但"装引擎 + 把 gguf 变成模型 + 自检"三步容易漏，
    漏了就会看到"连不上 11434"或者"降级成 mock"却不知道卡在哪。

    脚本按顺序做四件事，每步失败都直接停下并给原因：
      1) 装 Ollama（静默）；已装则跳过
      2) 确认 11434 在服务（没起就后台拉起 ollama serve）
      3) ollama create 把 ./Qwen3-8B-Q4_K_M.gguf 变成名为 qwen3-8b-local 的模型
      4) 跑 scripts/check_local.py 自检

.EXAMPLE
    pwsh -File scripts\setup_local_ollama.ps1 -Installer "D:\...\OllamaSetup.exe"
    pwsh -File scripts\setup_local_ollama.ps1 -Installer "..." -ModelsDir "D:\ollama-models"
#>
param(
    [string]$Installer,
    [string]$ModelsDir = (Join-Path $PSScriptRoot '..\..\ollama-models'),
    [string]$ModelName = 'qwen3-8b-local',
    [string]$GgufName = 'Qwen3-8B-Q4_K_M.gguf',
    [switch]$SkipInstall
)

$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$modelsDir = [System.IO.Path]::GetFullPath($ModelsDir)

function Find-Ollama {
    $cmd = Get-Command ollama.exe -ErrorAction SilentlyContinue
    if ($cmd) { return $cmd.Source }
    foreach ($candidate in @(
            "$env:LOCALAPPDATA\Programs\Ollama\ollama.exe",
            "$env:ProgramFiles\Ollama\ollama.exe")) {
        if (Test-Path $candidate) { return $candidate }
    }
    return $null
}

function Wait-Port([int]$Port, [int]$Seconds) {
    $deadline = (Get-Date).AddSeconds($Seconds)
    while ((Get-Date) -lt $deadline) {
        if (Test-NetConnection -ComputerName 127.0.0.1 -Port $Port -InformationLevel Quiet -WarningAction SilentlyContinue) {
            return $true
        }
        Start-Sleep -Milliseconds 500
    }
    return $false
}

# 1) 安装
$ollama = Find-Ollama
if (-not $ollama -and -not $SkipInstall) {
    if (-not $Installer) { throw "没找到 ollama.exe，也没给 -Installer 安装包路径" }
    $Installer = (Resolve-Path $Installer).Path
    Write-Host "安装 $Installer（约 1.6GB，静默约 1 分钟）…"
    # Ollama 的 Windows 安装包是 Inno Setup 构建的（app/ollama.iss），用 Inno 的静默开关
    $p = Start-Process -FilePath $Installer -ArgumentList '/VERYSILENT /NORESTART /SUPPRESSMSGBOXES' -PassThru -Wait
    if ($p.ExitCode -ne 0) { throw "安装器返回 $($p.ExitCode)" }
    $ollama = Find-Ollama
    if (-not $ollama) { throw "安装完成但找不到 ollama.exe（可能在 %LOCALAPPDATA%\Programs\Ollama）" }
}
if (-not $ollama) { throw "没有 ollama.exe，且跳过了安装" }
Write-Host "ollama: $ollama"

# 2) 服务
if (-not (Wait-Port 11434 2)) {
    Write-Host "11434 未监听，后台启动 ollama serve …"
    Start-Process -FilePath $ollama -ArgumentList 'serve' -WindowStyle Hidden
    if (-not (Wait-Port 11434 40)) { throw "ollama serve 起了 40 秒仍未监听 11434，看 %LOCALAPPDATA%\Ollama\server.log" }
}
Write-Host "11434 OK"

# 3) 导入 gguf
$gguf = Join-Path $modelsDir $GgufName
if (-not (Test-Path $gguf)) { throw "找不到模型文件 $gguf" }
$sizeGB = [math]::Round((Get-Item $gguf).Length / 1GB, 2)
Write-Host "导入 $GgufName（$sizeGB GB）→ $ModelName …"
Push-Location $modelsDir
try {
    & $ollama create $ModelName -f 'Modelfile.local'
    if ($LASTEXITCODE -ne 0) { throw "ollama create 失败（返回 $LASTEXITCODE）" }
} finally { Pop-Location }

& $ollama list
if ($LASTEXITCODE -ne 0) { throw "ollama list 失败" }

# 4) 自检
Write-Host "`n跑本地链路自检 …"
& (Join-Path $root '.venv\Scripts\python.exe') (Join-Path $root 'scripts\check_local.py') --model $ModelName
if ($LASTEXITCODE -ne 0) {
    Write-Host "`n自检未通过（返回码 $LASTEXITCODE）：先看上面的结论行，不要直接改业务代码。" -ForegroundColor Yellow
    exit $LASTEXITCODE
}
Write-Host "`n本地链路可用。接着跑：start_local.bat $ModelName" -ForegroundColor Green
