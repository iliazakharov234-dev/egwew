# Единый исполняемый файл Monitor.exe и переупаковка архива (этап 6)

Дата проверки: 2026-12-18. Среда: Windows, Python 3.13.15, PyInstaller 6.22.3
(другие упаковщики и сторонние пакеты не использовались).

## Что сделано

1. **Единый standalone-файл `dist\Monitor.exe`** (PyInstaller `--onefile --console`,
   имя `Monitor`, внутри интерпретатор Python, стандартная библиотека, код
   `monitor` и ресурсы). На другом ПК не нужны Python, pip, PowerShell-скрипты,
   Word и Интернет.
2. **Режимы исполняемого файла** (`monitor\__main__.py`):
   - обычные команды `init`, `admin create/passwd/list/delete`, `once`,
     `run`, `demo`, `--config`, `--help`, `--version` работают как в
     `python -m monitor`; поведение исходников и 286 тестов не изменено;
   - в замороженном режиме (`sys.frozen`) ресурсы берутся из `sys._MEIPASS`
     (`monitor\web\static`, `docs\db_schema.sql`, `demo\target_app.py`,
     `config\config.example.json`); существующие пути
     `storage.schema_path` и `web\server.py:STATIC_DIR` уже указывают внутрь
     `_MEIPASS`, поэтому `storage.py` и `server.py` не менялись;
   - скрытый внутренний режим `Monitor.exe --internal-demo-stand ...`:
     процесс загружает встроенный `demo\target_app.py` из `_MEIPASS` через
     `importlib.util.spec_from_file_location` и вызывает его `main()`;
     `demo`/`quickstart` в frozen запускают дочерний процесс
     `[sys.executable, "--internal-demo-stand", "--config", <абсолютный путь>]`,
     ожидание контрольного порта — до 20 с (в исходниках — 5 с), остановка —
     через `/control/stop`, запасной путь — `terminate`/`taskkill /T /F`;
   - при обычном запуске frozen выполняется `os.chdir(папка_с_exe)`, поэтому
     `config\config.json`, `data\monitor.db`, `data\logs\monitor.log`
     создаются рядом с `Monitor.exe` независимо от текущего каталога; если
     рядом нет `config\config.json` и `config\config.example.json`, встроенный
     пример копируется в `config\config.json`; относительный `--config PATH`
     считается от папки exe; в исходном режиме пути не менялись;
   - в frozen без аргументов (двойной клик) автоматически запускается
     `quickstart`; в исходном Python без аргументов по-прежнему ошибка
     argparse (код 2), как ожидает тест;
   - новая подкоманда `quickstart [--auto-stop-hours H] [--no-browser]`:
     создаёт/сбрасывает `admin` (роль admin) и `viewer` (роль viewer) со
     случайными паролями по 12 символов (`secrets`, алфавит без похожих
     символов, как в `bootstrap_demo.py`), печатает `LOGIN_ADMIN=admin`,
     `PASSWORD_ADMIN=...`, `LOGIN_VIEWER=viewer`, `PASSWORD_VIEWER=...`
     (пароли не пишутся в журнал и БД открытым текстом), поднимает демо-стенд,
     создаёт цель «Демо-стенд» при отсутствии, запускает монитор и веб-сервер,
     печатает `http://127.0.0.1:8080`, после готовности `/login` открывает
     браузер по умолчанию (если не указан `--no-browser`).
3. **Сборка** `scripts\build_exe.py` (стандартная библиотека Python):
   - точка входа `packaging\exe_entry.py` (`from monitor.__main__ import main`);
   - сборка идёт во временной ASCII-папке `%TEMP%\opencode\exe_build\`
     (`src`, `spec`, `pyinstaller_build`, `pyinstaller_dist`), поэтому не зависит
     от кириллицы в пути проекта, не создаёт `build\`/`.spec` в проекте и не
     трогает артефакты Writer;
   - параметры: `--onefile --console --name Monitor --noconfirm --clean`,
     `--add-data` для `monitor\web\static;monitor\web\static`,
     `docs\db_schema.sql;docs`, `demo\target_app.py;demo`,
     `config\config.example.json;config`, `--paths`, hidden-imports
     (`monitor.web.*`, `importlib.util`, `webbrowser`), `--exclude-module tkinter`,
     `--version-file` (FileVersion/ProductVersion `1.0.0.0`, ProductName
     «Мониторинг доступности», FileDescription «Система мониторинга сетевой
     доступности веб-приложения»);
   - результат копируется в `dist\Monitor.exe`; печатаются путь, размер,
     SHA-256; при ошибке — понятное сообщение и код возврата 1.
   - Проверка состава встроенного архива (`archive_viewer -l`): данные
     `config\config.example.json`, `demo\target_app.py`, `docs\db_schema.sql`,
     4 файла `monitor\web\static\*`; тестовых, отчётных и прочих лишних
     файлов нет.
4. **Релизный архив** `scripts\build_release_archive.py`:
   - в корень архива добавлены `Monitor.exe` (из `dist\Monitor.exe`, не весь
     `dist\`) и `run_demo.cmd` (`@echo off`, `chcp 65001 >nul`,
     `"%~dp0Monitor.exe" quickstart %*`, `exit /b %ERRORLEVEL%`);
   - `FORBIDDEN_SUFFIXES` не отбрасывает `.exe`/`.cmd`; добавлены проверки
     наличия обязательных файлов в ZIP и запрета абсолютных путей/`УЧёба` в
     README; `Monitor.exe` и `run_demo.cmd` входят в `RELEASE_MANIFEST.txt` с
     размером и SHA-256;
   - `RELEASE_README` полностью переписан под сценарий с готовым `Monitor.exe`
     (Python для запуска не нужен, SmartScreen, пароли в консоли, браузер,
     отказ/восстановление стенда, Ctrl+C, параметры `quickstart`, данные и
     сброс, порты, тесты 286 при наличии Python, длительное измерение —
     опционально для Python-версии, ограничения);
   - сборка воспроизводима: две последовательные сборки дали одинаковый
     SHA-256 архива.

## Команды сборки

Из корня `project\`:

```powershell
python scripts\build_exe.py
python scripts\build_release_archive.py
```

## Артефакты и контрольные суммы

| Артефакт | Путь | Размер | SHA-256 |
|---|---|---|---|
| Исполняемый файл | `project\dist\Monitor.exe` | 10 965 579 байт (10,46 МБ) | `6f483aff7dcfa41da4336bd3185b6479b8dd5d52131df5fe680258919953786a` |
| Релизный архив | `project\dist\availability-monitor-1.0.0.zip` | 10 987 882 байт (10 730,4 КБ) | `423d9e2aace29792ded5db8a4e63e521126159532c72b9f87d28ab86716d9d9b` |
| Контрольная сумма | `project\dist\availability-monitor-1.0.0.zip.sha256` | 97 байт | строка `<sha256>  availability-monitor-1.0.0.zip` совпадает с архивом |

Сборка `Monitor.exe` заняла ~21 с (включая `--clean`), архив — ~0,5 с.

## Состав архива

| Группа | Файлов | Примечание |
|---|---:|---|
| корень архива | 5 | `Monitor.exe` (10 965 579 байт, SHA-256 `6f483aff…786a`), `run_demo.cmd` (84 байта, SHA-256 `2a6c6cfe…a1f5`), `README.md` (19 118 байт), `VERSION` (`1.0.0`), `RELEASE_MANIFEST.txt` |
| `monitor\` | 27 | 23 файла `*.py` и 4 файла `monitor\web\static\` |
| `demo\` | 1 | `target_app.py` |
| `scripts\` | 3 | `run_demo.ps1`, `bootstrap_demo.py`, `start_measurement.ps1` |
| `config\` | 1 | только `config.example.json` |
| `docs\` | 1 | только `db_schema.sql` |
| `tests\` | 28 | 23 файла `test_*.py`, `fakes.py`, 4 fixtures |
| **Итого** | **66** | 65 файлов + `RELEASE_MANIFEST.txt`; без сжатия 11 935 787 байт; в манифесте 65 файлов, 11 929 031 байт |

Проверено по итоговому ZIP: `testzip()` — ошибок нет; все 66 записей внутри
`availability-monitor-1.0.0/`; запрещённых файлов (`data`, `config/config.json`,
`docs/report_meta.json`, `tools`, `dist`, `build`, `screenshots`, `report_src`,
`test_results`, `figures`, `__pycache__`, `*.pyc`, `*.db`, `*.log`, `*.docx`,
`*.pdf`, `*.png`, `*.svg`) — 0; манифест совпадает с содержимым ZIP по всем
65 файлам; в распакованном архиве изначально нет `data\`,
`config\config.json`, `__pycache__`; SHA-256 sidecar совпадает с архивом.

## Результаты проверок

Все запуски exe выполнялись с ограниченным `PATH`
(`%SystemRoot%\System32;%SystemRoot%`, без Python) в отдельных временных
папках; пароли из вывода в отчёт не переносились.

### 1. CLI и справка (`dist\Monitor.exe` в пустой папке, без Python в PATH)

- `Monitor.exe --version` → `monitor 1.0.0`, код 0.
- `Monitor.exe --help` → код 0, в списке `init`, `admin`, `once`, `run`,
  `demo`, `quickstart`; `prog` отображается как `Monitor.exe`.
- `Monitor.exe quickstart --help` → код 0, параметры `--auto-stop-hours`,
  `--no-browser`.
- После запуска в папке создан `config\config.json` (копия встроенного примера).

### 2. `quickstart` в чистой папке без Python (`--auto-stop-hours 0.003 --no-browser`)

Запуск из другой рабочей папки (проверка `chdir` к exe):

- код возврата 0, общее время 12,57 с (ожидание автоостановки 10,8 с +
  запуск/остановка ~1,8 с);
- `config\config.json`, `data\monitor.db`, `data\logs\monitor.log` созданы
  рядом с exe; в исходном рабочем каталоге `config`/`data` не появились;
- в выводе есть `LOGIN_ADMIN=admin`, `PASSWORD_ADMIN=…`, `LOGIN_VIEWER=viewer`,
  `PASSWORD_VIEWER=…` (длины 12, алфавит без похожих символов), `http://127.0.0.1:8080`,
  «Монитор запущен: http://127.0.0.1:8080»; пароли отсутствуют в
  `data\logs\monitor.log` и в файле БД в открытом виде;
- в БД: пользователей 2 (`admin`/`admin`, `viewer`/`viewer`, хеши 64 символа);
  целей 1 — «Демо-стенд», `http://127.0.0.1:8081/health`, порт 8081,
  проверки `["tcp","http"]`, интервал 10 с, таймаут 5 с, N = 3, M = 2,
  ожидаемая строка `OK`, включена; прогонов 2, оба успешные; инцидентов 0;
- до и после остановки порты 8080, 8081, 8082 на `127.0.0.1` свободны,
  процессов `Monitor.exe` не осталось.

### 3. Полный цикл инцидента на exe (`quickstart --auto-stop-hours 0.02 --no-browser`)

- готовность (`/login` 200, `control/status` `normal`) — 1,25 с;
- `PUT /control/mode {"mode":"error","error_code":503}` → 200, режим `error`;
- инцидент открыт через **30,22 с** после переключения: id 1, target 1,
  `opened_at=2026-12-18T05:31:27Z`, `reason_kind=http`,
  `reason_status=http_error`, `reason_details="HTTP status 503"`;
- `PUT /control/mode {"mode":"normal"}` → 200, режим `normal`;
- инцидент закрыт через **19,88 с** после возврата: `closed_at=2026-12-18T05:31:47Z`;
- итого прогонов 8 (5 успешных, 3 неуспешных), состояние цели `UP`,
  `open_incident_id=null`; общее время 73,69 с (автостоп 72 с), код возврата 0,
  порты 8080–8082 свободны, пароли в журнале отсутствуют.

### 4. Штатная остановка по сигналу (аналог Ctrl+C)

В неинтерактивной консоли проверен путь `SIGBREAK` (тот же обработчик
`_run_until_stop`, что и для `SIGINT`/Ctrl+C): процесс запущен в отдельной
консоли и группе, сигнал `CTRL_BREAK_EVENT` отправлен его группе; дочерний
демо-стенд находится в собственной группе и не получает сигнал напрямую.

- остановка за **1,74 с** после сигнала, код возврата 0;
- в stderr: `Web server stopped`, `stop requested`, `demo stand stopped`;
- порты 8080–8082 свободны, осиротевших процессов нет.

### 5. Запуск без аргументов (двойной клик) и `run_demo.cmd`

- `Monitor.exe` без аргументов в чистой папке сам запустил `quickstart`:
  готовность 2,2 с, напечатаны логины/пароли и URL, остановка по сигналу за
  1,75 с, код 0, порты свободны (для теста открытие браузера отключено
  подменой `BROWSER`, чтобы не открывать реальный браузер).
- `run_demo.cmd` из распакованного архива (копия в отдельной папке, запуск
  из другого рабочего каталога, без Python в PATH) с
  `--auto-stop-hours 0.0007 --no-browser`: код 0, созданы
  `config\config.json`, `data\monitor.db`, `data\logs\monitor.log` рядом с
  exe, в выводе есть логины и `http://127.0.0.1:8080`, порты свободны.

### 6. Замороженный `demo` и `--config`

- `Monitor.exe demo --auto-stop-hours 0.0006` на подготовленной БД (есть
  admin и цель): код 0, в stderr `demo stand control listening on 127.0.0.1:8082`,
  `demo target listening on 127.0.0.1:8081 mode=normal`, `stop requested`,
  `demo stand stopped` — подтверждён запуск стенда через
  `--internal-demo-stand`; порты свободны.
- `Monitor.exe --config config\config.json admin list` из другого рабочего
  каталога без Python в PATH: код 0, выведены `admin` и `viewer`, в рабочем
  каталоге `data` не создана (пути считаются от папки exe).

### 7. Распакованный итоговый архив

Архив распакован в `%TEMP%\opencode\release_check\availability-monitor-1.0.0`:
66 файлов, 11 935 787 байт, `data\`, `config\config.json`, `__pycache__`
отсутствуют, SHA-256 `Monitor.exe` совпадает с `dist\Monitor.exe`.

- `Monitor.exe --version`, `--help`, `quickstart --help` из распакованного
  архива без Python в PATH: коды 0.
- `quickstart --auto-stop-hours 0.003 --no-browser` (копия exe из
  распакованного архива в чистую папку, без Python в PATH): код 0, 12,60 с,
  порты до/после свободны, созданы `config\config.json`, `data\monitor.db`,
  `data\logs\monitor.log`; в БД 2 пользователя (admin/viewer), 1 цель
  «Демо-стенд», 2 успешных прогона, 0 инцидентов; пароли 12 символов, в
  журнале и БД открытым текстом отсутствуют.

### 8. Полный набор тестов исходников

```powershell
python -X utf8 -m unittest discover -s tests
```

Результат: код возврата 0, `Ran 286 tests in 71.077s`, `OK` (общее время
процесса 71,35 с). Тесты запускались после всех правок
`monitor\__main__.py`, `storage.py` и `web\server.py` не менялись.

### 9. Воспроизводимость и проверка ZIP

- Две последовательные сборки архива дали одинаковый SHA-256
  `423d9e2aace29792ded5db8a4e63e521126159532c72b9f87d28ab86716d9d9b`.
- `zipfile.testzip()` → `None`; 66 записей, все с префиксом
  `availability-monitor-1.0.0/` и отсортированы; `Monitor.exe` и
  `run_demo.cmd` в корне; запрещённых файлов 0; манифест и sidecar совпадают.
- README в архиве: 19 118 байт, проверки на упоминание `Monitor.exe`,
  `run_demo.cmd`, «Python не нужен», SmartScreen, `LOGIN_ADMIN=admin`,
  `LOGIN_VIEWER=viewer`, URL, control API, Ctrl+C, параметров `quickstart`,
  `--help`/`--version`, путей данных, «286 тестов, OK», неподписанности и
  Windows-ограничения — все пройдены; абсолютных путей `D:\У...`/`УЧёба` и
  реальных паролей нет.

## Ограничения

- `Monitor.exe` только для Windows 10/11 (64-бит), не подписан: возможны
  предупреждение SmartScreen «Подробнее → Выполнить в любом случае» и проверка
  антивирусом; onefile при старте распаковывается в `%TEMP%\_MEI...` (1–2 с).
- Нужна папка с правами на запись рядом с exe: в `Program Files` и других
  защищённых каталогах `config\config.json`, `data\monitor.db` и журнал не
  создадутся — в README рекомендовано распаковывать на Рабочий стол/в Документы.
- Консольное окно обязательно (в нём печатаются пароли и работает процесс);
  закрытие консоли/Ctrl+C останавливает систему. Демо-пароли видны в консоли —
  режим не предназначен для постоянной эксплуатации.
- Python 3.10+ нужен только для автотестов исходников и опционального
  длительного измерения `scripts\start_measurement.ps1`; для работы
  `Monitor.exe` он не требуется.
- `scripts\build_exe.py` требует установленный PyInstaller для текущего
  интерпретатора; сборка проверена на Python 3.13.15 + PyInstaller 6.22.3.
- Временные каталоги `%TEMP%\opencode\exe_build*`, `release_check*` и тестовые
  данные после проверки удалены; порты 8080–8082 свободны, запущенных
  процессов `Monitor.exe` нет.
