# -*- coding: utf-8 -*-
<#
Проверка и финализация курсовой работы.

Что делает скрипт:
  1) открывает docs\Курсовая_работа_Захаров.docx в отдельном процессе Word (COM);
  2) обновляет поля (содержание, номера страниц), сохраняет документ;
  3) считает страницы всего документа и до первого приложения, выводит страницы разделов;
  4) экспортирует PDF в docs\Курсовая_работа_Захаров.pdf;
  5) запускает tools\check_report.py для проверки критериев готовности.

Word запускается только собственный (New-Object -ComObject Word.Application),
всегда закрывается в finally; чужие процессы Word не затрагиваются.
#>
[CmdletBinding()]
param(
    [string]$DocxPath = '',
    [string]$PdfPath = '',
    [switch]$SkipPythonCheck
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
Set-Location -LiteralPath $projectRoot

try { [Console]::OutputEncoding = [System.Text.Encoding]::UTF8 } catch { }
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

$python = $env:MONITOR_PYTHON
if ([string]::IsNullOrWhiteSpace($python)) {
    if (Test-Path -LiteralPath 'D:\Programs\Python\python.exe') {
        $python = 'D:\Programs\Python\python.exe'
    } else {
        $python = 'python'
    }
}

if ([string]::IsNullOrWhiteSpace($DocxPath)) {
    $DocxPath = Join-Path $projectRoot 'docs\Курсовая_работа_Захаров.docx'
}
if ([string]::IsNullOrWhiteSpace($PdfPath)) {
    $PdfPath = Join-Path $projectRoot 'docs\Курсовая_работа_Захаров.pdf'
}
if (-not (Test-Path -LiteralPath $DocxPath)) {
    Write-Error "Не найден документ: $DocxPath"
    exit 1
}

$docxFull = (Resolve-Path -LiteralPath $DocxPath).Path
if (Test-Path -LiteralPath $PdfPath) {
    Remove-Item -LiteralPath $PdfPath -Force -ErrorAction SilentlyContinue
}
$pdfDir = Split-Path -Parent $PdfPath
if (-not (Test-Path -LiteralPath $pdfDir)) {
    New-Item -ItemType Directory -Path $pdfDir -Force | Out-Null
}
$pdfFull = [System.IO.Path]::GetFullPath($PdfPath)

$word = $null
$doc = $null
$totalPages = 0
$pagesBeforeAppendix = 0
$annotationChars = 0
$sectionInfo = @()

try {
    $word = New-Object -ComObject Word.Application
    $word.Visible = $false
    $word.DisplayAlerts = 0
    try { $word.AutomationSecurity = 3 } catch { }
    $doc = $word.Documents.Open($docxFull, $false, $false)

    # Обновление полей и содержания (двукратно — для номеров страниц)
    for ($pass = 0; $pass -lt 2; $pass++) {
        $doc.Fields.Update() | Out-Null
        $tocCount = $doc.TablesOfContents.Count
        for ($i = 1; $i -le $tocCount; $i++) {
            $doc.TablesOfContents.Item($i).Update() | Out-Null
        }
        $doc.Repaginate() | Out-Null
    }
    # Оформление стилей содержания (Word создаёт встроенные toc 1 / toc 2)
    try {
        $tocStyle1 = $doc.Styles.Item(-20)   # wdStyleTOC1
        $tocStyle1.Font.Name = 'Times New Roman'
        $tocStyle1.Font.Size = 14
        $tocStyle1.ParagraphFormat.SpaceBefore = 0
        $tocStyle1.ParagraphFormat.SpaceAfter = 0
        $tocStyle1.ParagraphFormat.LineSpacingRule = 0
        $tocStyle1.ParagraphFormat.LeftIndent = 0
    } catch { }
    try {
        $tocStyle2 = $doc.Styles.Item(-21)   # wdStyleTOC2
        $tocStyle2.Font.Name = 'Times New Roman'
        $tocStyle2.Font.Size = 14
        $tocStyle2.ParagraphFormat.SpaceBefore = 0
        $tocStyle2.ParagraphFormat.SpaceAfter = 0
        $tocStyle2.ParagraphFormat.LineSpacingRule = 0
        $tocStyle2.ParagraphFormat.LeftIndent = 10
    } catch { }
    $doc.Fields.Update() | Out-Null
    $tocCount = $doc.TablesOfContents.Count
    for ($i = 1; $i -le $tocCount; $i++) {
        $doc.TablesOfContents.Item($i).Update() | Out-Null
    }
    $doc.Repaginate() | Out-Null
    $doc.Save()

    $totalPages = [int]$doc.ComputeStatistics(2)  # wdStatisticPages

    $appendixStartPage = 0
    $paraCount = $doc.Paragraphs.Count
    for ($i = 1; $i -le $paraCount; $i++) {
        $p = $doc.Paragraphs.Item($i)
        $text = [string]$p.Range.Text
        $clean = $text.Trim([char]13, [char]10, [char]9, [char]32)
        $isHeading1 = ($p.OutlineLevel -eq 1)
        if ($isHeading1 -and $clean.Length -gt 0) {
            $page = [int]$p.Range.Information(3)  # wdActiveEndPageNumber
            $sectionInfo += [pscustomobject]@{ Title = $clean; Page = $page }
            if ($clean -match '^ПРИЛОЖЕНИЕ\s+А' -and $appendixStartPage -eq 0) {
                $appendixStartPage = $page
            }
        }
    }

    if ($appendixStartPage -gt 0) {
        $pagesBeforeAppendix = $appendixStartPage - 1
    } else {
        $pagesBeforeAppendix = $totalPages
    }

    # Экспорт PDF
    $doc.ExportAsFixedFormat($pdfFull, 17)  # wdExportFormatPDF
    $doc.Close($false) | Out-Null
    $doc = $null
    $word.Quit() | Out-Null
} catch {
    Write-Host "ОШИБКА Word COM: $($_.Exception.Message)"
    if ($null -ne $doc) {
        try { $doc.Close($false) } catch { }
    }
    if ($null -ne $word) {
        try { $word.Quit() } catch { }
    }
    exit 1
} finally {
    if ($null -ne $doc) {
        try { [System.Runtime.InteropServices.Marshal]::ReleaseComObject($doc) | Out-Null } catch { }
    }
    if ($null -ne $word) {
        try { [System.Runtime.InteropServices.Marshal]::ReleaseComObject($word) | Out-Null } catch { }
    }
    [GC]::Collect()
    [GC]::WaitForPendingFinalizers()
}

Write-Host "Страниц всего (с приложениями): $totalPages"
Write-Host "Страниц до приложений:          $pagesBeforeAppendix"
Write-Host "PDF:                            $pdfFull"
Write-Host ''
Write-Host 'Разделы (начальная страница, объём):'
for ($i = 0; $i -lt $sectionInfo.Count; $i++) {
    $cur = $sectionInfo[$i]
    $nextPage = if ($i + 1 -lt $sectionInfo.Count) { $sectionInfo[$i + 1].Page } else { $totalPages + 1 }
    $len = [Math]::Max(0, $nextPage - $cur.Page)
    $title = $cur.Title
    if ($title.Length -gt 70) { $title = $title.Substring(0, 70) + '…' }
    Write-Host ("  с. {0,3}  ({1,3} с.)  {2}" -f $cur.Page, $len, $title)
}
Write-Host ''

if (-not $SkipPythonCheck) {
    $checkScript = Join-Path $projectRoot 'tools\check_report.py'
    & $python $checkScript --docx $docxFull --pdf $pdfFull --total-pages $totalPages --pages-before-appendix $pagesBeforeAppendix
    $checkCode = $LASTEXITCODE
    if ($checkCode -ne 0) {
        Write-Host "Проверка check_report.py завершилась с ошибками (код $checkCode)."
        exit $checkCode
    }
}
Write-Host 'Проверка курсовой работы завершена успешно.'
exit 0
