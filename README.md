# Система мониторинга сетевой доступности веб-приложения

Учебный проект по дисциплине «Компьютерные сети и телекоммуникации» (СибГУ им. М.Ф. Решетнева, 2026). Система по расписанию проверяет сетевую доступность веб-приложений (DNS, ICMP, TCP, HTTP(S)), сохраняет результаты в SQLite в режиме WAL, фиксирует инциденты недоступности с порогами N и M, рассчитывает доступность за период, статистику времени ответа и 95-й перцентиль, показывает показатели в локальном веб-интерфейсе, предоставляет REST API, экспорт CSV и уведомления по электронной почте и через webhook. В комплект входит демонстрационный стенд с управляемыми режимами работы.

Программа и тесты используют **только стандартную библиотеку Python** (совместимость с Python 3.10+, проверено на Python 3.13.15): устанавливать пакеты не требуется. Система работает под Windows 10/11 без прав администратора, по умолчанию слушает только `127.0.0.1` и не обращается во внешнюю сеть, кроме заданных целей.

## 1. Возможности

- **Цели мониторинга:** добавление, изменение, удаление, включение и отключение через веб-интерфейс и REST API; имя, адрес, порт, набор проверок, интервал (от 5 с), таймаут (по умолчанию 5 с), пороги N (3) и M (2), ожидаемая и запрещённая подстроки.
- **Четыре вида проверок:** DNS (разрешение имени), ICMP (эхо-запрос; в Windows — `IcmpSendEcho` без прав администратора, запасной разбор `ping.exe`), TCP (установка соединения), HTTP(S) (код 200–399, время ответа, содержимое, проверка сертификата TLS).
- **Расписание:** индивидуальный интервал для каждой цели, параллельные проверки разных целей, запрет наложения прогонов одной цели, `overlaps_total = 0` при нормальной работе.
- **Инциденты:** открытие после N неудачных прогонов подряд, закрытие после M успешных, причина (вид и статус первой неуспешной проверки), история с фильтрами.
- **Хранилище:** SQLite/WAL, один поток-писатель, часовые сводки, очистка сырых данных старше 30 суток, онлайн-резервное копирование.
- **Показатели:** доступность за 24 ч, 7 и 30 суток и произвольный период, минимум, среднее, максимум, p95 (метод ближайшего ранга), интервалы простоя монитора показываются как «нет данных».
- **Веб-интерфейс:** вход, сводка состояний, страница цели с SVG-графиком и историей, форма цели, журнал инцидентов, управление пользователями; русские подписи, местное время, автообновление каждые 5 с.
- **REST API:** 20 методов (чтение, управление целями, история, доступность, график, CSV, инциденты, пользователи, вход/выход), единый формат ошибок, сессии с `HttpOnly`/`SameSite=Strict`, CSRF-защита.
- **Роли:** администратор управляет целями и пользователями; наблюдатель только смотрит данные и экспортирует CSV.
- **Уведомления:** события открытия и закрытия инцидента всегда пишутся в журнал; дополнительно — webhook (POST JSON, до 3 попыток) и SMTP (пароль из переменной окружения).
- **Командная строка:** `init`, `admin`, `once`, `run`, `demo`, автоматическая остановка `--auto-stop-hours`.
- **Демонстрационный стенд:** `127.0.0.1:8081` (`/`, `/health`) и контрольный API `127.0.0.1:8082`, режимы `normal`, `delay`, `error`, `down`, `alternating`.

## 2. Требования к среде

| Компонент | Требование |
|---|---|
| ОС | Windows 10/11 (проверено на Windows 11 Pro); права администратора не нужны |
| Python | 3.10 или новее (проверено на 3.13.15); сторонние пакеты не требуются |
| Сеть | Свободные локальные порты `127.0.0.1:8080` (интерфейс и API), `127.0.0.1:8081` (стенд), `127.0.0.1:8082` (управление стендом); исходящие проверки — только по заданным целям |
| Браузер | Современный браузер с JavaScript и SVG (Edge, Chrome, Firefox) |
| Диск | Каталог проекта и `data/monitor.db` (после длительного измерения — около 5,3 МБ); сырые данные за 30 суток при 50 целях по фактическому измерению требуют около 4,65 ГБ (4,33 ГиБ), с запасом на WAL и свободные страницы — около 4,7–5 ГБ |
| Для сборки курсовой работы (необязательно) | pandoc 3.x, Microsoft Word, пакеты `python-docx`, `matplotlib`, `Pillow`, `pypdf`, `numpy`, `pymupdf` (для проверки PDF) |

Проверьте интерпретатор:

```powershell
python --version
```

Если `python` не найден в `PATH`, укажите интерпретатор переменной окружения `MONITOR_PYTHON` (сценарии используют `D:\Programs\Python\python.exe`, если он существует, иначе `python`):

```powershell
$env:MONITOR_PYTHON = 'C:\Path\To\python.exe'
```

## 3. Быстрый старт и демонстрация

Из корня проекта (`project\`):

```powershell
powershell -File scripts\run_demo.ps1
```

Сценарий:

1. Копирует `config\config.example.json` в `config\config.json`, если файла настроек ещё нет.
2. Запускает `scripts\bootstrap_demo.py --mode demo`: создаёт (или обновляет) учётные записи `admin` (роль `admin`) и `viewer` (роль `viewer`) со **случайными паролями по 12 символов** и печатает в консоль строки:
   - `LOGIN_ADMIN=admin`, `PASSWORD_ADMIN=...`;
   - `LOGIN_VIEWER=viewer`, `PASSWORD_VIEWER=...`.
   Готовых паролей в коде и настройках нет; в журнал пароли не записываются. При повторном запуске пароли заменяются новыми.
3. Запускает `python -m monitor --config config\config.json demo`: поднимает демонстрационный стенд (`127.0.0.1:8081` и `8082`), создаёт цель «Демо-стенд» (`http://127.0.0.1:8081/health`, проверки `tcp` и `http`, интервал 10 с, таймаут 5 с, N = 3, M = 2, ожидаемая подстрока `OK`), ядро и веб-сервер на `http://127.0.0.1:8080`.
4. Открывает браузер со страницей входа `http://127.0.0.1:8080` (отключается ключом `-NoBrowser`).

Войдите с логином `admin` и паролем из строки `PASSWORD_ADMIN`. Остановка — `Ctrl+C`; ядро, веб-сервер и стенд завершаются штатно.

Необязательные параметры сценария: `-NoBrowser` — не открывать браузер; `-AutoStopHours H` — автоматическая остановка через H часов (например, `-AutoStopHours 0.05` для короткой проверки).

### Управление демонстрационным стендом

Стенд отвечает на `http://127.0.0.1:8081` (`/` и `/health`). Режимы переключаются без перезапуска монитора через контрольный API `127.0.0.1:8082`:

```powershell
# нормальный режим (код 200, содержимое OK)
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8082/control/mode -ContentType 'application/json; charset=utf-8' -Body '{"mode":"normal"}'

# ошибка: HTTP 503 (инцидент откроется после N=3 неудачных прогонов подряд)
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8082/control/mode -ContentType 'application/json; charset=utf-8' -Body '{"mode":"error","error_code":503}'

# задержка ответа 2000 мс (при таймауте 5 с будет timeout, если задержка больше таймаута)
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8082/control/mode -ContentType 'application/json; charset=utf-8' -Body '{"mode":"delay","delay_ms":2000}'

# полный отказ: целевой порт 8081 закрыт
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8082/control/mode -ContentType 'application/json; charset=utf-8' -Body '{"mode":"down"}'

# чередование отказа и нормы
Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8082/control/mode -ContentType 'application/json; charset=utf-8' -Body '{"mode":"alternating","alternating_fail_s":2,"alternating_ok_s":3}'

# статус стенда и остановка
Invoke-RestMethod -Uri http://127.0.0.1:8082/control/status
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8082/control/stop
```

При режиме `error` с кодом 503 и интервале 10 с инцидент открывается на третьем неудачном прогоне (примерно через 20–25 с после переключения), цель переходит в состояние «Недоступна». После возврата `normal` инцидент закрывается после M = 2 успешных прогонов (примерно через 10–20 с). Полный контракт стенда — в `docs\contracts\demo_api.md`.

## 4. Командная строка

Все команды выполняются из корня проекта. Глобальная опция `--config PATH` ставится **до** команды и задаёт файл настроек (по умолчанию `config\config.json`, а если его нет — `config\config.example.json`).

```powershell
# инициализация базы (идемпотентно) и создание администратора; пароль вводится дважды без эха
python -m monitor init --admin-username admin

# управление пользователями
python -m monitor admin create --username viewer --role viewer
python -m monitor admin list
python -m monitor admin passwd --username viewer
python -m monitor admin delete --username viewer

# разовая проверка всех включённых целей (или выбранных) и таблица итогов
python -m monitor once
python -m monitor once --target-id 1 2

# запуск монитора и веб-интерфейса (http://127.0.0.1:8080)
python -m monitor run
python -m monitor run --auto-stop-hours 0.5

# демо-режим: стенд, цель «Демо-стенд», монитор и веб-интерфейс
python -m monitor demo
python -m monitor demo --auto-stop-hours 1

# другой файл настроек
python -m monitor --config config\my.json run
```

Пароль при `init` и `admin create/passwd` должен содержать от 8 до 128 символов. Коды возврата: `0` — успех, `1` — ошибка выполнения, `2` — ошибка аргументов или конфигурации. Для остановки `run`/`demo` нажмите `Ctrl+C`; также работает сигнал или таймер `--auto-stop-hours`. Остановка занимает не более 5 секунд; открытые инциденты целей сохраняются.

## 5. Настройка

Файл настроек — JSON в кодировке UTF-8: `config\config.json` (создайте копированием `config\config.example.json`). Неизвестный ключ, неверный тип или значение вне диапазона приводят к `ConfigError` с именем параметра (например, `server.port: значение должно быть в диапазоне 1..65535`); пути к файлам считаются от текущего рабочего каталога (запускайте команды из корня проекта). Каталоги `data` и `data\logs` создаются автоматически.

Основные разделы (полное описание всех параметров — в `docs\config.md`, пример с пояснениями — в приложении Е курсовой работы):

| Раздел | Назначение | Ключевые параметры по умолчанию |
|---|---|---|
| `server` | Веб-сервер и API | `bind_host = 127.0.0.1`, `port = 8080`, `session_ttl_s = 28800`, `login_max_attempts = 5`, `login_window_s = 300.0`, `max_body_bytes = 65536` |
| `database` | База и хранение | `path = data/monitor.db`, `retention_days = 30`, `maintenance_interval_s = 3600.0`, `heartbeat_interval_s = 10.0`, `writer_queue_size = 1000`, `busy_timeout_ms = 5000` |
| `monitoring` | Расписание и пороги | `min_interval_s = 5.0`, `default_interval_s = 30.0`, `default_timeout_s = 5.0`, `default_failure_threshold = 3`, `default_recovery_threshold = 2`, `workers = 10`, `scheduler_tick_s = 0.1` |
| `logging` | Журнал | `level = INFO`, `file = data/logs/monitor.log`, `max_bytes = 1048576`, `backup_count = 5`, `console = true` |
| `notifications.webhook` | Webhook | `enabled = false`, `url = ""`, `timeout_s = 5.0`, `retries = 3`, `backoff_s = 0.5` |
| `notifications.smtp` | Почта | `enabled = false`, `host = ""`, `port = 587`, `security = starttls`, `username = ""`, `from_addr = ""`, `to_addrs = []`, `timeout_s = 10.0` |
| `reporting` | Показатели | `slo_target_pct = 99.0`, `chart_max_points = 240` |
| `security` | Криптография | `pbkdf2_iterations = 200000`, `session_token_bytes = 32` |
| `demo` | Стенд | `bind_host = 127.0.0.1`, `port = 8081`, `control_port = 8082`, `initial_mode = normal`, `delay_ms = 1000`, `error_code = 503`, `content = "OK"` |

### Уведомления

События «инцидент открыт» и «инцидент закрыт» всегда записываются в журнал событий и файловый журнал. Для webhook включите `notifications.webhook.enabled = true` и задайте `url` (POST JSON с описанием события, до `retries` попыток с паузой `backoff_s × 2^(k−1)`). Для SMTP включите `notifications.smtp.enabled = true`, задайте `host`, `port`, `security` (`none`, `starttls`, `ssl`), `username`, `from_addr`, `to_addrs`; пароль SMTP в JSON не хранится:

```powershell
$env:MONITOR_SMTP_PASSWORD = 'пароль-smtp'
python -m monitor run
```

Переменная окружения читается только при включённом SMTP с непустым `username`. Ошибки доставки пишутся в журнал и не прерывают мониторинг.

## 6. Роли пользователей

- **Администратор (`admin`):** просмотр всех страниц и API, создание/изменение/удаление/включение/отключение целей, экспорт CSV, управление пользователями (`/users`), смена паролей.
- **Наблюдатель (`viewer`):** просмотр сводки, страниц целей, графиков, журнала инцидентов, экспорт CSV; кнопки изменения скрыты, изменяющие запросы и страницы администратора возвращают 403.

Сессия хранится в cookie `monitor_session` с флагами `HttpOnly` и `SameSite=Strict`; в базе хранится только SHA-256-хеш токена. Пароли хранятся как PBKDF2-HMAC-SHA256 (соль 16 байт, не менее 200 000 итераций). Выход аннулирует сессию на сервере. После пяти неудачных попыток входа за 300 секунд вход временно блокируется (HTTP 429 с `Retry-After`).

## 7. Длительное измерение

Из корня проекта:

```powershell
powershell -File scripts\start_measurement.ps1
```

Сценарий запрашивает продолжительность 12–24 ч, показывает внешние адреса из `docs\report_meta.json` (поле `measurement_targets`), создаёт или обновляет цели (проверки `dns`, `tcp`, `http`, порт 443, интервал не чаще 30 с, таймаут 5 с, N = 3, M = 2; для демо-стенда — интервал 10 с) и запускает `python -m monitor demo --auto-stop-hours H`. Компьютер во время измерения должен быть включён и не уходить в сон. По завершении (или остановке) результаты остаются в `data\monitor.db`, а сведения о сеансе записываются в `docs\test_results\long_measurement_session.json`. Для короткой технической проверки используйте `-Hours 0.05 -NoConfirm`. Внешние адреса проверяются не чаще одного раза в 30 секунд; никакие другие чужие хосты не опрашиваются.

## 8. Тесты

Из корня проекта:

```powershell
python -m unittest discover -s tests
```

Тесты полностью офлайн (`unittest`, `unittest.mock`, `VirtualClock`, временные БД `tempfile`, локальные заглушки на `127.0.0.1:0`), ожидания не длиннее 0,5 с (кроме документированного S-05 с таймаутом 3 с из-за задержки отказа loopback на проверочной машине). Отдельные уровни:

```powershell
python -m unittest discover -s tests -p "test_core_*.py"
python -m unittest discover -s tests -p "test_web_*.py"
python -m unittest discover -s tests -p "test_demo_*.py"
python -m unittest discover -s tests -p "test_system_*.py" -v
```

Всего 286 тестов: 133 ядра, 84 веб-части, 49 стенда, 20 системных сценариев S-01–S-20 (см. `docs\test_results\test_run_summary.json`). Измерения показателей выполняются скриптами `tools\measure_*.py`; результаты и рисунки — в `docs\test_results\` и `docs\figures\test_*`; описание — в разделе 4 курсовой работы.

## 9. Сборка курсовой работы

Требуются `pandoc` в `PATH`, Microsoft Word (COM) и пакеты `python-docx`, `matplotlib`, `Pillow`, `pypdf`, `pymupdf`. Из корня проекта:

```powershell
python tools\build_report.py
```

Шаги сборки:

1. `python tools\prepare_report.py` — склеивает главы `docs\report_src\` (01–06, без аннотации и списка сокращений), расставляет номера рисунков и таблиц по разделам, подписи, источники и приложения А–Ж, формирует `build\report.md`.
2. `pandoc build\report.md -o build\report_raw.docx --reference-doc docs\report_template.docx --resource-path=.`
3. `python tools\postprocess_docx.py` — добавляет титульный лист из `docs\report_title.docx`, страницу `ЗАДАНИЕ`, страницу `СОДЕРЖАНИЕ` с полем TOC, колонтитулы с номерами страниц начиная с `ВВЕДЕНИЯ`, оформляет заголовки, таблицы 12 pt, рисунки, код и приложения; результат — `docs\Курсовая_работа_Захаров.docx`.
4. `powershell -ExecutionPolicy Bypass -File tools\check_report.ps1` — обновляет поля Word, сохраняет DOCX, экспортирует `docs\Курсовая_работа_Захаров.pdf` и проверяет критерии готовности (`tools\check_report.py`): 48–52 страницы, титул/задание/содержание, нумерацию с 4-й страницы, разделы, таблицы, рисунки, 4.4, приложения А–Ж, 8 граф таблицы 4.1, расшифровки сокращений, источники и матрицу трассируемости. Word запускается только собственный процесс и всегда закрывается; чужие документы Word не затрагиваются.

Отдельные команды:

```powershell
python tools\prepare_report.py
python tools\postprocess_docx.py --input build\report_raw.docx --output docs\Курсовая_работа_Захаров.docx
powershell -ExecutionPolicy Bypass -File tools\check_report.ps1
python tools\make_figures_report.py          # схемы к главе 1 и диаграмма к 4.4
python tools\make_figures_arch.py            # проектные диаграммы (если нужно перегенерировать)
```

Если Word COM недоступен, откройте `docs\Курсовая_работа_Захаров.docx` в Word, нажмите `Ctrl+A`, затем `F9` (обновить поля), сохраните и экспортируйте в PDF (Файл → Экспорт → Создать PDF/XPS).

## 10. Структура проекта

```text
project/
├── README.md                    это руководство
├── monitor/                     пакет мониторинга (стандартная библиотека Python)
│   ├── __main__.py              CLI: init, admin, once, run, demo
│   ├── config.py                загрузка и проверка JSON-конфигурации, журнал
│   ├── models.py                типы данных, исключения, Clock, UTC
│   ├── service.py               фасад MonitorService
│   ├── storage.py               SQLite/WAL, поток-писатель, запросы, обслуживание
│   ├── scheduler.py             расписание и пул рабочих потоков
│   ├── detector.py              автомат состояний и порогов N/M
│   ├── aggregator.py            доступность, статистика, p95, сводки
│   ├── notifier.py              уведомления: журнал, webhook, SMTP
│   ├── probes/                  dns.py, icmp.py, tcp.py, http.py, _common.py
│   └── web/                     server.py, router.py, api.py, auth.py, pages.py,
│                                compat.py, static/{api.js, charts.js, pages.js, style.css}
├── demo/target_app.py           демонстрационный стенд (127.0.0.1:8081, 8082)
├── scripts/
│   ├── run_demo.ps1             быстрый старт демонстрации
│   ├── start_measurement.ps1    длительное измерение
│   └── bootstrap_demo.py        учётные записи и цели для демо/измерения
├── config/
│   ├── config.example.json      пример настроек (значения по умолчанию)
│   └── config.json              рабочая копия (создаётся автоматически)
├── tests/                       test_core_*.py, test_web_*.py, test_demo_*.py,
│                                test_system_*.py, fakes.py, fixtures/
├── tools/                       measure_*.py (измерения), make_figures_*.py (рисунки),
│                                prepare_report.py, build_report.py, postprocess_docx.py,
│                                check_report.ps1, check_report.py
├── docs/
│   ├── requirements.md          реестр требований FR-01–FR-58, NFR-01–NFR-24, DOC-01–DOC-10
│   ├── architecture.md          архитектура и контракты
│   ├── api.md                   REST API и веб-маршруты
│   ├── config.md                описание всех параметров конфигурации
│   ├── db_schema.sql            схема базы данных SQLite
│   ├── contracts/demo_api.md    контракт демонстрационного стенда
│   ├── report_meta.json         титульные данные
│   ├── report_template.docx, report_title.docx  шаблоны сборки курсовой работы
│   ├── report_src/              главы 01–06 в Markdown (введение, разделы, заключение)
│   ├── figures/, screenshots/   рисунки и снимки экрана
│   ├── notes/                   заметки разработчиков и писателя
│   ├── test_results/            JSON измерений, test_run_summary.json, defects.md
│   ├── traceability.md          матрица трассируемости
│   ├── sources.md               проверенные источники
│   ├── защита_вопросы.md        25 вопросов к защите с ответами
│   ├── Курсовая_работа_Захаров.docx / .pdf  итоговая курсовая работа
│   └── ...
├── data/                        рабочие данные: monitor.db, logs/monitor.log (вне Git)
└── build/                       промежуточные файлы сборки курсовой работы
```

Документация проекта: [docs/requirements.md](docs/requirements.md), [docs/architecture.md](docs/architecture.md), [docs/api.md](docs/api.md), [docs/config.md](docs/config.md), [docs/db_schema.sql](docs/db_schema.sql), [docs/contracts/demo_api.md](docs/contracts/demo_api.md), [docs/traceability.md](docs/traceability.md), [docs/защита_вопросы.md](docs/защита_вопросы.md), [docs/Курсовая_работа_Захаров.pdf](docs/Курсовая_работа_Захаров.pdf). Руководство пользователя — приложение В курсовой работы, руководство по установке и администрированию — приложение Г.

## 11. Безопасность и ограничения

- По умолчанию сервер слушает только `127.0.0.1:8080`; изменение `server.bind_host` на не-loopback адрес выводит предупреждение в журнал и открывает интерфейс сети — делайте это осознанно (для доступа из локальной сети также нужно разрешить порт в брандмауэре Windows).
- Пароли хранятся только в виде PBKDF2-HMAC-SHA256 (соль 16 байт, не менее 200 000 итераций); готовых паролей в коде и настройках нет; пароли не пишутся в журнал.
- Сессии: токен не менее 32 случайных байт, cookie `HttpOnly`, `SameSite=Strict`; CSRF-токен обязателен для изменяющих запросов и входа; CSP `default-src 'self'`, вывод данных только текстом, параметризованные SQL-запросы, проверка ролей на сервере, защита статики от обхода пути.
- Локальный HTTP не использует флаг `Secure` cookie; для публикации в интернете система не предназначена — это учебный локальный инструмент.
- Вне объёма: распределённый мониторинг, анализ трафика, SNMP, мониторинг реальных пользователей, сбор журналов, контейнеризация, мобильное приложение, высокая доступность монитора.
- ICMP может блокироваться на стороне цели — тогда проверку `icmp` для неё следует отключить; успешный прогон требует успеха всех включённых проверок.
- Счётчик неудачных попыток входа хранится в памяти процесса (не переживает перезапуск).

## 12. Резервное копирование и восстановление

Онлайн-копия базы (безопасна при работающем сервисе, использует `sqlite3.Connection.backup`):

```powershell
python -c "from pathlib import Path; from monitor.config import load_config; from monitor.service import MonitorService; s = MonitorService(load_config(Path('config/config.json'))); s.backup_database('backup/monitor.db')"
```

Каталог назначения создаётся автоматически; существующий файл перезаписывается. Альтернатива — после штатной остановки скопировать `data\monitor.db` и, если есть, `data\monitor.db-wal`, `data\monitor.db-shm` в архив; журналы `data\logs\monitor.log*` копируются отдельно. Для восстановления остановите сервис, замените файлы базы копией и запустите систему. Проверка целостности:

```powershell
python -c "import sqlite3; print(sqlite3.connect('data/monitor.db').execute('PRAGMA integrity_check').fetchone()[0])"
```

Ожидаемый ответ — `ok`.

## 13. Поиск неисправностей

| Симптом | Причина и решение |
|---|---|
| `python` не найден | Добавьте Python в `PATH` или задайте `MONITOR_PYTHON` (см. раздел 2) |
| Порт 8080/8081/8082 занят (`OSError`, `WinError 10048`, `409 port_in_use`) | Остановите другой экземпляр системы или измените `server.port` / `demo.port` / `demo.control_port` в `config\config.json` |
| `ConfigError: <параметр>: ...` | Исправьте указанный параметр в `config\config.json`; типы и диапазоны описаны в `docs\config.md` |
| Не удаётся войти | Проверьте логин и пароль из вывода `scripts\run_demo.ps1` (при повторном запуске пароли новые); после 5 неудач подождите 300 с; сбросьте пароль: `python -m monitor admin passwd --username admin` |
| В браузере нет данных / баннер «Нет связи с сервером» | Убедитесь, что процесс `python -m monitor run` (или `demo`) запущен и порт 8080 свободен; проверьте `data\logs\monitor.log` |
| Цель «Недоступна» | Откройте страницу цели: причина и детали последней ошибки; проверьте доступность адреса, порт, таймаут, необходимость проверки `icmp`, ожидаемую подстроку и сертификат TLS |
| Инцидент не открывается | Порог N требует N неудачных прогонов подряд; проверьте `failure_threshold` и интервал цели |
| Инцидент не закрывается | Порог M требует M успешных прогонов подряд; проверьте `recovery_threshold` и состояние цели |
| Ошибка TLS в деталях проверки | Проверьте срок действия, цепочку и имя в сертификате; для самоподписанных сертификатов проверка завершится ошибкой |
| База занята / долгая блокировка | Подождите `database.busy_timeout_ms` (по умолчанию 5000 мс) или убедитесь, что не запущено несколько процессов записи; журнал и `PRAGMA integrity_check` помогут диагностировать |
| `scripts\*.ps1` не запускается из-за политики выполнения | Запускайте как `powershell -ExecutionPolicy Bypass -File scripts\run_demo.ps1` |
| Сборка курсовой работы: нет `pandoc` или ошибка Word COM | Установите pandoc/Word; при недоступности Word обновите поля и экспортируйте PDF вручную (раздел 9) |
| После аварийного завершения остался открытый интервал | При следующем запуске `close_dangling_intervals()` закроет его по последнему heartbeat; данные WAL сохраняются |

Журнал системы: `data\logs\monitor.log` (UTF-8, английский язык, уровни DEBUG/INFO/WARNING/ERROR, ротация 1 МБ × 5). События инцидентов и обслуживания также доступны в таблице `events` базы данных.
