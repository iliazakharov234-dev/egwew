# -*- coding: utf-8 -*-
<#
Демонстрационный запуск системы мониторинга (этап 4, контрольная точка G3).

Что делает сценарий:
  1) готовит config/config.json из config/config.example.json, если его нет;
  2) создаёт (обновляет) демонстрационные учётные записи admin и viewer
     со случайными паролями и печатает их в консоль;
  3) запускает `python -m monitor demo`: демонстрационный стенд на
     127.0.0.1:8081, базу SQLite и веб-интерфейс на http://127.0.0.1:8080;
  4) после готовности веб-сервера открывает браузер (если не указан -NoBrowser).

Остановка — Ctrl+C; при этом монитор, веб-сервер и демонстрационный стенд
завершаются штатно.

Параметры (необязательные):
  -AutoStopHours H  автоматическая остановка через H часов (для проверки);
  -NoBrowser        не открывать браузер.
#>
[CmdletBinding()]
param(
    [double]$AutoStopHours = 0,
    [switch]$NoBrowser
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

$exampleConfig = Join-Path $projectRoot 'config\config.example.json'
$configPath = Join-Path $projectRoot 'config\config.json'
if (-not (Test-Path -LiteralPath $configPath)) {
    Copy-Item -LiteralPath $exampleConfig -Destination $configPath
    Write-Host 'Создан файл настроек config\config.json из config\config.example.json.'
}

Write-Host 'Подготовка демонстрации (учётные записи и база данных)...'
$bootstrapScript = Join-Path $projectRoot 'scripts\bootstrap_demo.py'
& $python $bootstrapScript --config $configPath --mode demo
if ($LASTEXITCODE -ne 0) {
    Write-Error "Не удалось подготовить демонстрацию (код $LASTEXITCODE)."
    exit 1
}

Write-Host ''
Write-Host 'Логин администратора: admin (пароль напечатан выше в строке PASSWORD_ADMIN).'
Write-Host 'Логин наблюдателя:   viewer (пароль напечатан выше в строке PASSWORD_VIEWER).'
Write-Host 'Веб-интерфейс:       http://127.0.0.1:8080'
Write-Host 'Для остановки нажмите Ctrl+C.'
Write-Host ''

$browserJob = $null
if (-not $NoBrowser) {
    $browserJob = Start-Job -ScriptBlock {
        $deadline = (Get-Date).AddSeconds(40)
        while ((Get-Date) -lt $deadline) {
            try {
                $request = [System.Net.HttpWebRequest]::Create('http://127.0.0.1:8080/login')
                $request.Timeout = 500
                $request.ReadWriteTimeout = 500
                $request.AllowAutoRedirect = $false
                $response = $request.GetResponse()
                $response.Close()
                Start-Process 'http://127.0.0.1:8080'
                return
            } catch [System.Net.WebException] {
                if ($null -ne $_.Exception.Response) {
                    try { $_.Exception.Response.Close() } catch { }
                    Start-Process 'http://127.0.0.1:8080'
                    return
                }
            } catch { }
            Start-Sleep -Milliseconds 200
        }
    }
}

$monitorArgs = @('-m', 'monitor', '--config', $configPath, 'demo')
if ($AutoStopHours -gt 0) {
    $invariant = [System.Globalization.CultureInfo]::InvariantCulture
    $monitorArgs += @('--auto-stop-hours', $AutoStopHours.ToString($invariant))
}

$exitCode = 0
try {
    & $python @monitorArgs
    $exitCode = $LASTEXITCODE
} finally {
    if ($null -ne $browserJob) {
        try { Wait-Job $browserJob -Timeout 2 | Out-Null } catch { }
        try { Remove-Job $browserJob -Force -ErrorAction SilentlyContinue } catch { }
    }
}

if ($exitCode -eq 0) {
    Write-Host 'Демонстрация остановлена штатно.'
} else {
    Write-Host "Монитор завершился с кодом $exitCode."
}
exit $exitCode
