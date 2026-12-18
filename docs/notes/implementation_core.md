# Реализация ядра мониторинга (заметка для писателя)

Пакет `monitor\` вне `monitor\web\` реализован на стандартной библиотеке Python 3.10+
(проверялось на Python 3.13). Внешних зависимостей нет. Все модули ядра используют UTC
в формате `YYYY-MM-DDTHH:MM:SSZ`, монотонные часы для длительностей и переданный
`Clock` (в тестах — `VirtualClock`), поэтому тесты ядра не зависят от сети и реальных
задержек (кроме локальных loopback-заглушек в пределах 0,5 с).

## 1. Состав и назначение модулей

| Модуль | Назначение |
|---|---|
| `monitor\models.py` | Типы данных (цель, проверка, прогон, статус, инцидент, отчёт, пользователь, сессия), исключения, `Clock`/`SystemClock`, `format_utc`/`parse_utc`, датаклассы настроек |
| `monitor\config.py` | `load_config`, `validate_config`, `default_config`, `config_to_dict`, `configure_logging`; проверка всех параметров `docs\config.md`, пароль SMTP только из `MONITOR_SMTP_PASSWORD` |
| `monitor\probes\dns.py`, `tcp.py`, `http.py`, `icmp.py` | Четыре вида проверок; единый `ProbeResult`; у каждой сетевой операции таймаут |
| `monitor\probes\__init__.py` | Реестр `PROBES` и `run_run(target, clock)` — последовательный прогон всех проверок цели в каноническом порядке `dns → icmp → tcp → http` |
| `monitor\detector.py` | Чистый автомат состояний `UNKNOWN/UP/DOWN` и порогов N/M; никакого ввода-вывода |
| `monitor\aggregator.py` | Чистые функции: доступность, ближайший ранг 95-го перцентиля, статистика времени ответа, часовые сводки, корзины графика, интервалы простоя |
| `monitor\storage.py` | SQLite/WAL, поток-писатель, транзакции прогонов, чтения отдельными соединениями, сводки, очистка, пользователи, сессии, резервное копирование |
| `monitor\scheduler.py` | Диспетчер расписания (`monitor-scheduler`), пул `ThreadPoolExecutor` (`monitor-worker`), защита от наложений, счётчик `overlaps_total`, тестовый `tick()` |
| `monitor\notifier.py` | Очередь уведомлений (`monitor-notifier`), каналы `JournalChannel`, `WebhookChannel`, `SmtpChannel`, шаблон полезной нагрузки |
| `monitor\service.py` | Фасад `MonitorService` — единственная точка входа для CLI, веба и тестов; PBKDF2, сессии, валидация целей, показатели |
| `monitor\__main__.py` | CLI: `init`, `admin`, `once`, `run`, `demo`, автоостановка, сигналы, коды возврата 0/1/2 |

## 2. Фрагменты кода для технологического раздела

Ниже — 8 коротких фрагментов (15–25 строк), которые удобно показать в главе
«Реализация программной системы». Полные тексты — в указанных файлах.

### 2.1. Автомат состояний и инцидентов (`detector.py`, `apply_run`)

Чистая функция без БД: по прогону и текущим счётчикам решает, открыть или закрыть
инцидент. Порог отказа N и восстановления M берутся из цели; смена исхода сбрасывает
противоположный счётчик.

```python
def apply_run(state: TargetRuntime, run: RunResult, target: Target) -> DetectionResult:
    n = max(1, int(target.failure_threshold))
    m = max(1, int(target.recovery_threshold))
    current, succ, fail = state.state, int(state.consecutive_successes), int(state.consecutive_failures)
    open_id = state.open_incident_id
    if run.success:
        fail = 0
        succ += 1
        if current == "DOWN" and succ >= m:
            return DetectionResult("UP", succ, 0, None, "closed")
        if current == "DOWN":
            return DetectionResult("DOWN", succ, 0, open_id, None)
        return DetectionResult("UP", succ, 0, open_id, None)
    succ = 0
    fail += 1
    if current == "DOWN":
        return DetectionResult("DOWN", 0, fail, open_id, None)
    if fail >= n:
        return DetectionResult("DOWN", 0, fail, open_id, "opened")
    return DetectionResult("UP", 0, fail, open_id, None)
```

### 2.2. Шаг расписания (`scheduler.py`, `tick`)

Диспетчер хранит `next_due` в шкале монотонных часов. Если цель уже выполняется
(`in_flight`), новый прогон не запускается, а попытка учитывается в `overlaps_total`.
Разные цели уходят в пул параллельно.

```python
def tick(self) -> list[int]:
    with self._lock:
        self._ensure_loaded_locked()
        now = self.clock.monotonic()
        launched: list[int] = []
        for tid in sorted(self._targets):
            target = self._targets[tid]
            if not target.enabled:
                continue
            due = self._next_due.setdefault(tid, now)
            if due > now:
                continue
            if tid in self._in_flight:
                self._overlaps_total += 1
                logger.warning("Target %s is still in flight; run skipped", tid)
                continue
            self._in_flight.add(tid)
            self._next_due[tid] = due + float(target.interval_s)
            future = self._ensure_executor_locked().submit(self._execute_target, target)
            self._futures.add(future)
            future.add_done_callback(self._on_future_done)
            launched.append(tid)
        return launched
```

### 2.3. Транзакция сохранения прогона (`storage.py`, `_cmd_commit_run`)

Пишутся строка прогона и все проверки, затем читается `target_state`, вызывается
автомат, обновляется состояние, при необходимости создаётся/закрывается инцидент и
ровно одно событие `incident_opened`/`incident_closed`. Всё — в одной транзакции
`BEGIN IMMEDIATE … COMMIT` потока-писателя. Ниже сокращённый фрагмент:

```python
cur = conn.execute(
    "INSERT INTO runs (target_id, started_at, duration_ms, success, status, "
    "failure_kind, failure_status) VALUES (?, ?, ?, ?, ?, ?, ?)",
    (run.target_id, run.started_at, float(run.duration_ms),
     1 if run.success else 0, "success" if run.success else "failed",
     None if run.success else run.failure_kind,
     None if run.success else run.failure_status),
)
run_id = int(cur.lastrowid)
for result in run.results:
    conn.execute(
        "INSERT INTO probe_results (run_id, target_id, kind, checked_at, status, "
        "response_time_ms, details, meta_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, run.target_id, result.kind, result.checked_at, result.status,
         float(result.response_time_ms), result.details, _json_compact(result.meta)),
    )
state_row = conn.execute(
    "SELECT state, consecutive_successes, consecutive_failures, open_incident_id "
    "FROM target_state WHERE target_id = ?", (run.target_id,)).fetchone()
detection = apply_run(TargetRuntime(state_row["state"],
    int(state_row["consecutive_successes"]),
    int(state_row["consecutive_failures"]), state_row["open_incident_id"]), run, target)
```

### 2.4. Доступность и 95-й перцентиль (`aggregator.py`)

Метод ближайшего ранга: для `n` значений берётся элемент с индексом
`ceil(0.95 × n) − 1` в отсортированном ряду. Доступность округляется до двух знаков;
при `T = 0` возвращается `None` («нет данных»).

```python
def nearest_rank_percentile(values: Sequence[float], p: float) -> float | None:
    data = sorted(float(v) for v in values)
    if not data:
        return None
    rank = math.ceil(round(p * len(data), 9))
    rank = min(max(rank, 1), len(data))
    return float(data[rank - 1])

def availability(total_runs: int, successful_runs: int) -> float | None:
    total = int(total_runs)
    if total <= 0:
        return None
    success = max(0, min(int(successful_runs), total))
    return round(success * 100.0 / total, 2)
```

### 2.5. Разбор вывода ping.exe без привязки к языку (`probes\icmp.py`)

На Windows основной путь — `IcmpSendEcho` через `ctypes` (без прав администратора).
Запасной путь вызывает `ping.exe -n 1 -w <мс> <host>` и декодирует вывод в кодировке
консоли с `errors="replace"`. Признак настоящего ответа — строка с `TTL=`; время —
число перед `ms`/`мс` в этой строке. Код возврата утилиты не является единственным
признаком успеха.

```python
def parse_ping_output(stdout: str) -> PingParseResult:
    text = stdout if isinstance(stdout, str) else str(stdout or "")
    ttl_lines = [line for line in text.splitlines() if "ttl=" in line.lower()]
    success = bool(ttl_lines)
    response_time_ms = None
    if ttl_lines:
        match = _TIME_RE.search(ttl_lines[0])   # (\d+(?:[.,]\d+)?)\s*(?:ms|мс)
        if match:
            response_time_ms = float(match.group(1).replace(",", "."))
        if response_time_ms is None:
            response_time_ms = 0.0
    sent_match, received_match = _SENT_RE.search(text), _RECEIVED_RE.search(text)
    if sent_match and received_match:
        sent, received = int(sent_match.group(1)), int(received_match.group(1))
    else:
        sent = max(1, len(ttl_lines)) if ttl_lines else 1
        received = len(ttl_lines)
    received = min(received, sent) if sent else received
    packet_loss = 100.0 if sent == 0 else round((sent - received) * 100.0 / sent, 2)
    return PingParseResult(success, response_time_ms, sent, received, packet_loss)
```

### 2.6. Webhook с повторами и нарастающей паузой (`notifier.py`)

Попыток всего `retries` (по умолчанию 3). Пауза перед повтором номер `k` —
`backoff_s × 2^(k−1)`. Ошибка канала ловится и пишется в журнал `ERROR` без секретов,
не прерывая остальные каналы и расписание.

```python
for attempt in range(1, attempts + 1):
    try:
        request = urllib.request.Request(
            cfg.url, data=body,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST")
        with urllib.request.urlopen(request, timeout=cfg.timeout_s) as response:
            status = getattr(response, "status", None) or response.getcode()
            if status is not None and 200 <= int(status) < 300:
                return True
            last_error = f"unexpected HTTP status {status}"
    except urllib.error.HTTPError as exc:
        last_error = f"HTTP {exc.code}"
    except Exception as exc:
        last_error = f"{type(exc).__name__}: {exc}"
    if attempt < attempts:
        delay = float(cfg.backoff_s) * (2 ** (attempt - 1))
        if delay > 0:
            self._sleep(delay)
logger.error("Webhook delivery failed for event %s after %d attempt(s): %s",
             event, attempts, _clean_text(last_error))
return False
```

### 2.7. Ограниченная по времени остановка (`service.py`, `stop`)

Сначала выставляется `stop_event` диспетчера и ожидаются уже запущенные прогоны не дольше
выделенного бюджета; затем через поток-писатель закрывается открытый интервал монитора
с причиной (`normal`, `signal`, `auto_stop`, `error`), останавливается уведомления и
писатель. Открытый инцидент цели при остановке не закрывается.

```python
budget = max(0.0, float(timeout))
deadline = time.monotonic() + budget
if maint_stop is not None:
    maint_stop.set()
scheduler_budget = max(0.0, budget - min(0.3, budget * 0.25)) if budget > 0 else 0.0
if scheduler is not None:
    scheduler.stop(timeout=scheduler_budget)
if self.storage.writer_running:
    remaining = max(0.0, deadline - time.monotonic())
    future = self.storage.submit(
        self.storage._cmd_close_interval, format_utc(self._clock.now()), str(reason))
    future.result(timeout=min(0.5, remaining))
if notifier is not None:
    notifier.stop(timeout=max(0.0, deadline - time.monotonic()))
self.storage.close_writer(timeout=max(0.0, deadline - time.monotonic()))
self.storage.set_notifier(None)
self.storage.set_persistent_mode(False)
```

### 2.8. Командная строка: разовая проверка и автоостановка (`__main__.py`)

`once` вызывает `MonitorService.run_once()` и печатает таблицу; `run`/`demo` ждут событие
остановки или таймер `--auto-stop-hours`, затем останавливают сервис и веб-сервер.
Сигналы `SIGINT/SIGTERM/SIGBREAK` переводятся в причину `signal`.

```python
for sig_name in ("SIGTERM", "SIGBREAK", "SIGINT"):
    sig = getattr(signal, sig_name, None)
    if sig is not None:
        signal.signal(sig, handler)              # handler ставит stop_event и reason="signal"
deadline = time.monotonic() + auto_stop_hours * 3600.0 if auto_stop_hours else None
while not stop_event.is_set():
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            reason_box["reason"] = "auto_stop"
            break
        stop_event.wait(min(0.2, remaining))
    else:
        stop_event.wait(0.2)
service.stop(timeout=4.5, reason=reason_box["reason"])
web.stop(timeout=max(0.0, 5.0 - (time.monotonic() - stop_started)))
```

## 3. Как устроена работа с базой данных

- **Схема.** Файл `docs\db_schema.sql` выполняется идемпотентно (`IF NOT EXISTS`) при
  инициализации; проверяется `PRAGMA journal_mode = wal`. Все соединения включают
  `PRAGMA foreign_keys = ON` и `PRAGMA busy_timeout` из конфигурации.
- **Один писатель.** В SQLite пишет только поток `monitor-db-writer` через очередь
  `queue.Queue(maxsize = database.writer_queue_size)`. Команда — `(callable, Future)`.
  Писатель забирает до 50 команд; подряд идущие сохранения прогонов (`commit_run`)
  группируются в одну транзакцию `BEGIN IMMEDIATE … COMMIT`, каждый прогон защищён
  `SAVEPOINT` (ошибка одного прогона не отменяет остальные). Остальные команды
  (цели, пользователи, сессии, обслуживание) выполняются отдельными транзакциями в
  порядке поступления.
- **Чтение.** Каждый запрос открывает отдельное соединение с `PRAGMA query_only = ON`;
  WAL позволяет читать во время записи. Все SQL-запросы параметризованы знаком `?`.
- **События и уведомления.** В той же транзакции, что открывает/закрывает инцидент,
  добавляется строка `events` (`incident_opened`/`incident_closed`) с `details_json`.
  После `COMMIT` полезная нагрузка неблокирующе кладётся в очередь `Notifier`;
  канал журнала пишет английское сообщение уровня `WARNING`/`INFO`, при настроенных
  параметрах работают webhook и SMTP.
- **Обслуживание (`run_maintenance`).** Строит отсутствующие часовые сводки
  `hourly_summaries` для завершённых часов и пересчитывает последний завершённый час,
  удаляет сырые прогоны старше `raw_cutoff_hour = floor_hour(now − retention_days)`
  пакетами по 5000 строк (каскадом удаляются `probe_results`), удаляет истёкшие
  сессии. При удалении > 0 строк пишется событие `maintenance_cleanup`. Часовые сводки
  хранятся без ограничения срока; запросы показателей для часов старше порога берут
  сводки, для свежих — сырые данные (без двойного счёта).
- **Резервное копирование.** `MonitorService.backup_database(path)` использует
  `sqlite3.Connection.backup` из отдельного соединения; каталог назначения создаётся,
  существующий файл перезаписывается; безопасно при работающем сервисе (WAL).
- **Целостность.** `ux_incidents_one_open` не даёт открыть второй инцидент по цели;
  `CHECK`-ограничения контролируют статусы, порты и согласованность `runs`;
  `ON DELETE CASCADE/SET NULL` очищают зависимые строки при удалении цели.

## 4. Основные параметры настройки (`config\config.example.json`)

| Секция | Ключевые параметры | За что отвечают |
|---|---|---|
| `server` | `bind_host`, `port`, `session_ttl_s`, `history_max_limit` | адрес/порт веб-части и API (по умолчанию только `127.0.0.1:8080`), время жизни сессии, максимальный `limit` истории |
| `database` | `path`, `retention_days`, `maintenance_interval_s`, `heartbeat_interval_s`, `writer_queue_size`, `busy_timeout_ms` | файл БД, срок хранения сырых данных (30 суток), период сводок/очистки, обновление `heartbeat_at`, размер очереди писателя, ожидание блокировки SQLite |
| `monitoring` | `min_interval_s`, `default_interval_s`, `default_timeout_s`, `default_failure_threshold`, `default_recovery_threshold`, `workers`, `scheduler_tick_s` | минимальный интервал цели (5 с), значения по умолчанию для формы/API, пороги N/M по умолчанию, размер пула рабочих, шаг диспетчера |
| `logging` | `level`, `file`, `max_bytes`, `backup_count`, `console` | уровень, файл UTF-8 с ротацией `RotatingFileHandler`, архивные копии, дублирование в stderr |
| `notifications.webhook` | `enabled`, `url`, `timeout_s`, `retries`, `backoff_s` | отправка JSON POST при инцидентах, число попыток и пауза `backoff_s × 2^(k−1)` |
| `notifications.smtp` | `enabled`, `host`, `port`, `security`, `username`, `from_addr`, `to_addrs`, `timeout_s` | письма об инцидентах; пароль берётся только из переменной окружения `MONITOR_SMTP_PASSWORD`, в JSON и журнал не попадает |
| `reporting` | `slo_target_pct`, `chart_max_points` | целевой уровень доступности для `meets_slo`, число точек графика по умолчанию |
| `security` | `pbkdf2_iterations`, `session_token_bytes` | итерации PBKDF2-HMAC-SHA256 (не менее 200 000), длина токена сессии (не менее 32 байт) |
| `demo` | `bind_host`, `port`, `control_port`, `initial_mode`, `delay_ms`, `error_code`, `content` | параметры демонстрационного стенда (`127.0.0.1:8081`, контроль `8082`) |

Пароли администраторов задаются только командами `init`/`admin` через `getpass` и
хранятся как PBKDF2-хеш с случайной солью 16 байт. Токен сессии передаётся в cookie
веб-частью, в БД хранится только его SHA-256.

## 5. Запуск из командной строки

Запуск из корня проекта `project\`:

```
python -m monitor init --admin-username admin
python -m monitor admin create --username viewer1 --role viewer
python -m monitor admin list
python -m monitor admin passwd --username viewer1
python -m monitor admin delete --username viewer1
python -m monitor once
python -m monitor once --target-id 1 2
python -m monitor run
python -m monitor run --auto-stop-hours 0.5
python -m monitor demo --auto-stop-hours 1
```

Глобальная опция `--config PATH` (по умолчанию `config\config.json`, если файла нет —
`config\config.example.json`) ставится до команды. `init` идемпотентно создаёт схему и
администратора, запрашивая пароль дважды без эха. `once` печатает таблицу
`ID / Цель / Результат / Длительность, мс / Причина` и итог «Всего / успешных /
неуспешных», код 0 даже при неуспешных целях. `run` печатает адрес веб-интерфейса и
работает до `Ctrl+C`, сигнала или таймера. `demo` запускает стенд отдельным процессом,
ждёт готовности контрольного API, проверяет наличие администратора (иначе просит
выполнить `init` и возвращает 1), создаёт цель «Демо-стенд» и запускает монитор.
Коды возврата: `0` — успех, `1` — ошибка выполнения, `2` — ошибка аргументов/конфигурации.

## 6. Тесты и принятые решения

- Тесты ядра: `tests\test_core_*.py` (133 теста `unittest`), запуск из `project\`:
  `python -m unittest discover -s tests -p "test_core_*.py" -v`.
  Все тесты офлайн, используют `VirtualClock` и временные БД `tempfile`; локальные
  HTTP/TCP-заглушки поднимаются только на `127.0.0.1` со случайным портом.
  Фактический прогон: `Ran 133 tests in ~12 s — OK`.
- Образцы вывода `ping.exe`: русский снят на машине (`ping -n 2 127.0.0.1`, код 0),
  английский и вариант «узел недоступен» сохранены в `tests\fixtures\`. Тестами
  подтверждено, что код возврата не является единственным признаком успеха.
- Сетевые отказы в тестах моделируются подменой исключений (`ConnectionRefusedError`,
  `socket.timeout`, `ssl.SSLCertVerificationError`), так как на проверочной машине
  подключение к закрытому loopback-порту может завершаться таймаутом, а не отказом.
- Фоновое обслуживание запускается отдельным демон-потоком `monitor-maintenance` из
  `MonitorService.start()` (первый цикл — сразу, далее с периодом
  `database.maintenance_interval_s`); это не противоречит architecture.md (п. 1.2,
  8.1), но в матрице трассируемости FR-23 указывает также `scheduler.py` — фактически
  сводки строит `storage.py`/`aggregator.py` по расписанию сервиса.
- `heartbeat_at` обновляет поток `monitor-scheduler` с периодом
  `database.heartbeat_interval_s`.
- Для удобства тестов и отладки `MonitorService` хранит ссылку на внутреннее
  хранилище в атрибуте `storage`; контрактные методы и свойства (`config`, `running`,
  `overlaps_total`) при этом совпадают с architecture.md дословно.
