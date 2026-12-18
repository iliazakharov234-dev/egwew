# REST API и веб-маршруты

Документ — контракт веб-части (`monitor\web\`) с пользователями, браузером и тестами.
Сервер слушает `http://127.0.0.1:8080` по умолчанию (`server.bind_host`,
`server.port` из `docs\config.md`). Все ответы — UTF-8.

## 1. Общие правила

### 1.1. Формат времени

Все моменты времени в API — строки UTC по ISO 8601 с точностью до секунды:
`YYYY-MM-DDTHH:MM:SSZ` (например `2026-12-17T10:15:30Z`). Интерфейс переводит их
в местное время браузера. Параметры `from`/`to` принимаются строго в этом формате;
иное — 400 `validation_error` с `field` = `"from"` или `"to"`.

### 1.2. Заголовки ответов

На **каждом** ответе (страницы, API, статика, ошибки):

| Заголовок | Значение |
|---|---|
| `Content-Security-Policy` | `default-src 'self'` |
| `X-Content-Type-Options` | `nosniff` |
| `X-Frame-Options` | `DENY` |
| `Referrer-Policy` | `no-referrer` |

Дополнительно:

- API и HTML-страницы: `Cache-Control: no-store`.
- Статические файлы: `Cache-Control: no-cache`.
- `Content-Type`:
  - JSON — `application/json; charset=utf-8`;
  - HTML — `text/html; charset=utf-8`;
  - CSV — `text/csv; charset=utf-8`;
  - статика — по расширению (`.css` → `text/css; charset=utf-8`, `.js` →
    `text/javascript; charset=utf-8`, `.svg` → `image/svg+xml`, `.png` →
    `image/png`, `.ico` → `image/x-icon`).
- Сервер не раскрывает версию Python (`server_version` переопределён).

### 1.3. Формат ошибок

Любая ошибка API — JSON-объект:

```json
{
  "error": {
    "code": "validation_error",
    "message": "Поле interval_s: интервал должен быть не меньше 5 с",
    "field": "interval_s"
  }
}
```

- `code` — машинный код (таблица ниже); `message` — понятный текст на русском;
  `field` — имя поля/параметра (присутствует, если ошибка относится к полю;
  иначе ключ отсутствует или `null`).
- 500: `{"error": {"code": "internal_error", "message": "Внутренняя ошибка сервера"}}`;
  подробности (тип исключения, трассировка) — только в файловом журнале.

| HTTP | `code` | Когда |
|---|---|---|
| 400 | `validation_error` | неверные поля тела, параметры строки запроса, некорректный JSON, период/лимиты |
| 401 | `authentication_required` | нет cookie сессии, сессия не существует или истекла |
| 401 | `invalid_credentials` | неверный логин или пароль при входе (сообщение одинаковое для несуществующего логина и неверного пароля) |
| 403 | `csrf_failed` | отсутствует/неверен токен защиты от подделки запроса |
| 403 | `forbidden` | роль `viewer` пытается выполнить изменение или операцию администратора |
| 404 | `not_found` | нет ресурса (цель, пользователь, адрес) |
| 405 | `method_not_allowed` | известный путь, неподдерживаемый метод (заголовок `Allow`) |
| 409 | `conflict` | имя пользователя занято; удаление последнего администратора |
| 413 | `payload_too_large` | тело запроса больше `server.max_body_bytes` |
| 415 | `unsupported_media_type` | для эндпоинта с JSON-телом не `application/json` |
| 429 | `too_many_attempts` | превышено число неудачных попыток входа (заголовок `Retry-After`) |
| 500 | `internal_error` | непредусмотренная внутренняя ошибка |

Порядок проверок запроса: маршрут/метод (404/405) → аутентификация (401) →
CSRF для изменяющих методов (403) → роль (403) → размер и тип тела (413/415) →
разбор JSON и валидация (400) → поиск объекта (404) → выполнение (409 и др.).
Для `POST /api/auth/login`: CSRF (403) → ограничение попыток (429) → проверка
учётных данных (400/401).

### 1.4. Аутентификация, cookie и сессии

- Cookie сессии: имя **`monitor_session`**, значение — сырой токен сессии
  (`secrets.token_urlsafe(32)`, не менее 32 случайных байт). Атрибуты:
  `Path=/; HttpOnly; SameSite=Strict; Max-Age=<server.session_ttl_s>`.
  Флаг `Secure` не ставится, так как соединение локальное и только HTTP
  (`127.0.0.1`); при доступе по HTTPS-прокси флаг добавляется прокси.
- В БД хранится только SHA-256-хеш токена. Токен не попадает в URL, JSON
  (кроме как в cookie и CSRF-токен) и журнал.
- Сессия проверяется на каждом запросе: `service.get_session(token)`. Нет
  cookie, сессия не найдена или истекла — 401 `authentication_required`.
- При каждом запросе роль берётся из сессии: `admin` — все операции; `viewer` —
  только чтение (GET). Нарушение — 403 `forbidden`.

### 1.5. Защита от подделки межсайтового запроса (CSRF)

Используется синхронизируемый токен сессии + double-submit cookie:

- Cookie **`monitor_csrf`**: `Path=/; HttpOnly; SameSite=Strict` (без `Max-Age`).
- **До входа** (пре-аутентификация): `GET /api/auth/csrf` (или `GET /login`)
  создаёт при отсутствии и устанавливает cookie `monitor_csrf` = 64 hex-символа
  (32 случайных байта) и возвращает токен в JSON `{"csrf_token": "..."}` (на
  странице входа — в `<meta name="csrf-token" content="...">`).
  `POST /api/auth/login` требует заголовок **`X-CSRF-Token`**, значение которого
  совпадает с cookie `monitor_csrf` (сравнение постоянным по времени
  `hmac.compare_digest`). Иначе — 403 `csrf_failed`.
- **После входа**: сервер выдаёт `Session.csrf_token` (64 hex-символа), обновляет
  cookie `monitor_csrf` этим значением и возвращает его в теле ответа входа и в
  `GET /api/auth/session`. Каждый изменяющий запрос (`POST`, `PUT`, `PATCH`,
  `DELETE`) с активной сессией обязан содержать заголовок **`X-CSRF-Token`**,
  равный `session.csrf_token` (и, если cookie `monitor_csrf` прислана, равный
  ей). Нет заголовка, неверное значение или чужая сессия — 403 `csrf_failed`,
  данные не изменяются.
- При выходе cookie `monitor_session` и `monitor_csrf` сбрасываются
  (`Max-Age=0`).
- HTML-формы изменений отправляют данные только через JavaScript (`fetch`) с
  заголовком `X-CSRF-Token`, взятым из `meta name="csrf-token"`; обычные
  HTML-формы без JS сервер не обрабатывает.

### 1.6. Тела запросов и валидация

- Для эндпоинтов с JSON-телом обязателен `Content-Type: application/json`
  (допустимы параметры вида `; charset=utf-8`), иначе 415.
- Тело больше `server.max_body_bytes` (65536 байт) — 413 без чтения остатка.
- Некорректный JSON или не объект верхнего уровня — 400 `validation_error`,
  `field=null`, сообщение «Некорректный JSON в теле запроса».
- Неизвестные поля верхнего уровня в теле игнорируются; неверные типы значений —
  400 с `field` = имя поля. Булево значение не принимается как число/целое.
- Параметры пути: `id` — положительное целое; иное — 404 `not_found`.
- Параметры строки запроса: повторяющиеся/неизвестные параметры игнорируются
  (кроме перечисленных), неверные значения — 400 с `field` = имя параметра.

### 1.7. Общие правила пагинации и периодов

- `limit` — целое 1…`server.history_max_limit` (1000), по умолчанию 100;
  `offset` — целое ≥ 0, по умолчанию 0. Нарушение — 400, `field` = `limit` /
  `offset`.
- Период `from`/`to`: по умолчанию `to` = текущий момент UTC (секунды), `from`
  = `to − 24 ч`; если задан только `from`, `to` = сейчас; если задан только
  `to`, `from` = `to − 24 ч`. Требуется `from <= to`. Длина периода не больше
  `server.max_query_range_days` суток (366), иначе 400 `field="from"`,
  сообщение о максимальном периоде.
- Пагинация в ответах: `{"items": [...], "total": <общее число>, "limit": ...,
  "offset": ...}` (у истории дополнительно `target_id`, `from`, `to`).

---

## 2. JSON-представления объектов

### 2.1. TargetStatus (цель + её текущее состояние)

```json
{
  "id": 1,
  "name": "Демо-стенд",
  "address": "http://127.0.0.1:8081/health",
  "port": 8081,
  "checks": ["tcp", "http"],
  "interval_s": 10.0,
  "timeout_s": 5.0,
  "failure_threshold": 3,
  "recovery_threshold": 2,
  "expected_substring": "OK",
  "forbidden_substring": null,
  "enabled": true,
  "created_at": "2026-12-17T09:00:00Z",
  "updated_at": "2026-12-17T09:00:00Z",
  "state": "UP",
  "open_incident_id": null,
  "last_run_at": "2026-12-17T10:15:30Z",
  "last_run_success": true,
  "last_response_ms": 12.4,
  "last_failure": null,
  "consecutive_successes": 4,
  "consecutive_failures": 0
}
```

- `checks` — в каноническом порядке `dns`, `icmp`, `tcp`, `http`.
- `state` — `UNKNOWN` (прогонов ещё не было), `UP` (открытого инцидента нет),
  `DOWN` (открыт инцидент).
- `last_failure` — `null` или `{"kind": "http", "status": "http_error"}`.
- `last_response_ms` — длительность последнего прогона (`runs.duration_ms`) или
  `null` до первого прогона.
- `open_incident_id`, `last_run_at`, `last_run_success`, `last_failure` — `null`,
  пока данных нет.

### 2.2. Run (прогон)

```json
{
  "run_id": 1001,
  "target_id": 1,
  "started_at": "2026-12-17T10:15:30Z",
  "duration_ms": 15.2,
  "success": true,
  "failure_kind": null,
  "failure_status": null,
  "probes": [
    {
      "kind": "tcp",
      "checked_at": "2026-12-17T10:15:30Z",
      "status": "success",
      "response_time_ms": 1.2,
      "details": "Connect to 127.0.0.1:8081 succeeded",
      "meta": {"peer": "127.0.0.1:8081"}
    },
    {
      "kind": "http",
      "checked_at": "2026-12-17T10:15:30Z",
      "status": "success",
      "response_time_ms": 13.7,
      "details": "HTTP 200, content OK",
      "meta": {"http_status": 200, "url": "http://127.0.0.1:8081/health",
               "content_ok": true, "tls_error": null}
    }
  ]
}
```

`probes` — в каноническом порядке включённых видов проверок. `success` — JSON-
логическое (`true`/`false`).

### 2.3. Incident

```json
{
  "id": 3,
  "target_id": 1,
  "target_name": "Демо-стенд",
  "opened_at": "2026-12-17T10:00:00Z",
  "closed_at": "2026-12-17T10:05:00Z",
  "is_open": false,
  "duration_s": 300.0,
  "reason_kind": "http",
  "reason_status": "http_error",
  "reason_details": "HTTP status 503"
}
```

Для открытого инцидента `closed_at = null`, `is_open = true`, `duration_s = null`.

### 2.4. ResponseTimeStats

```json
{"count": 270, "min_ms": 8.1, "avg_ms": 23.4, "max_ms": 210.0, "p95_ms": 65.2}
```

При `count = 0` остальные поля — `null`.

### 2.5. User

```json
{"id": 1, "username": "admin", "role": "admin", "created_at": "2026-12-17T09:00:00Z"}
```

Хеш и соль пароля в API никогда не возвращаются.

### 2.6. Успешный вход (`LoginResponse`)

```json
{
  "user": {"id": 1, "username": "admin", "role": "admin",
           "created_at": "2026-12-17T09:00:00Z"},
  "csrf_token": "3f0c…64 hex…",
  "expires_at": "2026-12-17T17:00:00Z"
}
```

---

## 3. Аутентификация и сессии (API)

### 3.1. `GET /api/auth/csrf` — получить пре-аутентификационный CSRF-токен

- Доступ: публичный.
- Параметры: нет.
- Ответ 200:

```json
{"csrf_token": "8a1f0c…64 hex…"}
```

- Заголовки: `Set-Cookie: monitor_csrf=<token>; Path=/; HttpOnly; SameSite=Strict`
  (если cookie ещё не было; если была — возвращается значение из cookie).

### 3.2. `POST /api/auth/login` — вход

- Доступ: публичный + CSRF (заголовок `X-CSRF-Token` = cookie `monitor_csrf`).
- Тело:

```json
{"username": "admin", "password": "секрет"}
```

- Проверки: `username` — строка, `password` — строка; иначе 400 (`field`).
- Ответ 200: `LoginResponse` (раздел 2.6) + заголовки:
  - `Set-Cookie: monitor_session=<token>; Path=/; HttpOnly; SameSite=Strict; Max-Age=28800`
  - `Set-Cookie: monitor_csrf=<session.csrf_token>; Path=/; HttpOnly; SameSite=Strict`
- Ошибки:
  - 403 `csrf_failed` — нет/неверен CSRF-токен;
  - 429 `too_many_attempts` — после `server.login_max_attempts` неудачных
    попыток для пары (логин в нижнем регистре, IP клиента) в пределах
    `server.login_window_s`; заголовок `Retry-After: <целые секунды до конца
    окна>`; учётные данные не проверяются;
  - 401 `invalid_credentials`: `{"error": {"code": "invalid_credentials",
    "message": "Неверный логин или пароль"}}` — одинаково для несуществующего
    логина и неверного пароля; счётчик неудач увеличивается;
  - 400 `validation_error` — не строка/нет поля.
- Успешный вход при счётчике ниже порога сбрасывает счётчик для этой пары.
- Пример 401:

```json
{"error": {"code": "invalid_credentials", "message": "Неверный логин или пароль"}}
```

### 3.3. `POST /api/auth/logout` — выход

- Доступ: любая роль + CSRF.
- Тело: пустое или `{}`.
- Действие: `service.logout(token)` делает токен недействительным на сервере;
  cookie сбрасываются (`Set-Cookie: monitor_session=; Path=/; HttpOnly;
  SameSite=Strict; Max-Age=0`, аналогично `monitor_csrf`).
- Ответ 200: `{"status": "ok"}`.
- Ошибки: 401 `authentication_required`; 403 `csrf_failed`.
- После выхода повторный запрос с тем же cookie сессии — 401.

### 3.4. `GET /api/auth/session` — текущая сессия

- Доступ: любая роль (нужна активная сессия).
- Ответ 200:

```json
{
  "user": {"id": 1, "username": "admin", "role": "admin",
           "created_at": "2026-12-17T09:00:00Z"},
  "csrf_token": "3f0c…64 hex…",
  "expires_at": "2026-12-17T17:00:00Z"
}
```

- Ошибки: 401 `authentication_required`.

---

## 4. Цели мониторинга

### 4.1. `GET /api/targets` — список целей с состояниями

- Доступ: любая роль.
- Параметры строки запроса:
  - `include_disabled` = `true` (по умолчанию) | `false`; иное — 400
    `field="include_disabled"`.
- Ответ 200:

```json
{
  "items": [ { …TargetStatus… }, { …TargetStatus… } ],
  "total": 2
}
```

Сортировка: по возрастанию `id`. Отключённые цели при `include_disabled=true`
присутствуют с `enabled=false` и сохранённым состоянием (FR-05).

### 4.2. `POST /api/targets` — создать цель

- Доступ: `admin` + CSRF.
- Тело (`TargetInput`; обязательны `name` и `address`):

```json
{
  "name": "Демо-стенд",
  "address": "http://127.0.0.1:8081/health",
  "port": 8081,
  "checks": ["tcp", "http"],
  "interval_s": 10.0,
  "timeout_s": 5.0,
  "failure_threshold": 3,
  "recovery_threshold": 2,
  "expected_substring": "OK",
  "forbidden_substring": null,
  "enabled": true
}
```

Поля и значения по умолчанию при отсутствии в теле:

| Поле | Тип | По умолчанию | Правила (иначе 400, `field` = имя поля) |
|---|---|---|---|
| `name` | строка | — (обязательно) | после `strip()` 1–100 символов, без управляющих |
| `address` | строка | — (обязательно) | 1–255; URL только `http`/`https` с хостом, без логина/пароля; если порт в URL указан явно — равен `port`; иначе корректный IPv4/IPv6/домен (метки 1–63 `[A-Za-z0-9-]`, не с `-` по краям, ≤ 253) |
| `port` | целое | `80` | 1–65535 |
| `checks` | массив строк | `["http"]` | непустой, без повторов, значения `dns`,`icmp`,`tcp`,`http`; ответ — в каноническом порядке |
| `interval_s` | число | `monitoring.default_interval_s` (30) | ≥ `monitoring.min_interval_s` (5 в рабочей конфигурации) и ≤ 86400 |
| `timeout_s` | число | `monitoring.default_timeout_s` (5) | > 0 и ≤ 300 |
| `failure_threshold` | целое (N) | `3` | 1–100 |
| `recovery_threshold` | целое (M) | `2` | 1–100 |
| `expected_substring` | строка \| null | `null` | непустая строка 1–256 или `null` |
| `forbidden_substring` | строка \| null | `null` | непустая строка 1–256 или `null` |
| `enabled` | логическое | `true` | `true`/`false` |

- Ответ 201: `TargetStatus` (новая цель; `state = "UNKNOWN"`, `last_run_at = null`
  и т. д.), заголовок `Location: /api/targets/{id}`.
- Ошибки: 400 `validation_error` (пример ниже), 401, 403 (`forbidden` или
  `csrf_failed`).
- Пример неверного ввода (интервал меньше минимального):

```json
{"error": {"code": "validation_error",
           "message": "Поле interval_s: интервал должен быть не меньше 5 с",
           "field": "interval_s"}}
```

- Пример неверных видов проверки:

```json
{"error": {"code": "validation_error",
           "message": "Поле checks: допустимые виды проверок: dns, icmp, tcp, http",
           "field": "checks"}}
```

### 4.3. `GET /api/targets/{id}` — цель по идентификатору

- Доступ: любая роль.
- Ответ 200: `TargetStatus`.
- Ошибки: 404 `not_found`; 401.

### 4.4. `PUT /api/targets/{id}` — изменить цель

- Доступ: `admin` + CSRF.
- Тело: то же, что `POST /api/targets` (полная замена полей — `TargetInput`).
- Ответ 200: обновлённый `TargetStatus` (состояние, история и счётчики
  сохраняются).
- Ошибки: 400, 401, 403, 404.

### 4.5. `DELETE /api/targets/{id}` — удалить цель

- Доступ: `admin` + CSRF.
- Ответ 204, тело пустое. Связанные прогоны, проверки, сводки и инциденты
  удаляются.
- Ошибки: 401, 403, 404.

### 4.6. `POST /api/targets/{id}/enable` и `POST /api/targets/{id}/disable`

- Доступ: `admin` + CSRF.
- Тело: пустое или `{}`.
- Ответ 200: `TargetStatus` с `enabled = true` / `false`. Повторный вызов
  идемпотентен (возвращает 200, состояние не ломается). Отключение
  останавливает проверки по расписанию, но сохраняет цель, историю и состояние.
- Ошибки: 401, 403, 404.

---

## 5. История, показатели, график, экспорт

Все эндпоинты раздела — доступ «любая роль» и требуют активной сессии (401 без
неё); неизвестная цель — 404 `not_found`; ошибки параметров — 400
`validation_error` с `field`.

### 5.1. `GET /api/targets/{id}/history` — история прогонов

- Параметры: `from`, `to` (раздел 1.7); `limit` (по умолчанию 100, 1–1000);
  `offset` (по умолчанию 0).
- Сортировка: `started_at` по возрастанию, затем `run_id`.
- Ответ 200:

```json
{
  "target_id": 1,
  "from": "2026-12-16T10:15:30Z",
  "to": "2026-12-17T10:15:30Z",
  "total": 2880,
  "limit": 100,
  "offset": 0,
  "items": [ { …Run… } ]
}
```

- Пример запроса: `GET /api/targets/1/history?from=2026-12-16T10:15:30Z&to=2026-12-17T10:15:30Z&limit=100&offset=0`.

### 5.2. `GET /api/targets/{id}/availability` — показатели за период

- Параметры: `from`, `to` (раздел 1.7); `kind` — необязательный, один из
  `dns`, `icmp`, `tcp`, `http`; иное — 400 `field="kind"`.
- Ответ 200:

```json
{
  "target_id": 1,
  "from": "2026-12-16T10:15:30Z",
  "to": "2026-12-17T10:15:30Z",
  "total_runs": 280,
  "successful_runs": 270,
  "failed_runs": 10,
  "availability_pct": 96.43,
  "no_data": false,
  "no_data_intervals": [
    {"from": "2026-12-16T22:00:00Z", "to": "2026-12-16T22:30:00Z"}
  ],
  "kind_used": "http",
  "response_time": {"count": 270, "min_ms": 8.1, "avg_ms": 23.4,
                    "max_ms": 210.0, "p95_ms": 65.2},
  "by_kind": {
    "run":   {"count": 270, "min_ms": 12.0, "avg_ms": 30.1, "max_ms": 220.0, "p95_ms": 70.0},
    "dns":   {"count": 0, "min_ms": null, "avg_ms": null, "max_ms": null, "p95_ms": null},
    "icmp":  {"count": 0, "min_ms": null, "avg_ms": null, "max_ms": null, "p95_ms": null},
    "tcp":   {"count": 270, "min_ms": 0.5, "avg_ms": 1.1, "max_ms": 12.0, "p95_ms": 2.4},
    "http":  {"count": 270, "min_ms": 8.1, "avg_ms": 23.4, "max_ms": 210.0, "p95_ms": 65.2}
  },
  "slo_target_pct": 99.0,
  "meets_slo": false
}
```

Правила:

- `total_runs` = T (выполненные прогоны за период с учётом сводок/сырых данных),
  `successful_runs` = S, `availability_pct = round(S / T × 100, 2)`; при `T = 0`
  — `null`, `no_data = true`.
- `no_data_intervals` — интервалы внутри `[from, to]`, когда монитор не работал
  (разность периода и объединения `monitor_intervals`); они исключены из T
  (FR-27). При `T = 0` интерфейс показывает «нет данных».
- `response_time` = `by_kind[kind_used]`; если `kind` не задан, `kind_used` =
  `http`, если он включён у цели, иначе первый включённый вид в порядке
  `dns, icmp, tcp, http`. `by_kind` всегда содержит все пять ключей.
- Статистика времени ответа — по успешным проверкам/прогонам (раздел 4
  `architecture.md`); p95 — метод ближайшего ранга: элемент № `ceil(0.95 × n)`
  отсортированного ряда.
- `meets_slo = availability_pct is not None and availability_pct >= slo_target_pct`.

### 5.3. `GET /api/targets/{id}/chart` — временной ряд для графика

- Параметры: `from`, `to` (раздел 1.7); `points` — целое 10–2000, по умолчанию
  `reporting.chart_max_points` (240); иное — 400 `field="points"`.
- Ответ 200:

```json
{
  "target_id": 1,
  "from": "2026-11-17T10:15:30Z",
  "to": "2026-12-17T10:15:30Z",
  "bucket_s": 21600,
  "points": [
    {"t": "2026-11-17T00:00:00Z", "total_runs": 720, "failed_runs": 0,
     "avg_ms": 14.2, "min_ms": 8.0, "max_ms": 40.0, "p95_ms": 22.0}
  ]
}
```

- `t` — начало корзины UTC; корзины выровнены по UTC; размер `bucket_s`
  выбирается по `architecture.md` (раздел 4.1) из ряда 60, 300, 900, 1800,
  3600, 7200, 21600, 43200, 86400, 604800 с. Пустые корзины присутствуют с
  `total_runs = 0` и `null` в статистике.

### 5.4. `GET /api/targets/{id}/history.csv` — экспорт истории в CSV

- Параметры: `from`, `to` (раздел 1.7; по умолчанию за сутки).
- Ответ 200: тело `text/csv; charset=utf-8`, без BOM, переводы строк `\n`,
  заголовки:

  - `Content-Type: text/csv; charset=utf-8`
  - `Content-Disposition: attachment; filename="target_{id}_history.csv"`
  - `Cache-Control: no-store`

- Одна строка на прогон (не на проверку), сортировка `started_at ASC, id ASC`.
- Заголовок CSV:

```csv
run_id,target_id,started_at,duration_ms,success,failure_kind,failure_status,dns_status,icmp_status,tcp_status,http_status
```

- Пример строк:

```csv
1001,1,2026-12-17T10:15:30Z,15.2,1,,,,,success,success
1002,1,2026-12-17T10:16:00Z,5.01,0,http,http_error,,,timeout,http_error
```

- Поля с запятой, кавычкой или переводом строки заключаются в двойные кавычки,
  внутренние кавычки удваиваются (`csv.QUOTE_MINIMAL`). `success` — `1`/`0`;
  `dns_status`/`icmp_status`/`tcp_status`/`http_status` — статус проверки в
  прогоне или пусто, если вид не выполнялся. Ошибки: 400, 401, 404.

---

## 6. Инциденты

### 6.1. `GET /api/incidents` — журнал инцидентов

- Доступ: любая роль.
- Параметры строки запроса (все необязательные):
  - `target_id` — целое > 0; фильтр по цели (несуществующая цель даёт пустой
    список);
  - `status` — `all` (по умолчанию) | `open` | `closed`; иное — 400
    `field="status"`;
  - `from`, `to` — период (UTC ISO); инцидент входит в выборку, если
    `opened_at <= to` и (`closed_at IS NULL` или `closed_at >= from`);
  - `limit` — 1–1000, по умолчанию 100; `offset` — ≥ 0.
- Сортировка: `opened_at` по убыванию, затем `id` по убыванию.
- Ответ 200:

```json
{
  "items": [
    {
      "id": 3, "target_id": 1, "target_name": "Демо-стенд",
      "opened_at": "2026-12-17T10:00:00Z",
      "closed_at": "2026-12-17T10:05:00Z",
      "is_open": false, "duration_s": 300.0,
      "reason_kind": "http", "reason_status": "http_error",
      "reason_details": "HTTP status 503"
    }
  ],
  "total": 1,
  "limit": 100,
  "offset": 0
}
```

- Пример: `GET /api/incidents?target_id=1&status=open&from=2026-12-17T00:00:00Z&to=2026-12-17T23:59:59Z&limit=50&offset=0`.
- Ошибки: 400 (неверные `target_id`/`status`/`from`/`to`/`limit`/`offset`), 401.

---

## 7. Управление пользователями (только администратор)

Все эндпоинты раздела требуют роль `admin` (иначе 403 `forbidden`; без сессии
401); изменяющие — также CSRF.

### 7.1. `GET /api/users` — список пользователей

Ответ 200:

```json
{
  "items": [
    {"id": 1, "username": "admin", "role": "admin", "created_at": "2026-12-17T09:00:00Z"},
    {"id": 2, "username": "viewer", "role": "viewer", "created_at": "2026-12-17T09:10:00Z"}
  ],
  "total": 2
}
```

### 7.2. `POST /api/users` — создать пользователя

- Тело:

```json
{"username": "viewer", "password": "пароль-не-короче-8", "role": "viewer"}
```

- Правила: `username` — 3–32 символа `[A-Za-z0-9_.-]`; `password` — строка
  8–128 символов; `role` — `admin` или `viewer`. Нарушение — 400 `field`.
- Ответ 201: `User` без пароля и хеша; заголовок `Location: /api/users/{id}`.
- Ошибки: 400, 401, 403, 409 `conflict` — имя занято (без учёта регистра):
  `{"error": {"code": "conflict", "message": "Пользователь с таким именем уже существует"}}`.

### 7.3. `POST /api/users/{id}/password` — сменить пароль

- Тело: `{"new_password": "новый-пароль"}` (8–128 символов; иначе 400
  `field="new_password"`).
- Ответ 200: `{"status": "ok"}`; все сессии пользователя аннулируются.
- Ошибки: 400, 401, 403, 404.

### 7.4. `DELETE /api/users/{id}` — удалить пользователя

- Ответ 204, тело пустое; сессии пользователя удаляются.
- Ошибки: 401, 403, 404; 409 `conflict` — попытка удалить последнего
  администратора: `{"error": {"code": "conflict", "message": "Нельзя удалить последнего администратора"}}`.

---

## 8. Сводная таблица REST API

| Метод | Путь | Доступ | CSRF | Успех | Назначение |
|---|---|---|---|---|---|
| GET | `/api/auth/csrf` | публичный | — | 200 | пре-аутентификационный CSRF-токен |
| POST | `/api/auth/login` | публичный | да (cookie) | 200 | вход, установка cookie сессии |
| POST | `/api/auth/logout` | любая роль | да | 200 | выход, аннулирование сессии |
| GET | `/api/auth/session` | любая роль | — | 200 | текущий пользователь и CSRF-токен |
| GET | `/api/targets` | любая роль | — | 200 | список целей с состояниями |
| POST | `/api/targets` | admin | да | 201 | создание цели |
| GET | `/api/targets/{id}` | любая роль | — | 200 | цель по id |
| PUT | `/api/targets/{id}` | admin | да | 200 | изменение цели |
| DELETE | `/api/targets/{id}` | admin | да | 204 | удаление цели |
| POST | `/api/targets/{id}/enable` | admin | да | 200 | включить цель |
| POST | `/api/targets/{id}/disable` | admin | да | 200 | отключить цель |
| GET | `/api/targets/{id}/history` | любая роль | — | 200 | история прогонов (пагинация) |
| GET | `/api/targets/{id}/availability` | любая роль | — | 200 | доступность и статистика |
| GET | `/api/targets/{id}/chart` | любая роль | — | 200 | временной ряд для графика |
| GET | `/api/targets/{id}/history.csv` | любая роль | — | 200 | экспорт истории CSV |
| GET | `/api/incidents` | любая роль | — | 200 | журнал инцидентов (фильтры) |
| GET | `/api/users` | admin | — | 200 | список пользователей |
| POST | `/api/users` | admin | да | 201 | создание пользователя |
| POST | `/api/users/{id}/password` | admin | да | 200 | смена пароля |
| DELETE | `/api/users/{id}` | admin | да | 204 | удаление пользователя |

Неизвестный путь `/api/...` — 404 JSON `not_found`; известный путь с другим
методом (например `PATCH`) — 405 JSON `method_not_allowed` и заголовок `Allow`
со списком допустимых методов.

---

## 9. Веб-маршруты (HTML и статика)

HTML-страницы — оболочки на русском языке (UTF-8). Без активной сессии защищённые
страницы возвращают **401** с HTML-страницей «Требуется вход» и ссылкой на
`/login` (NFR-16); наблюдателю страницы администратора (`/targets/new`,
`/targets/{id}/edit`, `/users`) возвращают **403** с HTML-страницей
«Недостаточно прав»; несуществующая цель — **404** HTML. На каждой странице
заголовки безопасности из раздела 1.2.

| Метод | Путь | Доступ | Ответ | Содержимое |
|---|---|---|---|---|
| GET | `/` | публичный | 302 | `Location: /summary` при активной сессии, иначе `/login` |
| GET | `/login` | публичный | 200 | страница входа: поля «Логин», «Пароль», кнопка «Войти»; при активной сессии — 302 на `/summary`; в `meta` — пре-аутентификационный CSRF-токен |
| GET | `/summary` | любая роль | 200 | сводка всех целей: имя (ссылка на цель), адрес, состояние, время последней проверки, время ответа; кнопка «Добавить цель» только у администратора |
| GET | `/targets/{id}` | любая роль | 200 / 404 | страница цели: график времени ответа (SVG), доступность за 24 ч / 7 / 30 суток, статистика времени ответа, последние прогоны, история инцидентов; администратору — кнопки «Изменить», «Отключить/Включить», «Удалить», «Экспорт CSV» |
| GET | `/targets/new` | admin | 200 / 403 | форма создания цели |
| GET | `/targets/{id}/edit` | admin | 200 / 403 / 404 | форма редактирования цели |
| GET | `/incidents` | любая роль | 200 | журнал инцидентов: фильтры «Цель», «Состояние» (все/открытые/закрытые), «С»/«По» (местное время), таблица инцидентов с длительностью закрытых |
| GET | `/users` | admin | 200 / 403 | управление пользователями: список, создание, смена пароля, удаление |
| GET/HEAD | `/static/{path}` | публичный | 200 / 404 / 405 | статические файлы только из `monitor\web\static\`; пути с `..` (в том числе percent-encoded `%2e%2e`, `%2f`, `%5c`), обратными слэшами, нулевыми байтами, запрос каталога и файлы с неразрешённым расширением — 404; только расширения `.css`, `.js`, `.svg`, `.png`, `.ico` |
| — | любой другой путь | — | 404 | HTML-страница «Страница не найдена» |

Навигация: вход → сводка (`/summary`) → страница цели (`/targets/{id}`) →
форма (`/targets/{id}/edit` или `/targets/new`); из шапки доступны «Сводка»,
«Инциденты», «Пользователи» (только администратор), имя пользователя и кнопка
«Выйти» (отправляет `POST /api/auth/logout` с CSRF-заголовком).

Правила интерфейса (обязательны для `monitor\web\`):

- Данные страниц загружаются JavaScript из API (разделы 3–7) после загрузки
  оболочки; пользовательские строки вставляются в DOM только как текст
  (`textContent`), без `innerHTML`; в HTML нет встроенных `<script>` и
  обработчиков `onclick`/`onchange` и inline-стилей (CSP `default-src 'self'`).
- Автообновление страниц `/summary`, `/targets/{id}`, `/incidents` — каждые
  5 секунд (единая константа `REFRESH_INTERVAL_MS = 5000`); при скрытой вкладке
  (`document.hidden`) опрос приостанавливается, при возврате — обновление сразу.
- Состояния экранов: «загрузка» (заглушка/скелет), «нет данных» (цель без
  прогонов `UNKNOWN`, `availability_pct=null`), «пустой список» (нет целей или
  инцидентов), «ошибка» (сообщение сервера или сети), «недостаточно прав»
  (403). При недоступности сервера показывается баннер «Нет связи с сервером.
  Повторная попытка…», последние полученные данные остаются на экране с
  пометкой об устаревании, опрос продолжается с тем же интервалом. При 401 —
  переход на `/login`.
- Время отображается в местном часовом поясе браузера; подписи, состояния
  («Доступна», «Недоступна», «Нет данных») и сообщения — на русском языке.
- Форма цели: поля имени, адреса, порта, видов проверок (флажки DNS, ICMP, TCP,
  HTTP(S)), интервала, таймаута, порогов N и M, ожидаемой и запрещённой
  подстрок, включённости; проверка в браузере до отправки и вывод ошибки сервера
  рядом с соответствующим полем (`error.field`). Наблюдателю кнопки изменения
  не показываются.
- График времени ответа строится скриптом `charts.js` как SVG по ответу
  `/api/targets/{id}/chart` (точки `avg_ms`, `p95_ms`, `max_ms`); при отсутствии
  данных — подпись «Нет данных».
