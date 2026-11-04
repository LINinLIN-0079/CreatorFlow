#Requires -Version 7.0
<#
.SYNOPSIS
    分块并行下载大文件（给国内镜像用）。

.DESCRIPTION
    校园网/办公网常见情况：单连接被限速到几百 KB/s，但多连接总带宽还在。
    本机实测 ModelScope 单连接 0.4 MB/s，4 路并行 3.6 MB/s，差 8 倍。
    所以这个脚本按 Range 切块、并发下载、逐块校验长度，最后按顺序拼接。
    任何一块失败只重下那一块，不需要从头再来。

.EXAMPLE
    pwsh -File scripts\fetch_gguf.ps1 `
        -Url "https://modelscope.cn/api/v1/models/Qwen/Qwen3-8B-GGUF/repo?Revision=master&FilePath=Qwen3-8B-Q4_K_M.gguf" `
        -Out "$env:USERPROFILE\Downloads\Qwen3-8B-Q4_K_M.gguf"
#>
param(
    [Parameter(Mandatory = $true)][string]$Url,
    [Parameter(Mandatory = $true)][string]$Out,
    [int]$ChunkMB = 64,
    [int]$Parallel = 6,
    [int]$Retries = 6
)

$ErrorActionPreference = 'Stop'
$outPath = [System.IO.Path]::GetFullPath($Out)
$partDir = "$outPath.parts"
New-Item -ItemType Directory -Path (Split-Path -Parent $outPath) -Force | Out-Null
New-Item -ItemType Directory -Path $partDir -Force | Out-Null

# 1) 先问总长度（HEAD 常被镜像忽略，用 Range:0-0 读 Content-Range）
$probe = & curl.exe -sS -L --max-time 30 -r 0-0 -o NUL -D - $Url 2>&1 | Out-String
if ($probe -notmatch 'content-range:\s*bytes\s+\d+-\d+/(\d+)') {
    throw "拿不到文件总长度（该镜像可能不支持 Range）：`n$probe"
}
$total = [int64]$Matches[1]
$chunkBytes = [int64]$ChunkMB * 1MB
$count = [int][Math]::Ceiling($total / $chunkBytes)
Write-Host ("文件 {0:N0} MB，切 {1} 块 × {2} MB，并发 {3}" -f ($total / 1MB), $count, $ChunkMB, $Parallel)

function Get-ChunkPath([int]$Index) { Join-Path $partDir ("part{0:D4}" -f $Index) }

function Test-Chunk([int]$Index) {
    $start = [int64]$Index * $chunkBytes
    $end = [Math]::Min($start + $chunkBytes - 1, $total - 1)
    $expected = $end - $start + 1
    $file = Get-ChunkPath $Index
    return (Test-Path $file) -and ((Get-Item $file).Length -eq $expected)
}

function Start-Chunk([int]$Index) {
    $start = [int64]$Index * $chunkBytes
    $end = [Math]::Min($start + $chunkBytes - 1, $total - 1)
    $file = Get-ChunkPath $Index
    if (Test-Path $file) { Remove-Item $file -Force }
    # Start-Process 不会替参数加引号：路径里有空格就必须自己带上，否则 curl 会把文件写到别处
    $argLine = '-sS -L --max-time 3600 --retry 3 --retry-delay 2 -r {0}-{1} -o "{2}" "{3}"' -f $start, $end, $file, $Url
    $p = Start-Process -FilePath 'curl.exe' -ArgumentList $argLine -PassThru -WindowStyle Hidden
    return [pscustomobject]@{ Index = $Index; Proc = $p; Tries = 1 }
}

# 2) 并发调度：维持 $Parallel 个 curl 进程，谁先结束就补谁
$pending = [System.Collections.Generic.Queue[int]]::new()
foreach ($i in 0..($count - 1)) { if (-not (Test-Chunk $i)) { $pending.Enqueue($i) } }
Write-Host ("待下载 {0} 块，已完成 {1} 块" -f $pending.Count, ($count - $pending.Count))

$active = @()
$lastReport = Get-Date
while ($pending.Count -gt 0 -or $active.Count -gt 0) {
    while ($active.Count -lt $Parallel -and $pending.Count -gt 0) {
        $active += Start-Chunk $pending.Dequeue()
    }
    Start-Sleep -Milliseconds 500
    $finished = $active | Where-Object { $_.Proc.HasExited }
    foreach ($job in $finished) {
        $active = $active | Where-Object { $_.Index -ne $job.Index }
        if (Test-Chunk $job.Index) { continue }
        if ($job.Tries -ge $Retries) { throw "块 $($job.Index) 连续 $Retries 次失败" }
        $active += Start-Chunk $job.Index
        ($active | Where-Object { $_.Index -eq $job.Index }).Tries = $job.Tries + 1
    }
    if (((Get-Date) - $lastReport).TotalSeconds -ge 10) {
        $done = (0..($count - 1) | Where-Object { Test-Chunk $_ }).Count
        $got = (Get-ChildItem $partDir -File | Measure-Object Length -Sum).Sum
        Write-Host ("  {0}/{1} 块  已落盘 {2:N0} MB / {3:N0} MB" -f $done, $count, ($got / 1MB), ($total / 1MB))
        $lastReport = Get-Date
    }
}

# 3) 拼接 + 校验总长度
if (Test-Path $outPath) { Remove-Item $outPath -Force }
$dest = [System.IO.File]::Create($outPath)
try {
    foreach ($i in 0..($count - 1)) {
        $src = [System.IO.File]::OpenRead((Get-ChunkPath $i))
        try { $src.CopyTo($dest) } finally { $src.Dispose() }
    }
} finally { $dest.Dispose() }

$final = (Get-Item $outPath).Length
if ($final -ne $total) { throw "拼接后大小 $final ≠ 期望 $total" }
Remove-Item $partDir -Recurse -Force
Write-Host ("完成：{0}  ({1:N0} MB)" -f $outPath, ($final / 1MB)) -ForegroundColor Green
