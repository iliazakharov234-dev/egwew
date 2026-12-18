# -*- coding: utf-8 -*-
<#
Длительное измерение (12–24 часа) — ручная операция после контрольной точки G3.

Сценарий спрашивает продолжительность, запускает демонстрационный стенд и
монитор вместе с веб-интерфейсом; внешние адреса берутся из
docs/report_meta.json (поле measurement_targets). Внешние адреса проверяются
не чаще одного раза в 30 с. Если адреса не заданы — проверяется только
демонстрационный стенд.

Во время измерения компьютер должен быть включён и не уходить в сон.
По завершении сценарий останавливает систему и сохраняет отметку о сеансе в
docs/test_results/long_measurement_session.json.

Параметры:
  -Hours H  продолжительность в часах (для обычного запуска 12–24; меньше 12 —
            только для короткой проверки сценария, предупреждение выводится);
  -NoConfirm пропустить запрос подтверждения (для автоматической проверки).
#>
[CmdletBinding()]
param(
    [double]$Hours = 0,
    [switch]$NoConfirm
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

$invariant = [System.Globalization.CultureInfo]::InvariantCulture
if ($Hours -le 0) {
    while ($true) {
        $answer = Read-Host 'Продолжительность измерения в часах (12–24)'
        $parsed = 0.0
        $text = ([string]$answer).Trim().Replace(',', '.')
        if ([double]::TryParse($text, [System.Globalization.NumberStyles]::Float, $invariant, [ref]$parsed)) {
            if ($parsed -ge 12.0 -and $parsed -le 24.0) {
                $Hours = $parsed
                break
            }
        }
        Write-Host 'Введите число от 12 до 24.'
    }
} elseif ($Hours -gt 24.0) {
    Write-Error 'Продолжительность измерения не может превышать 24 часа.'
    exit 2
}

if ($Hours -lt 12.0) {
    Write-Host ("Внимание: короткий тестовый режим {0} ч (обычное измерение — 12–24 ч)." -f $Hours.ToString($invariant))
}
if ($Hours -lt 0.005) {
    Write-Error 'Продолжительность измерения слишком мала.'
    exit 2
}

$exampleConfig = Join-Path $projectRoot 'config\config.example.json'
$configPath = Join-Path $projectRoot 'config\config.json'
if (-not (Test-Path -LiteralPath $configPath)) {
    Copy-Item -LiteralPath $exampleConfig -Destination $configPath
    Write-Host 'Создан файл настроек config\config.json из config\config.example.json.'
}

$reportMetaPath = Join-Path $projectRoot 'docs\report_meta.json'
$targetsText = 'демонстрационный стенд (внешние адреса не заданы)'
if (Test-Path -LiteralPath $reportMetaPath) {
    try {
        $meta = Get-Content -LiteralPath $reportMetaPath -Encoding UTF8 -Raw | ConvertFrom-Json
        $list = @()
        if ($null -ne $meta.measurement_targets) {
            foreach ($item in @($meta.measurement_targets)) {
                if ($item -is [string]) {
                    $list += $item
                } elseif ($null -ne $item.url) {
                    $list += [string]$item.url
                }
            }
        }
        if ($list.Count -gt 0) {
            $targetsText = ($list -join ', ')
        }
    } catch {
        Write-Host 'Не удалось прочитать список адресов из report_meta.json — будет использован только стенд.'
    }
}

Write-Host ''
Write-Host 'Длительное измерение системы мониторинга'
Write-Host ("Продолжительность: {0} ч" -f $Hours.ToString($invariant))
Write-Host ("Внешние адреса: {0}" -f $targetsText)
Write-Host 'Во время измерения компьютер должен быть включён и не уходить в сон.'
Write-Host ''

if (-not $NoConfirm) {
    $confirm = Read-Host 'Начать измерение? (Enter — начать, иное — отмена)'
    if ($confirm -ne '') {
        Write-Host 'Запуск отменён.'
        exit 0
    }
}

Write-Host 'Подготовка базы данных, учётных записей и целей измерения...'
$bootstrapScript = Join-Path $projectRoot 'scripts\bootstrap_demo.py'
& $python $bootstrapScript --config $configPath --mode measurement --report-meta $reportMetaPath
if ($LASTEXITCODE -ne 0) {
    Write-Error "Не удалось подготовить измерение (код $LASTEXITCODE)."
    exit 1
}

$startUtc = [DateTime]::UtcNow
$plannedEndUtc = $startUtc.AddHours($Hours)
Write-Host ''
Write-Host ("Начало (UTC): {0:yyyy-MM-ddTHH:mm:ssZ}" -f $startUtc)
Write-Host ("Окончание (UTC): {0:yyyy-MM-ddTHH:mm:ssZ}" -f $plannedEndUtc)
Write-Host 'Веб-интерфейс: http://127.0.0.1:8080 (логин admin, пароль напечатан выше).'
Write-Host 'Для досрочной остановки нажмите Ctrl+C.'
Write-Host ''

$monitorArgs = @(
    '-m', 'monitor', '--config', $configPath, 'demo',
    '--auto-stop-hours', $Hours.ToString($invariant)
)
$exitCode = 0
try {
    & $python @monitorArgs
    $exitCode = $LASTEXITCODE
} finally {
    $endUtc = [DateTime]::UtcNow
}

$resultDir = Join-Path $projectRoot 'docs\test_results'
if (-not (Test-Path -LiteralPath $resultDir)) {
    New-Item -ItemType Directory -Path $resultDir -Force | Out-Null
}
$session = [ordered]@{
    kind = 'long_measurement'
    planned_hours = $Hours
    started_utc = $startUtc.ToString('yyyy-MM-ddTHH:mm:ssZ')
    planned_end_utc = $plannedEndUtc.ToString('yyyy-MM-ddTHH:mm:ssZ')
    finished_utc = $endUtc.ToString('yyyy-MM-ddTHH:mm:ssZ')
    exit_code = $exitCode
    targets = $targetsText
    database = 'data/monitor.db'
    log = 'data/logs/monitor.log'
}
$sessionPath = Join-Path $resultDir 'long_measurement_session.json'
try {
    $json = $session | ConvertTo-Json -Depth 4
    [System.IO.File]::WriteAllText($sessionPath, $json + [Environment]::NewLine, (New-Object System.Text.UTF8Encoding($false)))
} catch {
    Write-Host 'Не удалось сохранить отметку о сеансе измерения.'
}

if ($exitCode -eq 0) {
    Write-Host ''
    Write-Host 'Длительное измерение завершено. Напишите агенту: «Длительное измерение завершено».'
} else {
    Write-Host ''
    Write-Host "Измерение завершилось с кодом $exitCode (подробности в data\logs\monitor.log)."
}
exit $exitCode
