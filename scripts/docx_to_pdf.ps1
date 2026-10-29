#Requires -Version 7.0
<#
.SYNOPSIS
  DOCX → PDF（走本机 Word COM，不引入 pywin32 依赖）。

.DESCRIPTION
  比赛材料导出用。Word 必须已安装；脚本不弹窗、不留临时进程。
  用法：
    pwsh -File scripts/docx_to_pdf.ps1 -Docx docs\deliverables\dist\ai-usage.docx -Pdf docs\deliverables\dist\ai-usage.pdf
#>
param(
    [Parameter(Mandatory = $true)][string]$Docx,
    [Parameter(Mandatory = $false)][string]$Pdf
)

$ErrorActionPreference = "Stop"

$docxPath = (Resolve-Path -LiteralPath $Docx).Path
if (-not $Pdf) {
    $Pdf = [System.IO.Path]::ChangeExtension($docxPath, ".pdf")
} elseif (-not [System.IO.Path]::IsPathRooted($Pdf)) {
    $Pdf = [System.IO.Path]::GetFullPath((Join-Path (Get-Location) $Pdf))
}
$pdfPath = $Pdf
$pdfDir = Split-Path -Parent $pdfPath
if ($pdfDir -and -not (Test-Path -LiteralPath $pdfDir)) {
    New-Item -ItemType Directory -Path $pdfDir -Force | Out-Null
}
if (Test-Path -LiteralPath $pdfPath) {
    Remove-Item -LiteralPath $pdfPath -Force
}

$word = $null
$doc = $null
try {
    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0
    $doc = $word.Documents.Open($docxPath, $false, $true)   # ReadOnly
    $doc.Fields.Update() | Out-Null
    # 17 = wdFormatPDF
    $doc.SaveAs2($pdfPath, 17)
    $doc.Close(0)
    $doc = $null
} finally {
    if ($doc) { try { $doc.Close(0) } catch { } }
    if ($word) { try { $word.Quit() } catch { } }
    [System.Runtime.InteropServices.Marshal]::ReleaseComObject($word) | Out-Null
    [GC]::Collect()
}

if (-not (Test-Path -LiteralPath $pdfPath)) {
    throw "PDF 未生成：$pdfPath"
}
$size = (Get-Item -LiteralPath $pdfPath).Length
Write-Output ("OK {0}  ({1:N0} 字节)" -f $pdfPath, $size)
