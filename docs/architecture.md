# Архитектура системы мониторинга сетевой доступности веб-приложения

Документ — главный контракт между разработчиком ядра (`monitor\` вне `monitor\web\`),
разработчиком веб-части (`monitor\web\`) и тестировщиком (`demo\`, системные тесты).
Он фиксирует состав модулей, потоки данных, модель потоков, точные типы данных,
подписи методов фасада `monitor.service.MonitorService`, исключения, правила
расписания, инцидентов, показателей, хранения, уведомлений, журналирования
и командной строки.

Связанные документы:

| Документ | Содержание |
|---|---|
| `docs/api.md` | REST API, веб-маршруты, cookie, CSRF, коды ошибок |
| `docs/config.md`, `config/config.example.json` | файл настроек, значения по умолчанию, проверка |
| `docs/contracts/demo_api.md` | управление демонстрационным стендом |
| `docs/db_schema.sql` | физическая схема SQLite |
| `docs/requirements.md` | реестр требований FR-01–FR-58, NFR-01–NFR-24, DOC-01–DOC-10 |
| `docs/traceability.md` | матрица трассируемости |

Обозначения: `UTC-строка` — момент времени в UTC в формате
`YYYY-MM-DDTHH:MM:SSZ` (например `2026-12-17T10:15:00Z`), секунды без долей.
Все текстовые файлы — UTF-8. Сообщения журнала (logging) — на английском языке;
тексты интерфейса, API-сообщения об ошибках и вывод командной строки — на русском.

---

## 1. Архитектурный стиль и слои

Выбран **слоистый архитектурный стиль** с фасадом: каждый верхний слой знает только
ближайший нижний, а веб-часть, командная строка и тесты входят в ядро исключительно
через класс `monitor.service.MonitorService`.

| Слой | Модули | Ответственность |
|---|---|---|
| 1. Проверки | `monitor\probes\dns.py`, `icmp.py`, `tcp.py`, `http.py` | Один вид сетевой проверки: измерение, таймаут, классификация результата в единый формат `ProbeResult` (FR-07–FR-13, FR-17) |
| 2. Ядро | `monitor\scheduler.py`, `detector.py`, `aggregator.py`, `notifier.py` | Расписание и пул потоков (FR-15–FR-17, NFR-01–NFR-04), конечный автомат цели и инцидентов (FR-18–FR-21, FR-30), показатели и сводки (FR-23, FR-26–FR-29), уведомления (FR-45–FR-48) |
| 3. Хранилище | `monitor\storage.py` | SQLite/WAL, поток-писатель, чтение отдельными соединениями, очистка и сводки, пользователи и сессии (FR-22–FR-25, FR-43, NFR-12, NFR-14, NFR-24) |
| 4. Фасад и модели | `monitor\service.py`, `monitor\models.py`, `monitor\config.py` | `MonitorService` — единственная точка входа; типы данных, исключения (в `models.py`), настройки, время `Clock` |
| 5. Представление | `monitor\web\*`, `monitor\__main__.py` | HTTP-сервер, REST API, страницы, вход и CSRF (FR-31–FR-44, NFR-13, NFR-15–NFR-18), командная строка (FR-49–FR-55) |
| Внешнее | `demo\target_app.py` | Демонстрационный стенд с управляемым поведением (FR-56–FR-58) |

Обоснование выбора: стек ограничен стандартной библиотекой Python и `http.server`
(NFR-11, NFR-13), объём задач не требует асинхронного фреймворка; слоистая схема
с фасадом позволяет веб-разработчику и тестировщику работать одновременно с ядром,
подменяя `MonitorService` в тестах (NFR-21) и не импортируя внутренние модули ядра
(`monitor\web\` не импортирует модули ядра, кроме `monitor.service` и `monitor.models`).

### 1.1. Состав модулей пакета `monitor\`

| Модуль | Содержимое (контракт) |
|---|---|
| `monitor\__init__.py` | отметка пакета; ничего не импортирует на уровне пакета |
| `monitor\__main__.py` | точка входа CLI: `init`, `admin`, `once`, `run`, `demo`; разбор аргументов, запуск и остановка `MonitorService` и веб-сервера, таймер автоостановки, обработка сигналов; запуск стенда для `demo` |
| `monitor\models.py` | все типы данных раздела 6, исключения раздела 7, протокол `Clock`, `SystemClock`, функции `format_utc()` / `parse_utc()`, датаклассы настроек `AppConfig` и вложенных секций |
| `monitor\config.py` | `load_config(path)`, `default_config()`, `validate_config(raw) -> AppConfig`, `config_to_dict(AppConfig) -> dict`, `configure_logging(config: AppConfig) -> None` (настройка `RotatingFileHandler`, UTF-8, уровни, английские сообщения); чтение JSON, значения по умолчанию, проверка ограничений, `ConfigError` с именем параметра |
| `monitor\storage.py` | класс `Storage`: подключение, инициализация схемы из `docs\db_schema.sql`, поток-писатель с очередью, транзакции записи прогона, запросы чтения, пользователи/сессии, резервное копирование |
| `monitor\probes\__init__.py` | реестр проверок `PROBES = {"dns": ..., "icmp": ..., "tcp": ..., "http": ...}`, функция `run_run(target, clock) -> RunResult` (выполняет проверки по порядку) |
| `monitor\probes\dns.py` | `probe_dns(target: Target, clock: Clock) -> ProbeResult` |
| `monitor\probes\icmp.py` | `probe_icmp(target: Target, clock: Clock) -> ProbeResult`; `parse_ping_output(stdout: str) -> PingParseResult` (для запасного способа и тестов на образцах вывода) |
| `monitor\probes\tcp.py` | `probe_tcp(target: Target, clock: Clock) -> ProbeResult` |
| `monitor\probes\http.py` | `probe_http(target: Target, clock: Clock) -> ProbeResult` |
| `monitor\scheduler.py` | класс `Scheduler`: диспетчер, пул рабочих потоков, счётчик наложений, учёт `in_flight`, остановка; метод `tick()` для тестов на виртуальном времени |
| `monitor\detector.py` | чистый конечный автомат: `apply_run(state: TargetRuntime, run: RunResult, target: Target) -> DetectionResult`; никакого ввода-вывода |
| `monitor\aggregator.py` | чистые функции показателей: `nearest_rank_percentile(values, p)`, `availability(...)`, `response_stats(...)`, `build_hourly_summaries(...)`, `chart_buckets(from, to, max_points)` |
| `monitor\notifier.py` | класс `Notifier`: очередь уведомлений, поток `monitor-notifier`, каналы `JournalChannel`, `WebhookChannel`, `SmtpChannel`, шаблон полезной нагрузки |
| `monitor\service.py` | класс `MonitorService` (раздел 8); хеширование и сверка пароля (PBKDF2-HMAC-SHA256), создание/проверка/удаление сессий |
| `monitor\web\server.py` | класс `WebServer` на `ThreadingHTTPServer`: запуск в отдельном потоке, `port`, остановка; переопределение `server_version` (не раскрывать версию Python) |
| `monitor\web\router.py` | таблица маршрутов «метод + шаблон пути → обработчик», разбор параметров пути и строки запроса |
| `monitor\web\api.py` | обработчики REST API по `docs\api.md` |
| `monitor\web\pages.py` | обработчики HTML-страниц (оболочки с `meta` CSRF, проверка входа и роли, HTML-страницы ошибок 401/403/404) |
| `monitor\web\auth.py` | чтение cookie `monitor_session`/`monitor_csrf`, проверка CSRF (сравнение `hmac.compare_digest`), ограничение попыток входа, установка/сброс cookie, заголовки безопасности |
| `monitor\web\static\` | `style.css`, `api.js` (fetch-обёртка с заголовком `X-CSRF-Token`), `charts.js` (SVG-график), `pages.js` (загрузка данных страниц, обновление, состояния) и другие файлы без внешних адресов |

Запрещено: любые импорты сторонних библиотек в `monitor\`, `demo\`, `tests\`
(NFR-11); импорт `monitor.web` из ядра; импорт внутренних модулей ядра из
`monitor\web\` (кроме `monitor.service` и `monitor.models`).

### 1.2. Компоненты и потоки данных

Потоки данных ({{ref:рис:arch_components|рисунок}} в главе записки):

1. **Диспетчер → рабочий поток → проверки.** Диспетчер раз в `scheduler_tick_s`
   (по умолчанию 0,1 с) определяет цели, у которых наступило `next_due`, и передаёт
   задачу в пул рабочих потоков. Рабочий поток последовательно выполняет проверки
   цели в каноническом порядке `dns → icmp → tcp → http` (только включённые) и
   строит `RunResult`.
2. **Рабочий поток → писатель БД.** `RunResult` и снимок конфигурации цели ставятся
   в очередь писателя; писатель одной транзакцией сохраняет прогон, результаты
   проверок, применяет автомат состояний/инцидентов, обновляет `target_state`,
   пишет `events` для открытия/закрытия инцидента.
3. **Писатель → уведомления.** После фиксации транзакции события инцидентов
   ставятся в очередь `Notifier`; канал журнала пишет строку в файловый журнал,
   при настроенных параметрах — webhook и SMTP.
4. **Веб-часть → фасад → хранилище.** Обработчик запроса вызывает метод
   `MonitorService`; чтение идёт через отдельные read-only соединения SQLite (WAL),
   запись (цели, пользователи, сессии, действия) — через очередь писателя.
5. **Обслуживание.** Диспетчер (или `start`) с периодом
   `database.maintenance_interval_s` запускает `run_maintenance`: построение часовых
   сводок, удаление сырых данных старше срока хранения, очистка истёкших сессий.
6. **Командная строка → фасад и веб-сервер.** `monitor\__main__.py` создаёт
   `AppConfig`, `MonitorService`, вызывает `start()`, создаёт `WebServer`,
   блокируется до сигнала/автоостановки и вызывает `stop()` не дольше 5 с.

Внешние системы: проверяемые цели (DNS-серверы, ICMP-узлы, TCP-порты, HTTP(S)-серверы),
включая демонстрационный стенд на `127.0.0.1:8081`; SMTP-сервер; адрес webhook.
Система не обращается к другим внешним ресурсам (NFR-11).

### 1.3. Модель потоков выполнения

| Поток | Имя | Когда создаётся | Ответственность |
|---|---|---|---|
| Главный | `MainThread` | процесс | CLI: разбор аргументов, запуск сервиса и веб-сервера, ожидание события остановки, автостоп, обработка `KeyboardInterrupt` |
| Диспетчер | `monitor-scheduler` | `MonitorService.start()` | Цикл расписания: расчёт `next_due`, проверка `in_flight`, постановка задач в пул, обновление `heartbeat_at`, запуск обслуживания; пробуждение по `stop_event.wait(timeout)` |
| Пул рабочих | `monitor-worker-N` (`ThreadPoolExecutor`, `max_workers = monitoring.workers`, по умолчанию 10) | `start()` / первый `run_once()` | Выполнение прогона цели (проверки, сбор `RunResult`) и постановка его писателю |
| Писатель БД | `monitor-db-writer` | `start()` / первая запись | Единственный поток, пишущий в SQLite: очередь команд, группировка `commit_run` в транзакции `BEGIN IMMEDIATE … COMMIT` |
| Уведомления | `monitor-notifier` | `start()` (если уведомления включены или всегда) | Последовательная обработка очереди уведомлений; повтор webhook; SMTP; никогда не блокирует писателя дольше `put_nowait` |
| Веб-сервер | `monitor-web` (`serve_forever`) + потоки запросов `ThreadingHTTPServer` | `WebServer.start()` | Приём HTTP-запросов на `127.0.0.1:8080`, вызовы фасада |
| Стенд (только демо) | отдельный процесс `python demo\target_app.py` | CLI `demo` | Демонстрационное приложение (см. `contracts\demo_api.md`) |

Правила:

- Потоки рабочих не пишут в БД напрямую: только через очередь писателя.
- Соединение писателя используется только потоком `monitor-db-writer`; чтение
  выполняется независимыми соединениями (`sqlite3.connect(path, timeout=busy_timeout_s)`,
  `PRAGMA foreign_keys=ON`, `PRAGMA query_only=ON`), которые создаются на запрос
  или хранятся в `threading.local` и закрываются при остановке.
- Общие структуры диспетчера (`in_flight`, `next_due`, счётчик наложений, флаг
  остановки) защищены `threading.Lock`; счётчик наложений читается свойством
  `MonitorService.overlaps_total`.
- `MonitorService.stop(timeout=5.0)` (NFR-07, NFR-24, FR-55): выставляет `stop_event`;
  диспетчер перестаёт планировать новые прогоны; уже запущенные прогоны
  дожидаются не дольше `timeout` (сетевые проверки ограничены таймаутом цели,
  которое при типичных настройках ≤ 5 с); писатель выполняет все уже поставленные
  в очередь команды и закрывает транзакции; открытый `monitor_intervals` закрывается
  (`ended_at`, `stop_reason`); пул и потоки уведомлений останавливаются; метод
  возвращает управление не позднее чем через 5 с при `timeout=5.0`. Если рабочий
  поток не завершился к сроку, его результат не записывается после остановки
  писателя (поток-демон), но подтверждённые ранее данные не теряются и база
  остаётся целой. Повторный `stop()` безопасен (идемпотентен).

### 1.4. Запуск и остановка

- `MonitorService(config)` не открывает базу и не запускает потоки (кроме проверки
  конфигурации). `start()`: создаёт каталоги БД/журнала, инициализирует схему
  (идемпотентно), открывает писатель и потоки уведомлений, при необходимости
  закрывает «повисший» открытый интервал монитора (`ended_at = heartbeat_at`,
  `stop_reason = NULL`), открывает новый `monitor_intervals`, запускает диспетчер.
  Первые прогоны всех включённых целей планируются немедленно (`next_due = now`).
- `stop()` идемпотентен, повторный вызов ничего не делает. После `stop()` сервис
  можно снова запустить (`start()`), состояние целей и счётчики сохраняются в БД.
- Веб-сервер запускается и останавливается отдельно (`WebServer.start()/stop()`)
  и не является частью `MonitorService`; оба используют один `AppConfig`.

---

## 2. Проверки, порядок прогона и правило итога

### 2.1. Единый формат `ProbeResult`

Поля (модуль `monitor.models`):

| Поле | Тип | Описание |
|---|---|---|
| `target_id` | `int` | идентификатор цели |
| `kind` | `ProbeKind` = `Literal["dns","icmp","tcp","http"]` | вид проверки |
| `checked_at` | `str` | UTC-строка момента завершения проверки |
| `status` | `ProbeStatus` = `Literal["success","timeout","refused","dns_error","http_error","content_mismatch","error"]` | результат |
| `response_time_ms` | `float` (≥ 0) | время выполнения проверки в мс по монотонному таймеру (`clock.monotonic()`); при отказе/таймауте — фактически затраченное время |
| `details` | `str` | текстовые детали (для журнала и интерфейса), не пустые при неуспехе |
| `meta` | `dict[str, Any]` | структурированные детали (см. ниже); в БД хранится JSON в `probe_results.meta_json` |

Структурированные поля `meta` по видам проверок (остальные ключи допустимы):

| Вид | Ключи `meta` |
|---|---|
| `dns` | `ip: str | None`, `addresses: list[str]` |
| `icmp` | `sent: int`, `received: int`, `packet_loss_pct: float` |
| `tcp` | `peer: str` (ip:port) |
| `http` | `http_status: int | None`, `url: str`, `content_ok: bool | None`, `tls_error: str | None` |

### 2.2. Алгоритм каждой проверки

- **DNS** (`probe_dns`). Имя берётся из `Target.address` (для URL — `hostname`).
  Если адрес — IP-литерал (`ipaddress.ip_address`), проверка сразу успешна,
  `meta.ip` = этот адрес. Иначе разрешение имени (`socket.getaddrinfo(host, port,
  type=SOCK_STREAM)`) выполняется с ожиданием не дольше `target.timeout_s` (вызов
  в отдельном потоке/будущем с `result(timeout=timeout_s)` или эквивалент); по
  истечении — `dns_error`, `details="DNS resolution timed out"`. Успех — `success`,
  `details` содержит первый IP, `meta.addresses` — все полученные адреса. Ошибка
  разрешения — `dns_error`. (FR-07)
- **ICMP** (`probe_icmp`). Один эхо-запрос за проверку (`sent = 1`), ожидание не
  дольше `target.timeout_s`. На Windows основной способ — `IcmpSendEcho` из
  `iphlpapi.dll` через `ctypes` (без прав администратора, структурированный
  `RoundTripTime`); если библиотека недоступна (не Windows) или вызов завершился
  `OSError` загрузки — запасной способ `ping.exe` (`-n 1 -w <timeout_ms> <host>`),
  разбор вывода через `parse_ping_output(stdout)`: строка ответа содержит `TTL=`
  (без учёта регистра); время — число перед единицей `ms`/`мс` в этой строке;
  вывод декодируется с `errors="replace"` (кодировка консоли/`oem`); код возврата
  не является единственным признаком успеха. Ответ есть — `success`,
  `packet_loss_pct = 0.0`; нет ответа — `timeout`, `packet_loss_pct = 100.0`;
  прочие сбои запуска — `error`. `parse_ping_output` обязан быть отдельной
  функцией и покрываться тестами на сохранённых образцах вывода (английский и
  русский), а `probe_icmp` — тестами с подменой запуска/API. (FR-08)
- **TCP** (`probe_tcp`). Установка соединения с `(host, port)` через `socket`
  с таймаутом `target.timeout_s`; измерение монотонным таймером. `success` (с
  временем установления), `timeout` (`socket.timeout`/`TimeoutError`), `refused`
  (`ConnectionRefusedError`), `dns_error` (`socket.gaierror`), иначе `error`.
  Соединение закрывается сразу после установления. (FR-09)
- **HTTP(S)** (`probe_http`). URL строится из `Target`: если `address` начинается
  с `http://` или `https://`, берётся он (схема, хост, путь, запрос); иначе
  `http://{address}:{port}/`. Если в URL порт не указан явно, подставляется
  `Target.port`. Метод `GET`, заголовок `User-Agent: Monitor/1.0`. Таймаут
  `target.timeout_s` назначается на соединение и на каждое чтение сокета.
  Для HTTPS используется `ssl.create_default_context()` с проверкой сертификата
  и имени хоста (`check_hostname=True`, `verify_mode=CERT_REQUIRED`). Читается
  не более 65536 байт тела. Классификация:
  - `200 ≤ код ≤ 399` и тело прочитано: если заданы `expected_substring` /
    `forbidden_substring`, тело декодируется (charset из `Content-Type`, иначе
    UTF-8, `errors="replace"`) и проверяется наличие ожидаемой и отсутствие
    запрещённой подстроки; несоответствие — `content_mismatch` (`content_ok=false`),
    иначе `success` (`content_ok=true` или `null`, если проверки содержимого нет);
  - `400 ≤ код ≤ 599` — `http_error`; иные коды — `http_error`;
  - `socket.timeout`/`TimeoutError` — `timeout`; `ConnectionRefusedError` — `refused`;
    `socket.gaierror` — `dns_error`; `ssl.SSLCertVerificationError` и прочие
    `ssl.SSLError` — `error`, `details` содержит причину (например, истёкший
    сертификат), `meta.tls_error` — текст ошибки; прочие ошибки — `error`.
  Перенаправления не выполняются. (FR-10, FR-11, FR-12)

Все проверки вызываются только с таймаутом; вызов без таймаута — дефект (FR-17).

### 2.3. Прогон цели (`run_run`)

1. Канонический порядок видов: `dns`, `icmp`, `tcp`, `http`. В прогон входят
   только виды из `Target.checks`, в этом порядке.
2. Проверки выполняются последовательно в одном рабочем потоке. Сокращения
   (short-circuit) нет: выполняются все включённые виды, чтобы результат содержал
   диагностику по каждому уровню.
3. `RunResult.started_at` = `format_utc(clock.now())` в момент начала прогона;
   `duration_ms` = `(clock.monotonic() - t0) * 1000` после последней проверки.
4. `success = True`, только если **все** результаты проверок имеют статус
   `success` (FR-14). `status = "success"` при `success=True`, иначе `"failed"`.
   `failure_kind`/`failure_status` = вид и статус **первой** неуспешной проверки
   в каноническом порядке; при успехе оба `None`.
5. Непредвиденное исключение внутри проверки перехватывается и превращается в
   `ProbeResult(status="error", details="probe crashed: <тип>: <текст>")`; прогон
   всё равно сохраняется.
6. Результат прогона (строка `runs` и строки `probe_results` для всех выполненных
   проверок) сохраняется в БД всегда (FR-14).

### 2.4. Расписание

- Диспетчер хранит для каждой включённой цели `next_due` (в шкале
  `clock.monotonic()`). При старте и при создании/включении цели
  `next_due = clock.monotonic()` (первый прогон сразу). После постановки прогона
  в пул `next_due += target.interval_s`; если новое `next_due` уже в прошлом,
  следующий прогон планируется немедленно после завершения текущего (без
  наложения).
- Пока цель в `in_flight`, новый прогон той же цели не запускается (FR-16).
  Каждая попытка запустить прогон при `in_flight` увеличивает `overlaps_total`
  и пишется в журнал `WARNING`; при нормальной работе (интервал ≥ 5 с, таймаут
  ≤ 5 с) счётчик равен нулю.
- Разные цели проверяются параллельно пулом из `monitoring.workers` потоков
  (по умолчанию 10; при 50 целях с интервалом 30 с одновременно выполняется
  порядка 1–2 прогонов, запас достаточен, NFR-01, NFR-08).
- При изменении цели (интервал, включённость, удаление) сервис вызывает
  `scheduler.refresh_targets()`: удалённые/отключённые цели убираются из
  расписания, новые получают `next_due = now`, у изменённых сохраняется
  ближайшее из старого и `now + новый интервал`.
- Изменение системного времени на расписание не влияет: интервалы считаются по
  монотонному таймеру; для меток в БД используется `clock.now()`.
- Тестовый хук: `Scheduler(config, storage, clock, ...)` имеет публичные методы
  `refresh_targets()`, `tick() -> list[int]` (один шаг расписания: возвращает
  идентификаторы поставленных в пул целей) и `stop(timeout)`. Тесты на
  `VirtualClock` не запускают фоновый поток диспетчера, а вызывают `tick()`
  после перевода часов.

---

## 3. Состояния цели, инциденты и пороги N/M

### 3.1. Состояния и переходы

Состояние цели (`TargetState`): `UNKNOWN` — прогонов ещё не было; `UP` — доступна
(открытого инцидента нет); `DOWN` — открыт инцидент недоступности (FR-30).
`UNKNOWN` существует только до первого завершённого прогона цели.

Счётчики `consecutive_failures` и `consecutive_successes` хранятся в `target_state`.
При каждом прогоне (функция `detector.apply_run`) для цели с порогами `N =
failure_threshold`, `M = recovery_threshold`:

| Текущее состояние | Исход прогона | Условие | Новое состояние | Действие |
|---|---|---|---|---|
| `UNKNOWN` | успех | — | `UP` | счётчики: успехов 1, неудач 0 |
| `UNKNOWN` | неудача | `fail+1 < N` | `UP` | инцидент не открыт; `last_run_success=0` |
| `UNKNOWN` | неудача | `fail+1 >= N` | `DOWN` | открыть инцидент (`opened_at = run.started_at`, причина — `failure_kind`, `failure_status`), событие `incident_opened` |
| `UP` | успех | — | `UP` | `succ+1`, `fail=0` |
| `UP` | неудача | `fail+1 < N` | `UP` | `succ=0` |
| `UP` | неудача | `fail+1 >= N` | `DOWN` | открыть инцидент, событие `incident_opened` |
| `DOWN` | неудача | — | `DOWN` | открытого инцидента не дублировать; `fail+1`, `succ=0` |
| `DOWN` | успех | `succ+1 < M` | `DOWN` | инцидент остаётся открытым |
| `DOWN` | успех | `succ+1 >= M` | `UP` | закрыть инцидент (`closed_at = run.started_at`), `open_incident_id=NULL`, событие `incident_closed` |

Смена исхода сбрасывает противоположный счётчик (FR-20): после успеха
`consecutive_failures = 0`, после неудачи `consecutive_successes = 0`. Серии
короче порогов не открывают и не закрывают инцидент. При открытии инцидента
`opened_at` и причина берутся из N-го неудачного прогона; при закрытии
`closed_at` — из M-го успешного прогона. Причина инцидента: `reason_kind` =
`failure_kind`, `reason_status` = `failure_status`, `reason_details` = `details`
первой неуспешной проверки этого прогона.

Диаграммы: конечный автомат — {{ref:рис:target_states|рисунок}}, блок-схема
алгоритма открытия и закрытия — {{ref:рис:incident_algorithm|рисунок}}.

### 3.2. Остановка при открытом инциденте и повторный запуск

- `stop()` **не закрывает** открытый инцидент и не меняет состояние цели и
  счётчики в `target_state`. В БД остаются `state='DOWN'`, `open_incident_id`,
  `consecutive_successes`, `consecutive_failures`.
- При следующем `start()` состояние и счётчики читаются из БД без изменений;
  открытый инцидент остаётся единственным (частичный уникальный индекс
  `ux_incidents_one_open` не даёт создать второй). Первый успешный прогон после
  запуска увеличивает сохранённый `consecutive_successes`; закрытие происходит
  после накопления M успешных прогонов подряд. Неудачные прогоны продолжают
  серию и не открывают новый инцидент, пока открыт текущий.
- Если процесс был завершён аварийно (интервал монитора остался открытым),
  `start()` закрывает его по `heartbeat_at` с `stop_reason=NULL`; состояние цели
  не меняется (S-08).

---

## 4. Показатели, сводки и хранение

### 4.1. Формулы

- **Доступность** за период `[from, to]` (включительно): `A = S / T × 100 %`, где
  `T` — число выполненных прогонов цели за период, `S` — число успешных
  (`runs.success = 1`). Если `T = 0`, `availability_pct = None` («нет данных»).
  Округление — до 2 знаков (`round(x, 2)`). (FR-26, FR-30)
- **Простой монитора**: интервалы, когда монитор не работал, в `T` не входят.
  Покрытие монитора — объединение `monitor_intervals`; разность `[from, to]` и
  покрытия — список `no_data_intervals` (FR-27). Если `T = 0`, `no_data = true`.
- **Статистика времени ответа**: `nearest_rank_percentile(values, 0.95)`: для
  `n = len(values) > 0` сортируем по возрастанию и берём элемент с индексом
  `ceil(0.95 × n) - 1`; `min`, `avg` (среднее арифметическое), `max`, `p95`.
  Для пустого ряда `count = 0`, остальные поля `None`. (FR-28)
- **Временные ряды для графика**: `chart_buckets(from, to, max_points)` выбирает
  наименьший размер корзины из `{60, 300, 900, 1800, 3600, 7200, 21600, 43200,
  86400, 604800}` секунд, при котором число корзин ≤ `max_points`; если и
  недельная корзина не помещается, размер = `604800 × ceil(range / (604800 ×
  max_points))`. Корзины выровнены по UTC (начало — кратно размеру от эпохи).
  Точка: `bucket_start`, `total_runs`, `failed_runs`, `avg_ms`, `min_ms`,
  `max_ms`, `p95_ms` (статистика по `runs.duration_ms` успешных прогонов; нет
  данных — `None`).

### 4.2. Источник данных для показателей

- Сырые данные (`runs`, `probe_results`) хранятся для моментов
  `started_at >= raw_cutoff_hour`, где `raw_cutoff_hour = floor_hour(now −
  retention_days × 86400)` — начало часа UTC, не позже которого наступает срок
  30 суток. Очистка удаляет прогоны с `started_at < raw_cutoff_hour` (вместе с
  проверками каскадно), поэтому сырые данные хранятся не менее 30 суток (с
  округлением до часа в большую сторону). (FR-25, NFR-05)
- Часовые сводки (`hourly_summaries`) строятся для завершённых часов
  (`bucket_start <= floor_hour(now) − 1 час`) по всем целям (включая
  отключённые) и всем видам: `run` и каждый вид проверки. Поля: `total_count` —
  число прогонов/проверок, `failure_count` — число неуспешных
  (`success = 0` / `status != 'success'`), `rtt_min_ms/avg/max/p95_ms` — по
  успешным элементам (`runs.duration_ms` для `run`, `probe_results.response_time_ms`
  для видов проверок). Часы без данных строк не дают. Отсутствующие сводки
  строятся; последний завершённый час пересчитывается (upsert).
- Запрос показателей за `[from, to]`: для часов с `bucket_start <
  raw_cutoff_hour` использует сводки, для остального — сырые данные (граница
  проходит по началу часа, двойного счёта нет). Для сводной части `avg`
  взвешивается по числу успешных элементов, `min`/`max` — минимум/максимум,
  `p95` — максимум часовых p95 (консервативная оценка; для периодов внутри
  30 суток p95 точный по сырым данным). Для графика: корзина, пересекающая
  границу, объединяет сводную и сырую части по тем же правилам.
- `get_availability(..., kind=None)`: доступность всегда по прогонам; блок
  `response_time` и `by_kind[kind]` — по проверкам указанного вида. Если `kind`
  не задан, используется `http`, если он включён у цели, иначе первый вид в
  каноническом порядке `dns, icmp, tcp, http` из `Target.checks`; для
  `by_kind['run']` — статистика по длительности успешных прогонов.
- Сравнение с целевым уровнем: `slo_target_pct` из `reporting.slo_target_pct`
  (по умолчанию 99,0); `meets_slo = availability_pct is not None and
  availability_pct >= slo_target_pct`.

---

## 5. Уведомления и журналирование

### 5.1. События инцидентов

В той же транзакции, что открывает/закрывает инцидент, писатель добавляет ровно
одну строку в `events`: `event_type = 'incident_opened'` или
`'incident_closed'`, `created_at` = UTC-строка момента фиксации, `target_id`,
`incident_id`, `message` (например `Incident opened for target "Demo"`),
`details_json` с объектом инцидента и целью. Повторная запись того же события
невозможна: открытие защищено частичным уникальным индексом, закрытие — условием
`closed_at IS NULL`. (FR-45)

### 5.2. Каналы доставки

После `COMMIT` писатель кладёт в очередь `Notifier` задание `notify(event)`
(неблокирующе; при переполнении очереди — `WARNING` в журнал, расписание не
страдает). Поток `monitor-notifier` обрабатывает задания последовательно:

1. **Журнал (всегда).** Запись в файловый журнал: для `incident_opened` — уровень
   `WARNING`, для `incident_closed` — `INFO`; текст на английском, без секретов.
2. **Webhook** (если `notifications.webhook.enabled = true`): `POST` на
   `notifications.webhook.url` с `Content-Type: application/json; charset=utf-8`,
   таймаут `timeout_s` (по умолчанию 5 с). Тело:
   ```json
   {"event": "incident_opened",
    "timestamp": "2026-12-17T10:15:00Z",
    "target": {"id": 1, "name": "Demo", "address": "http://127.0.0.1:8081/health", "port": 8081},
    "incident": {"id": 4, "opened_at": "2026-12-17T10:15:00Z", "closed_at": null,
                 "reason_kind": "http", "reason_status": "http_error",
                 "reason_details": "...", "duration_s": null}}
   ```
   Успех — любой код 2xx. Всего попыток `retries` (по умолчанию 3, первая
   попытка + 2 повтора), пауза перед повтором номер `k` (k = 1, 2, …) —
   `backoff_s × 2^(k−1)` (по умолчанию 0,5 с и 1,0 с). (FR-47)
3. **SMTP** (если `notifications.smtp.enabled = true`): письмо через `smtplib`,
   тема `[Monitor] Incident opened: <имя цели>` или `[Monitor] Incident closed:
   <имя цели>`, текст на английском с теми же полями, что в webhook; адресаты —
   `to_addrs`, отправитель — `from_addr`; защита канала — `security` =
   `none | starttls | ssl`; вход — если задан `username`, пароль берётся из
   переменной окружения `MONITOR_SMTP_PASSWORD` и никогда не пишется в журнал,
   конфигурацию и исключения; таймаут `timeout_s`. (FR-46)

Любая ошибка отправки (исключение, не-2xx, отказ SMTP) ловится в канале,
пишется в журнал `ERROR` с указанием канала, события и причины (без паролей и
заголовков авторизации) и не прерывает работу остальных каналов, расписания,
проверок и веба. (FR-48) `stop()` дожидается опустошения очереди в пределах
оставшегося времени `timeout`; неотправленные задания теряются с записью
`WARNING`.

### 5.3. Журналирование

- `logging` с обработчиком `RotatingFileHandler` (настраивается
  `monitor.config.configure_logging`): путь `logging.file`
  (по умолчанию `data/logs/monitor.log`, каталог создаётся), кодировка UTF-8,
  `maxBytes = logging.max_bytes` (1 048 576), `backupCount = logging.backup_count`
  (5), уровни `DEBUG`, `INFO`, `WARNING`, `ERROR`; уровень — `logging.level`.
  (FR-49, FR-50, NFR-20)
- Формат строки: `%(asctime)s %(levelname)s %(name)s %(message)s`, время в UTC
  (`converter = time.gmtime`). Сообщения на английском. (FR-50)
- Никогда не логируются: пароли (в том числе из тела запроса), токены сессий,
  CSRF-токены, `password_hash`, содержимое cookie, пароль SMTP. Для аудита в
  журнал пишутся только имена пользователей, идентификаторы целей, события
  входа (успех/отказ, без пароля) и действия. (NFR-15, NFR-18, NFR-23)
- Пользовательские строки (имя цели, адрес, текст ошибки) в журнал пишутся как
  есть, но без секретов; управляющие символы переводятся в пробелы.

---

## 6. Типы данных (`monitor.models`)

Все датаклассы — `@dataclass(frozen=True)` там, где указано «неизменяемый».
Значения по умолчанию для `TargetInput` соответствуют `config.example.json`.
Время в типах — строки UTC `YYYY-MM-DDTHH:MM:SSZ`.

### 6.1. Псевдонимы

```python
ProbeKind = Literal["dns", "icmp", "tcp", "http"]
ProbeStatus = Literal["success", "timeout", "refused", "dns_error",
                      "http_error", "content_mismatch", "error"]
TargetState = Literal["UNKNOWN", "UP", "DOWN"]
UserRole = Literal["admin", "viewer"]
IncidentStatus = Literal["open", "closed", "all"]
StopReason = Literal["normal", "signal", "auto_stop", "error"]
```

### 6.2. Время (`Clock`)

```python
class Clock(Protocol):
    def now(self) -> datetime: ...       # aware, tzinfo == timezone.utc
    def monotonic(self) -> float: ...    # секунды, невозрастающие значения недопустимы

class SystemClock:
    def now(self) -> datetime: ...       # datetime.now(timezone.utc)
    def monotonic(self) -> float: ...    # time.monotonic()
```

`format_utc(dt: datetime) -> str` переводит в UTC и форматирует
`%Y-%m-%dT%H:%M:%SZ` (секунды, без долей). `parse_utc(text: str) -> datetime`
строго принимает `YYYY-MM-DDTHH:MM:SSZ` и возвращает aware UTC; иначе —
`ValidationError(field, ...)`. Виртуальное время: тесты передают
`MonitorService(config, clock=VirtualClock())` и/или `Scheduler(..., clock=...)`;
`VirtualClock` реализует `now()`, `monotonic()` и `advance(seconds)`, не
использует реальное ожидание. Все метки времени, интервалы, сроки сессий,
N/M-логика и показатели используют переданный `clock`, а не `time`/`datetime`
напрямую (кроме `SystemClock`, который и есть адаптер системных часов).

### 6.3. Цель

```python
@dataclass(frozen=True)
class TargetInput:
    name: str
    address: str
    port: int = 80
    checks: tuple[ProbeKind, ...] = ("http",)
    interval_s: float = 30.0
    timeout_s: float = 5.0
    failure_threshold: int = 3          # N
    recovery_threshold: int = 2         # M
    expected_substring: str | None = None
    forbidden_substring: str | None = None
    enabled: bool = True

@dataclass(frozen=True)
class Target:
    id: int
    name: str
    address: str
    port: int
    checks: tuple[ProbeKind, ...]
    interval_s: float
    timeout_s: float
    failure_threshold: int
    recovery_threshold: int
    expected_substring: str | None
    forbidden_substring: str | None
    enabled: bool
    created_at: str
    updated_at: str
```

Значения по умолчанию `TargetInput` совпадают со значениями `monitoring.default_*`
и `port`/`checks` из `docs/config.md` и `docs/api.md`; при создании цели через API
или форму отсутствующие в запросе поля заполняются значениями
`config.monitoring.default_*` (по умолчанию 30 с, 5 с, N = 3, M = 2), `port = 80`,
`checks = ["http"]`, `enabled = true`.

Валидация (выполняет `MonitorService`, при нарушении — `ValidationError` с
`field`, равным имени поля из таблицы; FR-04):

| Поле | Правило |
|---|---|
| `name` | строка, после `strip()` длина 1–100, без управляющих символов (`ord < 32`) |
| `address` | строка 1–255 после `strip()`; если содержит `://`: схема только `http` или `https`, есть непустой `hostname`, нет логина/пароля (`username`/`password` пусты), без пробелов и управляющих символов; если URL содержит явный порт, он должен совпадать с `port`; иначе `address` — корректный IPv4, IPv6 или доменное имя (метки 1–63 символа `[A-Za-z0-9-]`, не начинаются и не заканчиваются на `-`, общая длина ≤ 253) |
| `port` | целое (не `bool`) 1–65535 |
| `checks` | непустая последовательность уникальных значений из `ProbeKind`; хранится и возвращается в каноническом порядке `dns, icmp, tcp, http` |
| `interval_s` | число ≥ `monitoring.min_interval_s` (по умолчанию 5.0; тесты могут понизить параметр конфигурации) и ≤ 86400 |
| `timeout_s` | число > 0 и ≤ 300 |
| `failure_threshold`, `recovery_threshold` | целое (не `bool`) 1–100 |
| `expected_substring`, `forbidden_substring` | `None` или непустая строка длиной 1–256 |
| `enabled` | `bool` |

Имя цели не обязано быть уникальным. Поля `id`, `created_at`, `updated_at`
назначает хранилище: `created_at = updated_at = now_utc`, при изменении
`updated_at = now_utc`.

### 6.4. Проверка и прогон

```python
@dataclass(frozen=True)
class ProbeResult:
    target_id: int
    kind: ProbeKind
    checked_at: str
    status: ProbeStatus
    response_time_ms: float
    details: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

@dataclass(frozen=True)
class RunResult:
    run_id: int                 # 0 до сохранения; после сохранения — id строки runs
    target_id: int
    started_at: str
    duration_ms: float
    success: bool
    results: tuple[ProbeResult, ...]
    failure_kind: ProbeKind | None
    failure_status: ProbeStatus | None
    incident_event: str | None = None   # "opened" | "closed" | None — что произошло при сохранении
```

### 6.5. Текущее состояние цели

```python
@dataclass(frozen=True)
class FailureInfo:
    kind: ProbeKind
    status: ProbeStatus

@dataclass(frozen=True)
class TargetStatus:
    target: Target
    state: TargetState
    open_incident_id: int | None
    last_run_at: str | None
    last_run_success: bool | None
    last_response_ms: float | None      # duration_ms последнего прогона
    last_failure: FailureInfo | None
    consecutive_successes: int
    consecutive_failures: int
    updated_at: str
```

`UNKNOWN` возвращается до первого прогона: `last_run_at = None`,
`last_response_ms = None`, `last_run_success = None`, `last_failure = None`.

### 6.6. Инцидент

```python
@dataclass(frozen=True)
class Incident:
    id: int
    target_id: int
    target_name: str
    opened_at: str
    closed_at: str | None
    is_open: bool
    duration_s: float | None        # closed: (closed_at - opened_at); open: None
    reason_kind: ProbeKind
    reason_status: ProbeStatus
    reason_details: str

@dataclass(frozen=True)
class IncidentPage:
    items: tuple[Incident, ...]
    total: int
    limit: int
    offset: int
```

### 6.7. История, доступность, график

```python
@dataclass(frozen=True)
class RunPage:
    items: tuple[RunResult, ...]
    total: int
    limit: int
    offset: int

@dataclass(frozen=True)
class TimeInterval:
    from_utc: str
    to_utc: str

@dataclass(frozen=True)
class ResponseTimeStats:
    count: int                      # число успешных измерений
    min_ms: float | None
    avg_ms: float | None
    max_ms: float | None
    p95_ms: float | None

@dataclass(frozen=True)
class AvailabilityReport:
    target_id: int
    from_utc: str
    to_utc: str
    total_runs: int                 # T
    successful_runs: int            # S
    failed_runs: int
    availability_pct: float | None  # None при T == 0
    no_data: bool                   # T == 0
    no_data_intervals: tuple[TimeInterval, ...]
    response_time: ResponseTimeStats
    by_kind: dict[str, ResponseTimeStats]   # ключи: run, dns, icmp, tcp, http
    kind_used: str                  # вид, по которому построен response_time
    slo_target_pct: float
    meets_slo: bool | None

@dataclass(frozen=True)
class ChartPoint:
    bucket_start: str
    total_runs: int
    failed_runs: int
    avg_ms: float | None
    min_ms: float | None
    max_ms: float | None
    p95_ms: float | None

@dataclass(frozen=True)
class ChartSeries:
    target_id: int
    from_utc: str
    to_utc: str
    bucket_s: int
    points: tuple[ChartPoint, ...]
```

### 6.8. Пользователь и сессия

```python
@dataclass(frozen=True)
class User:
    id: int
    username: str
    role: UserRole
    created_at: str

@dataclass(frozen=True)
class Session:
    token: str              # сырой токен (только в ответе login/get_session; в БД — SHA-256)
    user: User
    csrf_token: str         # 32 случайных байта в hex (64 hex-символа)
    created_at: str
    expires_at: str
    last_seen_at: str
```

### 6.9. Настройки

`AppConfig` и вложенные датаклассы (`ServerConfig`, `DatabaseConfig`,
`MonitoringConfig`, `LoggingConfig`, `NotificationsConfig`, `WebhookConfig`,
`SmtpConfig`, `ReportingConfig`, `SecurityConfig`, `DemoConfig`) определены
в `monitor.models`; поля, типы, значения по умолчанию и ограничения — в
`docs/config.md`. Загрузчик `monitor.config.load_config(path)` возвращает
`AppConfig`.

---

## 7. Исключения (`monitor.models`)

| Класс | Поля | Когда возникает | Смысл / код API |
|---|---|---|---|
| `MonitorError(Exception)` | `message: str` | базовый | — |
| `ConfigError(MonitorError)` | `parameter: str` | ошибка чтения/проверки файла настроек | имя параметра в сообщении; запуск невозможен |
| `ValidationError(MonitorError)` | `field: str | None`, `message: str` | неверные входные данные (поля цели, логин/пароль при создании, диапазон дат, лимиты, неверный формат UTC) | HTTP 400, `code="validation_error"` |
| `NotFoundError(MonitorError)` | `resource: str`, `id: Any` | нет цели, инцидента, пользователя, сессии-объекта | HTTP 404, `code="not_found"` |
| `AuthenticationError(MonitorError)` | — | неверный логин или пароль | HTTP 401, `code="invalid_credentials"`; сообщение всегда одинаковое: «Неверный логин или пароль» |
| `ConflictError(MonitorError)` | `reason: str` | конфликт: имя пользователя занято (без учёта регистра), попытка удалить последнего администратора | HTTP 409, `code="conflict"` |

Наследование: все перечисленные классы наследуют `MonitorError`. Внутренние
ошибки БД/сети не оборачиваются в эти исключения (кроме перечисленных случаев)
и в веб-части дают HTTP 500 с общим сообщением и записью в журнал.

---

## 8. Фасад `monitor.service.MonitorService`

Методы — единственный публичный интерфейс ядра. Подписи ниже обязательны
дословно (разработчик веба пишет по ним подменный сервис в `tests\fakes.py`,
разработчик ядра — реализацию).

```python
class MonitorService:
    def __init__(self, config: AppConfig, clock: Clock | None = None) -> None
    @property
    def config(self) -> AppConfig
    @property
    def running(self) -> bool
    @property
    def overlaps_total(self) -> int

    # жизненный цикл
    def start(self) -> None
    def stop(self, timeout: float = 5.0, *, reason: StopReason = "normal") -> None
    def run_once(self, target_ids: Sequence[int] | None = None) -> list[RunResult]
    def run_maintenance(self) -> None
    def backup_database(self, destination_path: str) -> None

    # цели
    def list_targets(self, include_disabled: bool = True) -> list[Target]
    def get_target(self, target_id: int) -> Target
    def create_target(self, data: TargetInput) -> Target
    def update_target(self, target_id: int, data: TargetInput) -> Target
    def set_target_enabled(self, target_id: int, enabled: bool) -> Target
    def delete_target(self, target_id: int) -> None

    # состояние
    def get_status(self, target_id: int) -> TargetStatus
    def list_statuses(self, include_disabled: bool = True) -> list[TargetStatus]

    # история и показатели
    def get_history(self, target_id: int, from_utc: str, to_utc: str, *,
                    limit: int = 100, offset: int = 0) -> RunPage
    def export_history_csv(self, target_id: int, from_utc: str, to_utc: str) -> str
    def get_availability(self, target_id: int, from_utc: str, to_utc: str, *,
                         kind: ProbeKind | None = None) -> AvailabilityReport
    def get_chart(self, target_id: int, from_utc: str, to_utc: str, *,
                  max_points: int | None = None) -> ChartSeries
    def list_incidents(self, *, target_id: int | None = None,
                       status: IncidentStatus = "all",
                       from_utc: str | None = None, to_utc: str | None = None,
                       limit: int = 100, offset: int = 0) -> IncidentPage

    # пользователи и сессии
    def create_user(self, username: str, password: str, role: UserRole = "viewer") -> User
    def list_users(self) -> list[User]
    def delete_user(self, user_id: int) -> None
    def change_password(self, user_id: int, new_password: str) -> None
    def authenticate(self, username: str, password: str) -> User
    def login(self, username: str, password: str, *, ttl_s: int | None = None) -> Session
    def get_session(self, token: str) -> Session | None
    def logout(self, token: str) -> bool
    def cleanup_expired_sessions(self) -> int
```

### 8.1. Семантика методов

**Жизненный цикл.**

- `start()` — идемпотентен: повторный вызов при `running=True` ничего не делает.
  Инициализирует БД, запускает писатель, уведомления, диспетчер; открывает
  интервал монитора; планирует первые прогоны; запускает первое обслуживание в
  фоне (не блокируя возврат). Возвращает управление не дольше 5 с (NFR-07).
  При ошибке конфигурации/БД — `ConfigError`/исключение ОС.
- `stop(timeout=5.0, reason="normal")` — идемпотентен. `reason` сохраняется в
  `monitor_intervals.stop_reason`. Возвращает управление не позднее чем через
  `timeout` + 0,5 с; гарантирует отсутствие потери подтверждённых данных
  (NFR-24). После остановки `running == False`; повторный `start()` допустим.
- `run_once(target_ids=None)` — синхронная разовая проверка. Если
  `target_ids is None`: все включённые цели; иначе — цели с указанными
  идентификаторами (включая отключённые; неизвестный id — `NotFoundError`).
  Прогоны выполняются параллельно (пул), результат каждого сохраняется через
  писатель с тем же автоматом состояний/инцидентов, событиями и уведомлениями.
  Возвращает список `RunResult` в порядке возрастания `target_id` (с
  заполненным `run_id` и `incident_event`). Если сервис не запущен, на время
  вызова поднимаются временные писатель/уведомления и открывается-закрывается
  интервал монитора (`reason="normal"`). Если сервис запущен, работающие потоки
  используются без остановки диспетчера.
- `run_maintenance()` — выполняет один цикл обслуживания синхронно: строит
  недостающие часовые сводки (раздел 4.2), удаляет сырые прогоны старше
  `raw_cutoff_hour` (пакетами по 5000 строк в транзакции, каскадом с
  `probe_results`), удаляет истёкшие сессии, при удалении > 0 строк пишет событие
  `maintenance_cleanup`, пишет `INFO` в журнал. Возвращает управление после
  фиксации транзакций.
- `backup_database(destination_path)` — резервная копия через API
  `sqlite3.Connection.backup` из отдельного read-соединения; создаёт каталог
  назначения, перезаписывает существующий файл; безопасна при работающем
  сервисе (WAL).

**Цели.**

- `list_targets(include_disabled=True)` — цели по возрастанию `id`; при
  `include_disabled=False` — только включённые.
- `get_target(target_id)` — `Target` или `NotFoundError("target", id)`.
- `create_target(data: TargetInput)` — валидирует (раздел 6.3), вставляет цель
  и строку `target_state` (`UNKNOWN`, счётчики 0) одной транзакцией, пишет
  событие `target_created`, при `enabled=True` и запущенном диспетчере ставит
  цель в расписание (первый прогон сразу). Возвращает `Target` с `id`.
  При ошибке валидации — `ValidationError` (до записи).
- `update_target(target_id, data: TargetInput)` — полная замена полей
  (семантика `PUT`); несуществующая цель — `NotFoundError`; валидация — как при
  создании; `created_at` сохраняется, `updated_at` обновляется; состояние и
  история сохраняются; событие `target_updated`; расписание обновляется.
- `set_target_enabled(target_id, enabled)` — меняет только `enabled`;
  несуществующая — `NotFoundError`; при отключении цель остаётся в БД, её
  проверки по расписанию прекращаются, состояние/история сохраняются; при
  включении прогоны возобновляются (первый — сразу), событие
  `target_enabled`/`target_disabled`. Возвращает обновлённый `Target`.
- `delete_target(target_id)` — удаляет цель; каскадно (`ON DELETE CASCADE`)
  удаляются её `target_state`, `runs`, `probe_results`, `hourly_summaries`,
  `incidents`; у `events` ссылки обнуляются (`ON DELETE SET NULL`); событие
  `target_deleted` пишется после удаления с `target_id = NULL` и именем цели в
  сообщении; цель убирается из расписания. Несуществующая — `NotFoundError`.
  (FR-06)

**Состояние.**

- `get_status(target_id)` — `TargetStatus`; неизвестная цель — `NotFoundError`.
- `list_statuses(include_disabled=True)` — по возрастанию `id`; включает
  отключённые с их сохранённым состоянием.

**История и показатели.**

- `get_history(target_id, from_utc, to_utc, *, limit=100, offset=0)` — прогоны
  цели с `from_utc <= started_at <= to_utc`, сортировка по `started_at ASC,
  id ASC`; каждый `RunResult` содержит все свои `ProbeResult` (в каноническом
  порядке видов). Проверки аргументов: корректные UTC-строки, `from_utc <=
  to_utc`, `1 <= limit <= 1000` (иначе `ValidationError` с полем `limit`/
  `offset`/`from`/`to`); неизвестная цель — `NotFoundError`. `RunPage.total` —
  общее число прогонов в интервале без учёта `limit/offset`.
- `export_history_csv(target_id, from_utc, to_utc)` — CSV-текст UTF-8, одна
  строка на прогон, сортировка `started_at ASC, id ASC`, разделитель `,`,
  перевод строки `\n`, минимальное заключение в кавычки по правилам `csv`
  (`QUOTE_MINIMAL`, поля с запятой/кавычкой/переводом строки заключаются в
  кавычки, кавычки удваиваются). Заголовок строго:
  `run_id,target_id,started_at,duration_ms,success,failure_kind,failure_status,dns_status,icmp_status,tcp_status,http_status`.
  `success` — `1`/`0`; `failure_kind`/`failure_status` — пусто при успехе;
  `*_status` — статус соответствующей проверки прогона или пусто, если она не
  выполнялась. Числа — с точкой; `duration_ms` — с точностью не более 3 знаков.
  Неизвестная цель — `NotFoundError`; неверные даты — `ValidationError`.
- `get_availability(target_id, from_utc, to_utc, *, kind=None)` — см. раздел 4.
  Неверные даты/`kind` — `ValidationError`; цель — `NotFoundError`.
- `get_chart(target_id, from_utc, to_utc, *, max_points=None)` — временной ряд
  по `runs.duration_ms`; `max_points` по умолчанию `reporting.chart_max_points`
  (240), допустимо 10–2000, иначе `ValidationError(field="max_points")`.
- `list_incidents(*, target_id=None, status="all", from_utc=None, to_utc=None,
  limit=100, offset=0)` — инциденты, пересекающие период: `opened_at <= to_utc`
  и (`closed_at IS NULL` или `closed_at >= from_utc`); `target_id` — фильтр по
  цели (несуществующий id даёт пустой список, не ошибку); `status="open"` —
  только `closed_at IS NULL`, `"closed"` — только закрытые, `"all"` — все.
  Сортировка `opened_at DESC, id DESC`. `limit` 1–1000, `offset >= 0`.
  Неверные значения — `ValidationError`; `total` — число по фильтру без
  пагинации. `duration_s` у закрытых = `(closed_at − opened_at)` в секундах
  (целое или с долями, округление не требуется; метки имеют точность 1 с).

**Пользователи и сессии.**

- `create_user(username, password, role="viewer")` — проверка: `username` 3–32
  символа `[A-Za-z0-9_.-]`, `role` ∈ {`admin`, `viewer`}, `password` строка
  длиной 8–128 символов; иначе `ValidationError` (`field` = имя поля).
  Дубликат имени без учёта регистра — `ConflictError`. Пароль хранится как
  PBKDF2-HMAC-SHA256: соль 16 случайных байт (`secrets.token_bytes(16)`),
  итераций `security.pbkdf2_iterations` (по умолчанию 200 000, минимум
  200 000), `dklen=32`; в БД — hex соли и hex свёртки. Пароль в открытом виде
  нигде не хранится и не логируется. Событие `user_created`.
- `list_users()` — все пользователи по возрастанию `id`, без хешей и солей.
- `delete_user(user_id)` — неизвестный — `NotFoundError`; попытка удалить
  последнего администратора (если он единственный `admin`) — `ConflictError`;
  сессии пользователя удаляются каскадно; событие `user_deleted`.
- `change_password(user_id, new_password)` — проверка пароля (8–128),
  неизвестный — `NotFoundError`; новая соль и свёртка; все сессии пользователя
  удаляются; событие `user_password_changed`.
- `authenticate(username, password)` — при неверном имени или пароле —
  `AuthenticationError` с одинаковым сообщением; при успехе — `User`. Для
  неизвестного имени выполняется фиктивная сверка PBKDF2 (выравнивание
  времени). Пароль не логируется.
- `login(username, password, *, ttl_s=None)` — вызывает `authenticate`, создаёт
  сессию: токен `secrets.token_urlsafe(security.session_token_bytes)` (не менее
  32 случайных байт), в БД хранится только `sha256(token).hexdigest()`;
  `csrf_token = secrets.token_hex(32)`; `created_at = last_seen_at = now`,
  `expires_at = now + (ttl_s или server.session_ttl_s)`. Возвращает `Session` с
  сырым `token`. Неверные учётные данные — `AuthenticationError`. `ttl_s` —
  целое > 0 и ≤ 2 592 000, иначе `ValidationError(field="ttl_s")`.
- `get_session(token)` — если токена нет, он пуст/неверного формата, сессия
  истекла (`expires_at <= clock.now()`) или пользователь удалён — `None`
  (истёкшая сессия удаляется). Иначе обновляет `last_seen_at = now` (не чаще
  одного раза в 60 с для снижения записи) и возвращает `Session`.
- `logout(token)` — удаляет сессию по хешу токена; `True`, если сессия
  существовала, иначе `False`. После выхода токен недействителен на сервере
  (FR-41).
- `cleanup_expired_sessions()` — удаляет сессии с `expires_at <= now`,
  возвращает число удалённых; вызывается также в `run_maintenance()`.

---

## 9. Хранилище: запись, чтение, сводки, резервное копирование

- Схема — файл `docs\db_schema.sql`; `Storage.init_schema()` выполняет его
  идемпотентно (все объекты `IF NOT EXISTS`), затем проверяет `PRAGMA
  journal_mode` = `wal`. Повторный запуск не теряет данные (FR-24).
- Поток-писатель: очередь `queue.Queue(maxsize=database.writer_queue_size)`;
  команда — `(callable, future)`. Писатель забирает до 50 команд, группирует
  подряд идущие `commit_run` в одну транзакцию `BEGIN IMMEDIATE … COMMIT`
  (атомарность каждого прогона сохраняется: при ошибке транзакция
  откатывается, future получает исключение). Команды, меняющие цели/пользователей,
  выполняются отдельными транзакциями в порядке поступления. При остановке
  писатель дорабатывает все команды, уже находящиеся в очереди, и закрывает
  соединение (NFR-24).
- `commit_run(payload)` в одной транзакции: `INSERT runs`; `INSERT
  probe_results` для каждой проверки; чтение `target_state` и цели; вызов
  `detector.apply_run`; обновление `target_state` (`state`, счётчики,
  `open_incident_id`, `last_run_at`, `last_run_success`, `last_response_ms`,
  `last_failure_*`, `updated_at`); при открытии — `INSERT incidents` и
  `UPDATE target_state.open_incident_id`; при закрытии — `UPDATE incidents SET
  closed_at`; `INSERT events` (`incident_opened`/`incident_closed`) ровно один
  раз; после `COMMIT` — постановка уведомлений и возврат `RunResult` с
  `run_id`, `incident_event`.
- Чтение: независимые соединения; все SQL-запросы — только с параметрами `?`
  (NFR-17); никакого склеивания строк. Режим WAL обеспечивает чтение без
  блокировки записи (NFR-12, `{{ист:sqlite-wal}}`).
- Оценка объёма (для 50 целей с интервалом 30 с и четырьмя видами проверок):
  - одной цели за сутки: `86400 / 30 = 2880` прогонов и `2880 × 4 = 11 520`
    результатов проверок, всего **14 400 строк/сутки**;
  - 50 целей за 30 суток: 4 320 000 прогонов и 17 280 000 результатов проверок;
  - при оценке ~90 байт на строку `runs` с индексами и ~170 байт на строку
    `probe_results` с индексами (JSON-детали, строки UTC, индексы) — около
    **3,3 ГБ** (диапазон 2,5–4 ГБ с учётом WAL и свободных страниц);
  - часовые сводки: 5 строк на цель в час (`run` + 4 вида) = 120 строк/сутки
    на цель; 50 целей × 30 суток = 180 000 строк (~15 МБ), за год ~2,2 млн
    строк (~180 МБ), что позволяет хранить сводки без ограничения срока.
  Отсюда политика: сырые данные — 30 суток (FR-25, NFR-05), сводки — постоянно;
  интервал 30 с по умолчанию выбран как компромисс (при 5 с объём в 6 раз
  больше).
- Резервное копирование: `backup_database()` (онлайн, через `sqlite3` backup
  API) или при остановленном сервисе — копирование файла базы после
  `PRAGMA wal_checkpoint(TRUNCATE)`; файлы `-wal`/`-shm` без основного файла
  копировать нельзя. Порядок описан в руководстве администратора (DOC-10).

---

## 10. Границы ответственности ядра и веб-части

| Вопрос | Ядро (`monitor\` вне `web\`) | Веб-часть (`monitor\web\`) |
|---|---|---|
| Пользователи и пароли | таблицы `users`, хеширование PBKDF2, `create_user/list_users/delete_user/change_password/authenticate` | вызов методов фасада, проверка полей формы, вывод ошибок |
| Сессии | таблица `sessions`, генерация токена и CSRF, `login/get_session/logout/cleanup_expired_sessions` | cookie `monitor_session`, извлечение токена из cookie, вызов `get_session` на каждом запросе |
| Роли | хранит `role`, возвращает в `User`/`Session` | проверка роли на каждом запросе: чтение — обе роли, изменения — только `admin`; 401/403 |
| CSRF | выдаёт `csrf_token` в `Session` | проверяет заголовок `X-CSRF-Token` против `session.csrf_token` (и cookie `monitor_csrf`) постоянным по времени сравнением; pre-auth токен для входа — целиком в веб-части |
| Ограничение попыток входа | — | счётчик неудач в памяти (`auth.py`) по паре (логин в нижнем регистре, IP), ответ 429 |
| Заголовки безопасности, статика, маршрутизация | — | `server.py`, `router.py`, `auth.py` |
| Валидация данных цели | полная валидация в `create_target/update_target` (`ValidationError` с полем) | предварительная проверка в браузере и отображение ошибки сервера у поля; те же правила в `api.md` |
| Журнал событий в БД | пишет `events` | — (только читает через API при необходимости) |
| Журнал приложения | настраивает `logging`, пишет ядро | пишет веб-события (вход, отказ, 500) без секретов |
| Демонстрационный стенд | не импортирует `demo` | не импортирует `demo`; CLI `demo` запускает стенд отдельным процессом |

Точка входа веб-сервера:

```python
# monitor/web/server.py
class WebServer:
    def __init__(self, service: MonitorService, config: AppConfig,
                 host: str | None = None, port: int | None = None) -> None
    @property
    def host(self) -> str
    @property
    def port(self) -> int                 # фактический порт (важно при port=0 в тестах)
    @property
    def base_url(self) -> str             # "http://127.0.0.1:<port>"
    def start(self) -> None               # неблокирующий: сервер в потоке; bind ошибка -> OSError
    def stop(self, timeout: float = 5.0) -> None   # идемпотентный; закрывает сокет
```

`host`/`port` по умолчанию берутся из `config.server.bind_host`/`config.server.port`.
`service` может быть подменным объектом с теми же методами, что
`MonitorService` (для тестов веб-части).

---

## 11. Командная строка (`python -m monitor`)

Общие правила: запуск из корня проекта (`project\`); глобальная опция
`--config PATH` (по умолчанию: `config\config.json`, если файла нет —
`config\config.example.json`); все сообщения в консоль — UTF-8, на русском
(кроме сообщений logging — они на английском и идут в файл и, при
`logging.console = true`, в stderr). Коды возврата: `0` — успех, `1` — ошибка
выполнения (БД, файлы, занятый порт, неверные учётные данные), `2` — ошибка
аргументов или конфигурации. Секреты (пароли) читаются через
`getpass.getpass()` без эха и никогда не печатаются и не логируются (FR-51,
NFR-18).

| Команда | Аргументы | Действие |
|---|---|---|
| `init` | `--admin-username NAME` (по умолчанию `admin`) | Инициализирует БД (схема + WAL, идемпотентно, FR-24). Если пользователя с таким именем нет — запрашивает пароль дважды (`getpass`, не короче 8 символов, совпадение), создаёт администратора. Если есть — сообщает и ничего не меняет. Печатает итог; код 0. (FR-51) |
| `admin create` | `--username NAME --role admin\|viewer` | Запрашивает пароль дважды без эха, создаёт пользователя; ошибки — код 1/2 |
| `admin passwd` | `--username NAME` | Запрашивает новый пароль дважды, меняет пароль (сессии пользователя аннулируются) |
| `admin list` | — | Печатает таблицу `ID, LOGIN, ROLE, CREATED_AT` |
| `admin delete` | `--username NAME` | Удаляет пользователя (последнего администратора удалить нельзя) |
| `once` | `[--target-id ID ...]` | Разовая проверка всех включённых целей (или указанных id) через `service.run_once()`; печатает сводную таблицу: `ID`, `Цель`, `Результат` (`успех`/`неудача`), `Длительность, мс`, `Причина` (вид:статус), затем итог «Всего / успешных / неуспешных». Результаты и инциденты сохраняются в БД. Код 0, если проверка выполнена (даже при неуспешных целях). (FR-52) |
| `run` | `[--auto-stop-hours HOURS]` | Инициализирует БД, запускает `MonitorService.start()` и `WebServer.start()`; печатает адрес `http://127.0.0.1:<port>` и подсказку о входе. Блокируется до `Ctrl+C`, сигнала остановки (SIGINT/SIGTERM/SIGBREAK) или истечения `HOURS` (вещественное число > 0) — затем `service.stop(reason="auto_stop"/"signal")`, `web.stop()`, код 0; общее время остановки ≤ 5 с. (FR-53, FR-55, NFR-07) |
| `demo` | `[--auto-stop-hours HOURS]` | Запускает стенд отдельным процессом (`python demo\target_app.py --config ...`), ждёт готовности его контрольного API (не дольше 5 с); инициализирует БД; проверяет наличие хотя бы одного администратора (иначе сообщение «Сначала выполните python -m monitor init» и код 1); создаёт демонстрационную цель, если цели с именем «Демо-стенд» ещё нет: адрес `http://127.0.0.1:<demo.port>/health`, порт `demo.port`, проверки `["tcp","http"]`, интервал 10 с, таймаут 5 с, N=3, M=2, `expected_substring = demo.default_content` (FR-54). Далее как `run`. При остановке останавливает стенд командой `POST /control/stop` (см. `contracts\demo_api.md`), при необходимости завершает процесс |
| `--help`, `--version` | — | Справка / версия |

Сигналы: `KeyboardInterrupt` (Ctrl+C) и SIGTERM обрабатываются как штатная
остановка (`reason="signal"`); таймер автоостановки — отдельный поток или
ожидание с таймаутом, по истечении — `reason="auto_stop"`.

---

## 12. Веб-интерфейс: состав и правила (сводно)

Подробные маршруты, тела запросов и ответы — в `docs\api.md`.

- Страницы: `/login` (вход), `/summary` (сводка), `/targets/{id}` (страница
  цели), `/targets/new` и `/targets/{id}/edit` (форма, только администратор),
  `/incidents` (журнал инцидентов), `/users` (управление пользователями, только
  администратор). Корень `/` перенаправляет на `/summary` или `/login`.
- HTML-страницы — оболочки: данные загружаются JavaScript из REST API; в разметке
  нет пользовательских данных, кроме экранированного имени пользователя и
  `meta name="csrf-token"`. CSP `default-src 'self'` запрещает встроенные
  скрипты и стили, поэтому весь JS/CSS — в `monitor\web\static\`, без inline
  обработчиков и `eval`; пользовательские строки вставляются только через
  `textContent`/экранирование.
- Автообновление данных: одна константа `REFRESH_INTERVAL_MS = 5000` (5–10 с);
  при `document.hidden` опрос приостанавливается, при возврате на вкладку —
  немедленное обновление. Ошибка сети/сервера: баннер «Нет связи с сервером.
  Повторная попытка…», последние данные остаются с пометкой; 401 → переход на
  `/login`; 403 → сообщение «Недостаточно прав».
- Обязательные состояния каждого экрана: «загрузка», «нет данных», «пустой
  список», «ошибка», «недостаточно прав» — со своим текстом на русском.
- Время: API отдаёт UTC; интерфейс показывает местное время браузера
  (`Intl.DateTimeFormat('ru-RU', …)`), подписи и состояния — на русском:
  `UP` → «Доступна», `DOWN` → «Недоступна», `UNKNOWN` → «Нет данных».
- Роли: наблюдатель не видит кнопок изменения (скрываются) и при прямом
  обращении к страницам формы/пользователей получает HTML 403; API-запросы
  изменения возвращают 403 (FR-37, FR-44, NFR-16).

---

## 13. Демонстрационный стенд

Контракт полностью описан в `docs\contracts\demo_api.md`: процесс
`demo\target_app.py` (только стандартная библиотека Python), целевой
HTTP-сервер на `127.0.0.1:8081` (порт настраивается) и контрольный
HTTP-сервер на `127.0.0.1:8082` (порт настраивается) с режимами `normal`,
`delay`, `error`, `down`, `alternating`. В режиме `down` целевой сокет
закрыт — соединение к нему отклоняется (`refused`), поэтому управление
вынесено на отдельный локальный контрольный порт.

---

## 14. Инварианты и чек-лист соответствия контракту

1. Веб-часть не импортирует внутренние модули ядра; ядро не импортирует
   `monitor.web` и `demo`.
2. Все записи в SQLite идут через один поток-писатель; чтение — отдельными
   соединениями; все SQL-запросы параметризованы.
3. Любая сетевая операция (проверка, SMTP, webhook) имеет таймаут; ожидания в
   тестах не дольше 0,5 с (NFR-21).
4. Время в БД и API — UTC `YYYY-MM-DDTHH:MM:SSZ`; в интерфейсе — местное;
   измерение длительностей — монотонным таймером (NFR-19).
5. Пароли — только PBKDF2-HMAC-SHA256 (соль ≥ 16 байт, итераций ≥ 200 000);
   в журнал не попадают пароли, токены сессий и CSRF (FR-43, NFR-14, NFR-15,
   NFR-18).
6. Остановка `MonitorService.stop()` возвращает управление не позднее 5 с
   (с `timeout=5.0`) и не теряет подтверждённых данных; открытый инцидент при
   остановке не закрывается (NFR-07, NFR-24, FR-55).
7. Значения по умолчанию и ограничения настроек — строго по `docs\config.md`;
   посторонние пакеты не используются (NFR-11, NFR-23).
