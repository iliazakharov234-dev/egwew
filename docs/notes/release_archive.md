# Релизный архив (этап 6, сборщик релиза)

Дата проверки: 2026-12-18. Среда: Windows, Python 3.13.15.

## Итоговый архив

| Параметр | Значение |
|---|---|
| Путь | `project\dist\availability-monitor-1.0.0.zip` |
| Размер ZIP | 239 921 байт (234,3 КБ) |
| SHA-256 | `63ce6e1f9b99665b1e403dec594991250574b738d532a8f580915b93ba20fc00` |
| Файл контрольной суммы | `project\dist\availability-monitor-1.0.0.zip.sha256` (97 байт, формат `<sha256>  availability-monitor-1.0.0.zip`) |
| Верхняя папка | `availability-monitor-1.0.0/` |
| Записей в ZIP | 64 (63 файла + `RELEASE_MANIFEST.txt`) |
| Суммарный размер без сжатия | 954 553 байта |

Воспроизводимая сборка из корня `project\`:

```powershell
python scripts\build_release_archive.py
```

Сборщик `scripts\build_release_archive.py` использует только стандартную
библиотеку Python, пишет ZIP с фиксированными метками времени (повторная
сборка при неизменных исходниках даёт тот же SHA-256), проверяет список
файлов до и после упаковки, пересчитывает SHA-256 и не оставляет временных
файлов в проекте. В сам архив сборщик не включается.

## Состав архива

| Группа | Файлов | Байт (без сжатия) | Содержимое |
|---|---:|---:|---|
| корень архива | 3 | 19 725 | `README.md` (13 144), `VERSION` (6, значение `1.0.0`), `RELEASE_MANIFEST.txt` (6 575) |
| `monitor\` | 27 | 408 981 | 23 файла `*.py` (ядро, `probes\`, `web\`) и 4 файла `monitor\web\static\` (`api.js`, `charts.js`, `pages.js`, `style.css`) |
| `demo\` | 1 | 38 165 | `target_app.py` |
| `scripts\` | 3 | 20 634 | `run_demo.ps1`, `bootstrap_demo.py`, `start_measurement.ps1` |
| `config\` | 1 | 1 604 | только `config.example.json` |
| `docs\` | 1 | 14 486 | только `db_schema.sql` |
| `tests\` | 28 | 450 958 | 23 файла `test_*.py` (9 core, 6 demo, 2 system, 6 web), `fakes.py`, 4 файла `fixtures\ping_*.txt` |
| **Итого** | **64** | **954 553** | |

`RELEASE_MANIFEST.txt` содержит список 63 файлов (без самого манифеста):
размер в байтах, SHA-256 и относительный путь.

Чего в архиве нет (проверено по итоговому ZIP): `data\`, `config\config.json`,
`docs\report_meta.json`, `docs\screenshots\`, `docs\report_src\`,
`docs\test_results\`, `docs\figures\`, `docs\Пояснительная_записка*`,
`docs\*.docx/*.pdf`, `tools\`, `dist\`, `build\`, `__pycache__`, `*.pyc`,
`.pytest_cache`, `.git`, баз данных, журналов, картинок, сохранённых паролей
и абсолютных путей исходного ПК.

## README внутри архива

Написан с нуля (не копия корневого `README.md`), 13 144 байта, разделы:

1. Назначение системы и версия архива.
2. Состав архива.
3. Требования к среде: Windows 10/11, Python 3.10+ в `PATH` (проверено на
   3.13.15), без установки библиотек, Word/Pandoc/Интернет/Git не нужны,
   только `127.0.0.1`; подсказка про `MONITOR_PYTHON`.
4. Быстрый запуск демонстрации: `powershell -ExecutionPolicy Bypass -File
   scripts\run_demo.ps1`, строки `LOGIN_ADMIN`, `PASSWORD_ADMIN`,
   `LOGIN_VIEWER`, `PASSWORD_VIEWER`, новые пароли при каждом запуске,
   `http://127.0.0.1:8080`, разделы `/summary`, `/targets`, `/incidents`,
   `/users`, остановка `Ctrl+C`, где смотреть данные.
5. Отказ демо-стенда и восстановление: `PUT /control/mode` с
   `{"mode":"error","error_code":503}` и `{"mode":"normal"}` (пример
   `Invoke-RestMethod`), `GET /control/status`, ориентиры по времени
   открытия (N = 3) и закрытия (M = 2) инцидента.
6. Автотесты: `python -m unittest discover -s tests`, 286 тестов, OK, офлайн,
   1–2 минуты, временные БД и порты, рабочие данные не затрагиваются.
7. Длительное измерение: `scripts\start_measurement.ps1`, 12–24 ч, отсутствие
   `docs\report_meta.json` в архиве и проверка только демо-стенда, `-Hours`
   и `-NoConfirm`.
8. Настройка: копирование `config.example.json` в `config.json`, параметры
   `server.port`, `demo.port`, `demo.control_port`, `database.path`,
   `logging.file`.
9. Данные (`data\monitor.db`, `data\logs\monitor.log`) и сброс удалением
   `data\` и `config\config.json` при остановленной системе.
10. Безопасность (только loopback, не выставлять в сеть).
11. Ограничения (нужны Python и Windows PowerShell, пароли видны в консоли,
    внешние адреса не включены).

Абсолютных путей вида `D:\УЧёба` в README нет (проверено скриптом проверки).

## Результаты проверки

### 1. Распаковка в чистый каталог

Архив распакован в `%TEMP%\opencode\release_check\clean copy\` (ASCII-путь
с пробелом). Результат: один каталог `availability-monitor-1.0.0\`, 64 файла,
954 553 байта; `VERSION` = `1.0.0`; `data\`, `config\config.json`,
`__pycache__`, `*.pyc` отсутствуют.

### 2. Полный набор тестов в распакованной копии

Команда из корня распакованной папки:

```powershell
python -X utf8 -m unittest discover -s tests
```

Результат: код возврата 0, `Ran 286 tests in 76.013s`, `OK`; общее время
процесса 76,52 с. Дополнительные файлы в архив добавлять не потребовалось.
Тесты создают временные БД и слушают свободные порты, файлы `data\` и
`config\config.json` не меняют (в чистой копии их до тестов не было).

### 3. Демонстрация в распакованной копии

Команда из корня распакованной папки:

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_demo.ps1 -AutoStopHours 0.003 -NoBrowser
```

Результат:

- код возврата 0, время 12,42 с; в выводе есть строки `LOGIN_ADMIN=admin`,
  `PASSWORD_ADMIN=...`, `LOGIN_VIEWER=viewer`, `PASSWORD_VIEWER=...`
  (пароли случайные, в отчёт не переносятся), «Демонстрация остановлена
  штатно»;
- созданы `config\config.json`, `data\monitor.db`, `data\logs\monitor.log`;
- в базе: `users` — 2 (`admin` с ролью `admin`, `viewer` с ролью `viewer`);
  `targets` — 1 (цель «Демо-стенд», `http://127.0.0.1:8081/health`, порт
  8081, проверки `tcp` и `http`, интервал 10 с, N = 3, M = 2, включена);
  `runs` — 2, оба успешные (`success = 1`, `status = success`);
  `incidents` — 0;
- после остановки порты 8080, 8081, 8082 на `127.0.0.1` свободны (проверка
  `TcpClient` с ожиданием 500 мс: соединение не устанавливается).

Дополнительная дымовая проверка в отдельной распаковке
(`%TEMP%\opencode\release_check\smoke copy\`, `-AutoStopHours 0.008
-NoBrowser`): `GET /login` вернул 200 и форму входа, `GET
/control/status` — `mode=normal`, `PUT /control/mode` с
`{"mode":"error","error_code":503}` — `mode=error`, возврат
`{"mode":"normal"}` — `mode=normal`; после остановки порты 8080–8082
закрыты, в выводе «Демонстрация остановлена штатно».

### 4. Проверка итогового ZIP

- `zipfile.testzip()` — ошибок нет; все 64 записи внутри
  `availability-monitor-1.0.0/`;
- запрещённых файлов (`data`, `config.json`, `__pycache__`, `*.pyc`, `*.db`,
  `*.log`, `tools`, `dist`, `screenshots`, `report_src`, `test_results`,
  `figures`, `report_meta.json`, `*.docx/pdf/png/svg`) — 0;
- поиск секретов и абсолютных путей по всем текстовым файлам архива (шаблон
  литерального `PASSWORD_ADMIN=...`/`PASSWORD_VIEWER=...` длиной от 8
  символов, `D:\У...`, заголовок SQLite) — совпадений нет;
  в `bootstrap_demo.py` пароль только подставляется из переменной;
- SHA-256 архива совпадает с содержимым
  `availability-monitor-1.0.0.zip.sha256`.

## Ограничения и замечания

- Сценарии `run_demo.ps1` и `start_measurement.ps1` берут интерпретатор из
  `MONITOR_PYTHON`, иначе используют `D:\Programs\Python\python.exe`, если
  он существует, иначе `python` из `PATH`. На другом ПК без этого пути
  используется `python` из `PATH`; при необходимости помогает
  `$env:MONITOR_PYTHON`.
- `docs\report_meta.json` намеренно не включён, поэтому
  `start_measurement.ps1` в архиве проверяет только демо-стенд; при
  добавлении файла с `measurement_targets` подхватит внешние адреса. По
  завершении сценарий создаёт `docs\test_results\long_measurement_session.json`.
- В README срок обнаружения отказа сформулирован как «ориентировочно через
  ~95 с (верхняя оценка N × интервал + таймаут; для демо-стенда с интервалом
  10 с обычно 20–35 с после переключения)»: формула из файла 01 при
  интервале 30 с даёт 95 с, при интервале 10 с — 35 с; в журнале интеграции
  инцидент открылся на третьем неудачном прогоне примерно через 20–30 с
  после переключения.
- Пароли демонстрационных пользователей видны в консоли запуска и в
  создаваемой БД в виде хешей; в архив они не попадают.
- Сценарии рассчитаны на Windows PowerShell; проверка выполнялась на
  Windows с Python 3.13.15.

## Как пересобрать и перепроверить

```powershell
# из корня project\
python scripts\build_release_archive.py
Get-Content dist\availability-monitor-1.0.0.zip.sha256

# распаковка в чистый каталог и проверки — из корня распакованной папки
python -X utf8 -m unittest discover -s tests
powershell -NoProfile -ExecutionPolicy Bypass -File scripts\run_demo.ps1 -AutoStopHours 0.003 -NoBrowser
```
