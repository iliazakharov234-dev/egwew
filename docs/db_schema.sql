-- Схема базы данных системы мониторинга сетевой доступности веб-приложения.
-- СУБД: SQLite 3 (модуль sqlite3 стандартной библиотеки Python, Python 3.10+).
-- Все моменты времени хранятся в UTC в формате ISO 8601: YYYY-MM-DDTHH:MM:SSZ.
-- Файл выполняется скриптом sqlite3 как в пустой базе, так и повторно
-- (все объекты создаются с IF NOT EXISTS); данные при повторном запуске не теряются.
--
-- Требования к подключению (выполняет модуль monitor/storage.py):
--   * PRAGMA foreign_keys = ON;   (включается на каждом соединении)
--   * PRAGMA journal_mode = WAL;  (ниже, постоянный режим файла базы)
--   * PRAGMA busy_timeout = <database.busy_timeout_ms>; (по умолчанию 5000)
-- Запись выполняет один поток-писатель; чтение — отдельные соединения.

PRAGMA foreign_keys = ON;
PRAGMA journal_mode = WAL;
PRAGMA synchronous = NORMAL;
PRAGMA busy_timeout = 5000;

-- ---------------------------------------------------------------------------
-- 1. Цели мониторинга
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS targets (
    id                      INTEGER PRIMARY KEY AUTOINCREMENT,
    name                    TEXT    NOT NULL
                                    CHECK (length(trim(name)) BETWEEN 1 AND 100),
    address                 TEXT    NOT NULL
                                    CHECK (length(trim(address)) BETWEEN 1 AND 255),
    port                    INTEGER NOT NULL CHECK (port BETWEEN 1 AND 65535),
    -- JSON-массив включённых видов проверок в каноническом порядке:
    -- ["dns","icmp","tcp","http"] (непустой, без повторов; проверяет монитор).
    checks                  TEXT    NOT NULL CHECK (checks LIKE '[%]'),
    interval_s              REAL    NOT NULL CHECK (interval_s > 0),
    timeout_s               REAL    NOT NULL CHECK (timeout_s > 0),
    failure_threshold       INTEGER NOT NULL DEFAULT 3 CHECK (failure_threshold >= 1),
    recovery_threshold      INTEGER NOT NULL DEFAULT 2 CHECK (recovery_threshold >= 1),
    expected_substring      TEXT    CHECK (expected_substring IS NULL OR length(expected_substring) BETWEEN 1 AND 256),
    forbidden_substring     TEXT    CHECK (forbidden_substring IS NULL OR length(forbidden_substring) BETWEEN 1 AND 256),
    enabled                 INTEGER NOT NULL DEFAULT 1 CHECK (enabled IN (0, 1)),
    created_at              TEXT    NOT NULL,
    updated_at              TEXT    NOT NULL
);

-- ---------------------------------------------------------------------------
-- 2. Текущее состояние цели (строка создаётся вместе с целью, target_id = 1:1)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS target_state (
    target_id               INTEGER PRIMARY KEY REFERENCES targets(id) ON DELETE CASCADE,
    state                   TEXT    NOT NULL DEFAULT 'UNKNOWN'
                                    CHECK (state IN ('UNKNOWN', 'UP', 'DOWN')),
    consecutive_successes   INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_successes >= 0),
    consecutive_failures    INTEGER NOT NULL DEFAULT 0 CHECK (consecutive_failures >= 0),
    open_incident_id        INTEGER REFERENCES incidents(id) ON DELETE SET NULL,
    last_run_at             TEXT,
    last_run_success        INTEGER CHECK (last_run_success IN (0, 1)),
    last_response_ms        REAL    CHECK (last_response_ms IS NULL OR last_response_ms >= 0),
    last_failure_kind       TEXT    CHECK (last_failure_kind IS NULL OR last_failure_kind IN ('dns', 'icmp', 'tcp', 'http')),
    last_failure_status     TEXT    CHECK (last_failure_status IS NULL OR last_failure_status IN
                                    ('success', 'timeout', 'refused', 'dns_error', 'http_error', 'content_mismatch', 'error')),
    updated_at              TEXT    NOT NULL
);

-- ---------------------------------------------------------------------------
-- 3. Прогоны цели (один подход: все включённые проверки одной цели вместе)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS runs (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id       INTEGER NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    started_at      TEXT    NOT NULL,
    duration_ms     REAL    NOT NULL CHECK (duration_ms >= 0),
    success         INTEGER NOT NULL CHECK (success IN (0, 1)),
    status          TEXT    NOT NULL CHECK (status IN ('success', 'failed')),
    failure_kind    TEXT    CHECK (failure_kind IS NULL OR failure_kind IN ('dns', 'icmp', 'tcp', 'http')),
    failure_status  TEXT    CHECK (failure_status IS NULL OR failure_status IN
                            ('success', 'timeout', 'refused', 'dns_error', 'http_error', 'content_mismatch', 'error')),
    CHECK (
        (success = 1 AND status = 'success' AND failure_kind IS NULL AND failure_status IS NULL)
        OR
        (success = 0 AND status = 'failed' AND failure_kind IS NOT NULL AND failure_status IS NOT NULL)
    )
);

-- ---------------------------------------------------------------------------
-- 4. Результаты отдельных проверок прогона (единый формат, FR-13)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS probe_results (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id            INTEGER NOT NULL REFERENCES runs(id) ON DELETE CASCADE,
    target_id         INTEGER NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    kind              TEXT    NOT NULL CHECK (kind IN ('dns', 'icmp', 'tcp', 'http')),
    checked_at        TEXT    NOT NULL,
    status            TEXT    NOT NULL CHECK (status IN
                          ('success', 'timeout', 'refused', 'dns_error', 'http_error', 'content_mismatch', 'error')),
    response_time_ms  REAL    NOT NULL CHECK (response_time_ms >= 0),
    details           TEXT    NOT NULL DEFAULT '',
    meta_json         TEXT    NOT NULL DEFAULT '{}',
    UNIQUE (run_id, kind)
);

-- ---------------------------------------------------------------------------
-- 5. Часовые сводки (FR-23): для вида проверки 'run' и для каждого вида проверки.
--    bucket_start — начало часа UTC: YYYY-MM-DDTHH:00:00Z.
--    rtt_* — статистика времени ответа успешных элементов (для 'run' — duration_ms
--    успешных прогонов); NULL, если успешных элементов в часовом интервале нет.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS hourly_summaries (
    target_id       INTEGER NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    kind            TEXT    NOT NULL CHECK (kind IN ('run', 'dns', 'icmp', 'tcp', 'http')),
    bucket_start    TEXT    NOT NULL,
    total_count     INTEGER NOT NULL CHECK (total_count >= 0),
    failure_count   INTEGER NOT NULL CHECK (failure_count >= 0 AND failure_count <= total_count),
    rtt_min_ms      REAL    CHECK (rtt_min_ms IS NULL OR rtt_min_ms >= 0),
    rtt_avg_ms      REAL    CHECK (rtt_avg_ms IS NULL OR rtt_avg_ms >= 0),
    rtt_max_ms      REAL    CHECK (rtt_max_ms IS NULL OR rtt_max_ms >= 0),
    rtt_p95_ms      REAL    CHECK (rtt_p95_ms IS NULL OR rtt_p95_ms >= 0),
    PRIMARY KEY (target_id, kind, bucket_start)
);

-- ---------------------------------------------------------------------------
-- 6. Интервалы работы монитора (FR-27): показывают, когда система работала
--    и когда прогонов не было по причине простоя самого монитора.
--    ended_at IS NULL — интервал открыт (монитор работает сейчас).
--    heartbeat_at обновляется планировщиком каждые monitoring.heartbeat_interval_s;
--    по нему закрывается интервал, оставшийся открытым после аварийного завершения.
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS monitor_intervals (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at    TEXT    NOT NULL,
    heartbeat_at  TEXT    NOT NULL,
    ended_at      TEXT,
    stop_reason   TEXT    CHECK (stop_reason IS NULL OR stop_reason IN ('normal', 'signal', 'auto_stop', 'error')),
    CHECK (ended_at IS NULL OR ended_at >= started_at)
);

-- ---------------------------------------------------------------------------
-- 7. Инциденты недоступности (FR-18 — FR-21)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS incidents (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    target_id       INTEGER NOT NULL REFERENCES targets(id) ON DELETE CASCADE,
    opened_at       TEXT    NOT NULL,
    closed_at       TEXT,
    reason_kind     TEXT    NOT NULL CHECK (reason_kind IN ('dns', 'icmp', 'tcp', 'http')),
    reason_status   TEXT    NOT NULL CHECK (reason_status IN
                        ('success', 'timeout', 'refused', 'dns_error', 'http_error', 'content_mismatch', 'error')),
    reason_details  TEXT    NOT NULL DEFAULT '',
    CHECK (closed_at IS NULL OR closed_at >= opened_at)
);

-- ---------------------------------------------------------------------------
-- 8. Журнал событий (уведомления, действия пользователей, обслуживание)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS events (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at    TEXT    NOT NULL,
    event_type    TEXT    NOT NULL CHECK (event_type IN (
                      'incident_opened', 'incident_closed',
                      'target_created', 'target_updated', 'target_deleted',
                      'target_enabled', 'target_disabled',
                      'user_created', 'user_deleted', 'user_password_changed',
                      'login_failed', 'login_locked',
                      'maintenance_cleanup', 'monitor_started', 'monitor_stopped',
                      'notification_failed')),
    target_id     INTEGER REFERENCES targets(id) ON DELETE SET NULL,
    incident_id   INTEGER REFERENCES incidents(id) ON DELETE SET NULL,
    user_id       INTEGER REFERENCES users(id) ON DELETE SET NULL,
    message       TEXT    NOT NULL DEFAULT '',
    details_json  TEXT    NOT NULL DEFAULT '{}'
);

-- ---------------------------------------------------------------------------
-- 9. Пользователи (пароль в открытом виде не хранится — FR-43, NFR-14)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    username           TEXT    NOT NULL COLLATE NOCASE UNIQUE
                               CHECK (length(username) BETWEEN 3 AND 32),
    role               TEXT    NOT NULL CHECK (role IN ('admin', 'viewer')),
    password_hash      TEXT    NOT NULL CHECK (length(password_hash) = 64),  -- hex PBKDF2-HMAC-SHA256, 32 байта
    password_salt      TEXT    NOT NULL CHECK (length(password_salt) >= 32), -- hex соли, не менее 16 байт
    pbkdf2_iterations  INTEGER NOT NULL CHECK (pbkdf2_iterations >= 200000),
    created_at         TEXT    NOT NULL,
    updated_at         TEXT    NOT NULL
);

-- ---------------------------------------------------------------------------
-- 10. Сессии (хранится только SHA-256-хеш токена; сам токен — в cookie)
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS sessions (
    token_hash    TEXT    PRIMARY KEY CHECK (length(token_hash) = 64),
    user_id       INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    csrf_token    TEXT    NOT NULL CHECK (length(csrf_token) >= 32),
    created_at    TEXT    NOT NULL,
    last_seen_at  TEXT    NOT NULL,
    expires_at    TEXT    NOT NULL
);

-- ---------------------------------------------------------------------------
-- Индексы и ограничения
-- ---------------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_runs_target_started
    ON runs(target_id, started_at, id);
CREATE INDEX IF NOT EXISTS idx_runs_started
    ON runs(started_at);
CREATE INDEX IF NOT EXISTS idx_probe_results_target_kind_checked
    ON probe_results(target_id, kind, checked_at, id);
CREATE INDEX IF NOT EXISTS idx_probe_results_checked
    ON probe_results(checked_at);
CREATE INDEX IF NOT EXISTS idx_incidents_target_opened
    ON incidents(target_id, opened_at);
CREATE INDEX IF NOT EXISTS idx_incidents_opened
    ON incidents(opened_at, closed_at);
-- Не более одного открытого инцидента на цель (FR-18, S-08).
CREATE UNIQUE INDEX IF NOT EXISTS ux_incidents_one_open
    ON incidents(target_id) WHERE closed_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_events_created
    ON events(created_at);
CREATE INDEX IF NOT EXISTS idx_events_type_created
    ON events(event_type, created_at);
CREATE INDEX IF NOT EXISTS idx_events_target
    ON events(target_id);
CREATE INDEX IF NOT EXISTS idx_sessions_user
    ON sessions(user_id);
CREATE INDEX IF NOT EXISTS idx_sessions_expires
    ON sessions(expires_at);
CREATE INDEX IF NOT EXISTS idx_monitor_intervals_started
    ON monitor_intervals(started_at, ended_at);

-- Версия схемы (используется для будущих обновлений; при первом создании = 1).
PRAGMA user_version = 1;
