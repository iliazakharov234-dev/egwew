# Веб-часть: заметка для писателя и разработчиков

Документ описывает состав `monitor\web\`, принятые решения, фрагменты кода для
технологического раздела записки и порядок запуска/проверки. Контракты —
`docs\api.md`, `docs\architecture.md` (разделы 1, 5.3, 6–8, 12, 14),
`docs\config.md`.

## 1. Состав модулей

| Файл | Назначение |
|---|---|
| `monitor\web\__init__.py` | отметка пакета; не импортирует ядро |
| `monitor\web\compat.py` | импорт `TargetInput` из `monitor.models` (с минимальным совместимым запасным вариантом, если модуль ядра ещё не создан) и определение вида исключения ядра по имени класса |
| `monitor\web\router.py` | `Router` — таблица «метод + шаблон пути -> обработчик», `Response`, `ApiError`, `PageError`, `PathNotFound`, `MethodNotAllowed` |
| `monitor\web\auth.py` | cookie `monitor_session`/`monitor_csrf`, проверка сессии и CSRF (`hmac.compare_digest`), `LoginAttemptLimiter`, заголовки безопасности, формирование/сброс cookie |
| `monitor\web\api.py` | все 20 методов REST API из `api.md`: сериализация объектов, валидация полей цели, пагинация, периоды, CSV, пользователи |
| `monitor\web\pages.py` | HTML-оболочки `/login`, `/summary`, `/targets/{id}`, `/targets/new`, `/targets/{id}/edit`, `/incidents`, `/users`, `/`, HTML-страницы ошибок 401/403/404/405/500 |
| `monitor\web\server.py` | `WebServer` на `ThreadingHTTPServer` (127.0.0.1, порт из настроек), раздача статики, единые заголовки ответа, `launch_web_server()` с ленивым вызовом `monitor.config.configure_logging` |
| `monitor\web\static\style.css` | оформление без внешних ресурсов и шрифтов |
| `monitor\web\static\api.js` | обёртка `fetch` с `X-CSRF-Token`, разбор JSON-ошибок, форматирование местного времени через `Intl.DateTimeFormat('ru-RU', …)` |
| `monitor\web\static\charts.js` | построение SVG-графика времени ответа (`avg_ms`, `p95_ms`, `max_ms`), подпись «Нет данных» |
| `monitor\web\static\pages.js` | загрузка данных страниц через API, состояния экранов, формы, фильтры, автообновление `REFRESH_INTERVAL_MS = 5000` с паузой при `document.hidden` |

Веб-часть не импортирует внутренние модули ядра: только `monitor.models`
(типы/исключения, фактически `TargetInput`) и лениво `monitor.config.configure_logging`
в функции запуска. Все сетевые проверки идут через переданный фасад
`MonitorService` (в тестах — `tests\fakes.py`).

## 2. Как устроены страницы и статика

* Сервер отдаёт только HTML-оболочки. Пользовательские данные (цели, история,
  инциденты, пользователи) в разметку не встраиваются — их загружает `pages.js`
  запросами к REST API. В HTML есть только экранированное имя пользователя,
  `meta name="csrf-token"`, числовой `data-target-id` и статическая разметка.
* Весь JavaScript и CSS — внешние файлы из `monitor\web\static\`; в HTML нет
  встроенных `<script>`, `<style>`, атрибутов `style` и обработчиков `onclick` и
  т. п. Это соответствует CSP `default-src 'self'`.
* Все пользовательские строки попадают в DOM только через `textContent` /
  `document.createTextNode` (в `pages.js` нет присваивания `innerHTML`).
* Страницы `/summary`, `/targets/{id}`, `/incidents` опрашивают API каждые
  `REFRESH_INTERVAL_MS = 5000` мс; при `document.hidden` таймер снимается, при
  возврате вкладки данные обновляются сразу. При сетевой ошибке показывается
  баннер «Нет связи с сервером. Повторная попытка…», последние данные остаются с
  пометкой «Данные устарели…», опрос продолжается. При 401 `api.js` переходит
  на `/login`, при 403 показывается состояние «Недостаточно прав».
* Формы (`/login`, `/targets/new`, `/targets/{id}/edit`, создание пользователя,
  смена пароля) проверяют поля в браузере до отправки и показывают ошибку
  сервера (`error.field`) рядом с соответствующим полем (`[data-error-for]`).
* Наблюдатель не видит кнопок изменения: сервер не включает их в оболочку для
  роли `viewer`, дополнительно `pages.js` скрывает элементы `[data-admin-only]`
  по роли из `/api/auth/session`.
* Статика отдаётся только из `monitor\web\static\` с белым списком расширений
  (`.css`, `.js`, `.svg`, `.png`, `.ico`); пути с `%`, `\`, `:`, `..`, скрытыми
  сегментами, запрос каталога и неразрешённые расширения дают 404.
* В каждом ответе (API, страницы, статика, ошибки) сервер добавляет
  `Content-Security-Policy: default-src 'self'`, `X-Content-Type-Options: nosniff`,
  `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`; для API/страниц —
  `Cache-Control: no-store`, для статики — `no-cache`. Заголовок `Server` —
  `MonitorWeb` (версия Python не раскрывается).

## 3. Как запустить сервер

Штатный запуск — через CLI ядра (он создаёт `MonitorService`, `WebServer` и
вызывает `service.start()/web.start()`):

```powershell
cd D:\УЧёба\Сети\Курсовая\project
D:\Programs\Python\python.exe -m monitor init
D:\Programs\Python\python.exe -m monitor run
```

Адрес по умолчанию — `http://127.0.0.1:8080` (порт и адрес берутся из
`server.bind_host`, `server.port` конфигурации). Для запуска из своего кода:

```python
from monitor.web.server import launch_web_server
server = launch_web_server(service, config)      # настраивает журнал и стартует поток
print(server.base_url)
# ... работа ...
server.stop()
```

`WebServer(service, config, host=None, port=None)` при `port=0` выбирает
свободный порт (используется в тестах). `launch_web_server` лениво импортирует
`monitor.config.configure_logging(config)`, чтобы не создавать циклических
зависимостей и не дублировать настройку журнала ядром.

## 4. Тесты

```powershell
cd D:\УЧёба\Сети\Курсовая\project
D:\Programs\Python\python.exe -m unittest discover -s tests -p "test_web_*.py" -v
```

* `tests\fakes.py` — `FakeService` с данными в памяти: 3 цели (`UP`, `DOWN`,
  `UNKNOWN`), 30 прогонов за сутки у цели 1, 3 неудачных прогона у цели 2,
  открытый и закрытый инциденты, администратор и наблюдатель, все методы фасада
  `MonitorService` из `architecture.md`.
* `tests\test_web_base.py` — общая основа: поднимает настоящий `WebServer` на
  `127.0.0.1:0` и выполняет запросы через `http.client`; сеть наружу не нужна.
* `tests\test_web_server.py` — маршрутизация, 404/405/413/415/500, заголовки
  безопасности, `Server`, журнал 500.
* `tests\test_web_auth.py` — CSRF до и после входа, cookie, одинаковый 401,
  выход, роли, ограничение попыток (429 и `Retry-After`), окно лимита.
* `tests\test_web_api.py` — все эндпоинты целей, истории (пагинация, периоды),
  доступности, графика, CSV (включая кавычки/запятые), инцидентов,
  пользователей; роли; SQL-подобные строки сохраняются буквально.
* `tests\test_web_pages.py` — 401/403/404 HTML, оболочки, экранирование имени,
  скрытие кнопок у наблюдателя, отсутствие inline-кода и внешних адресов.
* `tests\test_web_static.py` — типы статики, обход пути (включая `%2e%2e`,
  `%2f`, `%5c`), `HEAD`, константа обновления, тексты состояний, SVG.

Прогон: **84 теста, OK, около 11 с** (без обращений во внешнюю сеть).

## 5. Фрагменты кода для технологического раздела

### 5.1. Маршрутизация по шаблонам (router.py)

Шаблоны компилируются в регулярные выражения с именованными группами; путь
сопоставляется независимо от метода, чтобы отличить неизвестный адрес (404) от
неподдерживаемого метода известного адреса (405 с `Allow`).

```python
class Router:
    def add(self, method: str, template: str, handler: Callable[..., Response]) -> None:
        pattern, names = self._compile_template(template)
        params_count = len(inspect.signature(handler).parameters)
        if params_count == 1:
            adapted: Callable[..., Response] = lambda ctx, _params, _h=handler: _h(ctx)
        else:
            adapted = handler
        self._routes.append((method.upper(), re.compile("^" + pattern + "$"), adapted, names))

    def resolve(self, method: str, path: str):
        matched = [(m, match, handler, names)
                   for m, regex, handler, names in self._routes
                   if (match := regex.match(path)) is not None]
        if not matched:
            raise PathNotFound(path)
        allowed = list(dict.fromkeys(m for m, *_ in matched))
        for route_method, match, handler, names in matched:
            if route_method == method.upper():
                return handler, {name: match.group(name) for name in names}
        raise MethodNotAllowed(allowed)
```

### 5.2. Порядок проверок изменяющего запроса (api.py)

Обработчик создания цели повторяет порядок из `api.md` 1.3: сессия (401) →
CSRF (403) → роль (403) → тело/JSON/валидация (413/415/400) → выполнение.

```python
def api_target_create(ctx: Any) -> Response:
    session, _token = auth.require_api_session(ctx)
    auth.require_csrf(ctx, session)
    auth.require_admin(session)
    payload = read_json_object(ctx)
    data = validate_target_input(payload, ctx.config)
    created = call_service(ctx.service.create_target, data)
    status = call_service(ctx.service.get_status, created.id)
    return json_response(
        201,
        target_status_to_json(status),
        headers=[("Location", f"/api/targets/{created.id}")],
    )
```

### 5.3. Единая схема ошибок и перевод исключений ядра (api.py)

`ApiError` превращается в `{"error": {"code", "message", "field?"}}`, а
исключения фасада (`ValidationError`, `NotFoundError`, `AuthenticationError`,
`ConflictError`) переводятся в соответствующие HTTP-коды; непредусмотренное
исключение обрабатывается в `server.py` как 500 с общим текстом.

```python
def error_payload(code: str, message: str, field: str | None = None) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if field is not None:
        error["field"] = field
    return {"error": error}

def call_service(fn: Any, *args: Any, conflict_message: str | None = None,
                 not_found_message: str | None = None, **kwargs: Any) -> Any:
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        kind = service_error_kind(exc)
        if kind == "ValidationError":
            field = getattr(exc, "field", None)
            message = getattr(exc, "message", None) or str(exc) or "Некорректные данные"
            if field and not str(message).startswith("Поле "):
                message = f"Поле {field}: {message}"
            raise ApiError(400, "validation_error", str(message), field=field) from exc
        if kind == "NotFoundError":
            raise ApiError(404, "not_found", not_found_message or "Ресурс не найден") from exc
        if kind == "AuthenticationError":
            raise ApiError(401, "invalid_credentials", "Неверный логин или пароль") from exc
        if kind == "ConflictError":
            raise ApiError(409, "conflict", conflict_message or "Конфликт данных") from exc
        raise
```

### 5.4. Cookie, CSRF и сравнение постоянным по времени (auth.py)

После входа токен сессии кладётся в `monitor_session` с `HttpOnly`,
`SameSite=Strict` и `Max-Age=server.session_ttl_s`, а CSRF-токен сессии — в
`monitor_csrf`. Изменяющий запрос обязан прислать `X-CSRF-Token`, равный
`session.csrf_token`; если cookie `monitor_csrf` прислана, она тоже должна
совпадать.

```python
def constant_time_equals(first: str | None, second: str | None) -> bool:
    if first is None or second is None:
        return False
    return hmac.compare_digest(
        first.encode("utf-8", "surrogateescape"),
        second.encode("utf-8", "surrogateescape"),
    )

def require_csrf(ctx: Any, session: Any) -> None:
    header_value = ctx.header(CSRF_HEADER)
    expected = getattr(session, "csrf_token", None)
    if not constant_time_equals(header_value, expected):
        raise ApiError(403, "csrf_failed", "Неверный или отсутствующий CSRF-токен")
    cookie_value = get_cookies(ctx).get(CSRF_COOKIE)
    if cookie_value is not None and not constant_time_equals(cookie_value, expected):
        raise ApiError(403, "csrf_failed", "Неверный или отсутствующий CSRF-токен")

def session_cookie_header(token: str, max_age: int) -> str:
    return (f"monitor_session={token}; Path=/; HttpOnly; SameSite=Strict; "
            f"Max-Age={int(max_age)}")
```

До входа `GET /api/auth/csrf` (или `GET /login`) выдаёт 64 hex-символа в
cookie `monitor_csrf` и в `meta name="csrf-token"`; `POST /api/auth/login`
сверяет заголовок `X-CSRF-Token` с этой cookie.

### 5.5. Ограничение попыток входа (auth.py)

Счётчик хранится в памяти процесса по ключу `(логин в нижнем регистре, IP)`.
При достижении `server.login_max_attempts` за окно `server.login_window_s`
попытка отклоняется с 429 и `Retry-After` (целые секунды до освобождения
самой старой неудачи); успешный вход сбрасывает счётчик пары.

```python
class LoginAttemptLimiter:
    def __init__(self, max_attempts: int, window_s: float, *, now_fn=None) -> None:
        self.max_attempts = max(1, int(max_attempts))
        self.window_s = max(0.001, float(window_s))
        self._now = now_fn or time.monotonic
        self._lock = threading.Lock()
        self._failures: dict[tuple[str, str], list[float]] = {}

    def retry_after(self, key: tuple[str, str]) -> int | None:
        with self._lock:
            now = self._now()
            fresh = self._prune(key, now)
            if len(fresh) < self.max_attempts:
                return None
            remaining = min(fresh) + self.window_s - now
            return max(1, int(math.ceil(remaining)))

    def record_failure(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._failures.setdefault(key, []).append(self._now())

    def reset(self, key: tuple[str, str]) -> None:
        with self._lock:
            self._failures.pop(key, None)
```

### 5.6. Проверка ввода цели (api.py)

Веб-часть проверяет типы и диапазоны до вызова сервиса, чтобы вернуть 400 с
именем поля (сервис ядра выполняет ту же проверку как авторитетную). Булево
значение не считается числом; `interval_s` сравнивается с
`monitoring.min_interval_s`.

```python
def validate_target_input(payload: dict[str, Any], config: Any) -> Any:
    min_interval = float(getattr(config.monitoring, "min_interval_s", 5.0))
    interval_raw = payload.get("interval_s", getattr(config.monitoring, "default_interval_s", 30.0))
    if not _is_number(interval_raw):
        raise _validation_error("interval_s", "интервал должен быть числом")
    interval_s = float(interval_raw)
    if interval_s < min_interval:
        raise _validation_error(
            "interval_s", f"интервал должен быть не меньше {_fmt_number(min_interval)} с"
        )
    checks_raw = payload.get("checks", ["http"])
    if not isinstance(checks_raw, list) or any(not isinstance(x, str) for x in checks_raw):
        raise _validation_error("checks", "допустимые виды проверок: dns, icmp, tcp, http")
    if not checks_raw or len(set(checks_raw)) != len(checks_raw):
        raise _validation_error("checks", "нужен хотя бы один вид проверки без повторов")
    if any(x not in CANONICAL_KINDS for x in checks_raw):
        raise _validation_error("checks", "допустимые виды проверок: dns, icmp, tcp, http")
    checks = tuple(kind for kind in CANONICAL_KINDS if kind in checks_raw)
    return TargetInput(
        name=_validate_name(payload.get("name")),
        address=_validate_address(payload.get("address"), int(payload.get("port", 80))),
        port=int(payload.get("port", 80)), checks=checks, interval_s=interval_s, ...
    )
```

Ошибка выглядит так: `{"error": {"code": "validation_error", "message":
"Поле interval_s: интервал должен быть не меньше 5 с", "field": "interval_s"}}`.

### 5.7. Защита статики от обхода пути (server.py)

Путь проверяется до обращения к файловой системе: запрещены percent-кодирование,
обратные слэши, двоеточия (потоки NTFS), нулевые байты, сегменты `..`, `.`,
пустые сегменты и скрытые файлы; расширение — только из белого списка; итоговый
`realpath` обязан лежать внутри `static`.

```python
def _is_safe_static_path(raw_relative: str) -> bool:
    if not raw_relative or len(raw_relative) > 512:
        return False
    if "%" in raw_relative or "\\" in raw_relative or "\x00" in raw_relative:
        return False
    if ":" in raw_relative or raw_relative.startswith("/") or raw_relative.endswith("/"):
        return False
    for segment in raw_relative.split("/"):
        if segment in ("", ".", "..") or segment.startswith("."):
            return False
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in segment):
            return False
    return True

def serve_static(ctx: Any, params: dict[str, str]) -> Response:
    raw_relative = params.get("path", "")
    if not _is_safe_static_path(raw_relative):
        raise _static_not_found()
    extension = os.path.splitext(raw_relative.split("/")[-1])[1].lower()
    if extension not in _STATIC_TYPES:
        raise _static_not_found()
    static_root = os.path.realpath(STATIC_DIR)
    candidate = os.path.realpath(os.path.join(static_root, *raw_relative.split("/")))
    if os.path.commonpath([static_root, candidate]) != static_root or not os.path.isfile(candidate):
        raise _static_not_found()
    with open(candidate, "rb") as handle:
        data = handle.read()
    return Response(200, data, content_type=_STATIC_TYPES[extension], cache_control="no-cache")
```

### 5.8. SVG-график времени ответа (charts.js)

График строится без библиотек: элементы SVG создаются через `createElementNS`,
ряды `avg_ms`, `p95_ms`, `max_ms` рисуются ломаными с разрывом на пустых
корзинах; при отсутствии данных выводится подпись «Нет данных».

```javascript
function renderResponseChart(container, series) {
  if (!container) return;
  clearContainer(container);
  const points = series && Array.isArray(series.points) ? series.points : [];
  const hasData = points.some((p) =>
    isNumber(p.avg_ms) || isNumber(p.p95_ms) || isNumber(p.max_ms));
  if (!points.length || !hasData) { renderNoData(container); return; }
  let maximum = 0;
  for (const point of points) {
    for (const key of ["avg_ms", "p95_ms", "max_ms"]) {
      if (isNumber(point[key]) && point[key] > maximum) maximum = point[key];
    }
  }
  const top = maximum > 0 ? maximum * 1.1 : 1;
  const svg = svgElement("svg", {
    viewBox: "0 0 820 280", width: "100%", role: "img",
    "aria-label": "График времени ответа"
  });
  // ... сетка, подписи осей, легенда и polylines для max_ms, p95_ms, avg_ms ...
  container.appendChild(svg);
}
```

Автообновление страниц (pages.js) использует единый таймер и паузу при скрытой
вкладке:

```javascript
const REFRESH_INTERVAL_MS = 5000;

async function tick(initial) {
  if (stopped || document.hidden || busy) return;
  busy = true;
  try { await loadFunction({ initial: !!initial }); } finally { busy = false; }
  schedule();
}
function schedule() {
  if (stopped || document.hidden) return;
  if (timer !== null) clearTimeout(timer);
  timer = setTimeout(() => { timer = null; tick(false); }, REFRESH_INTERVAL_MS);
}
document.addEventListener("visibilitychange", () => {
  if (document.hidden) { if (timer !== null) { clearTimeout(timer); timer = null; } }
  else if (!stopped) { if (timer !== null) clearTimeout(timer); tick(false); }
});
```

## 6. Принятые решения и отступления

1. **Предварительная валидация на вебе.** Правила полей цели продублированы в
   `api.py` (`validate_target_input`) с сообщениями из `api.md`; сервис ядра
   остаётся авторитетной проверкой. Это гарантирует код 400 и `field` даже при
   подменном сервисе в тестах.
2. **Период `/api/incidents`.** К необязательным `from`/`to` применены общие
   правила `api.md` 1.7: по умолчанию `to = сейчас`, `from = to − 24 ч`; если
   задан только `from`, `to = сейчас`; если задан только `to`, `from = to − 24 ч`;
   длина ограничена `server.max_query_range_days`. В интерфейсе фильтр «С»/«По»
   предзаполняется последними сутками в местном времени.
3. **Проверка пре-аутентификационной CSRF-cookie.** `GET /api/auth/csrf` и
   `/login` переиспользуют `monitor_csrf`, только если значение — 64 hex-символа;
   некорректная cookie заменяется новой. Вход требует совпадения заголовка и
   cookie постоянным по времени сравнением.
4. **Ошибка несовпадения порта в URL.** Если явный порт в `address` не равен
   полю `port`, возвращается 400 с `field="address"` (правило относится к
   описанию поля `address` в `api.md` 4.2).
5. **Типы ядра.** `compat.py` импортирует `TargetInput` из `monitor.models`; если
   модуль ядра ещё не создан (параллельная разработка), используется локальная
   совместимая копия с теми же полями. Исключения распознаются по имени класса в
   MRO, поэтому подменный сервис из `tests\fakes.py` не требует импорта ядра.
6. **Журнал.** `launch_web_server()` лениво вызывает
   `monitor.config.configure_logging(config)`; сообщения веб-части — на
   английском, без паролей, токенов и cookie. 500 логируется с трассировкой
   только в журнал, клиент получает общий текст.
7. **CSRF и cookie.** `monitor_csrf` при входе и до входа не имеет `Max-Age`;
   `monitor_session` имеет `Max-Age=server.session_ttl_s`; флаг `Secure` не
   ставится (локальный HTTP по контракту). При отсутствии cookie `monitor_csrf`
   после входа достаточно совпадения заголовка с `session.csrf_token`.
8. **Проверка в браузере.** Минимальный интервал в форме проверяется как 5 с
   (FR-04, значение по умолчанию); если в конфигурации
   `monitoring.min_interval_s` понижен, сервер всё равно примет меньшее значение —
   браузерная проверка консервативнее.
9. **Ограничения.** Счётчик неудачных попыток входа хранится в памяти процесса
   (не переживает перезапуск и не общий для нескольких процессов — архитектура
   предполагает один процесс). Автотесты не запускают браузерный движок:
   сценарии JavaScript проверены статически, синтаксис — `node --check`;
   визуальную проверку экранов рекомендуется выполнить при интеграционном
   прогоне.
10. **Трассируемость.** Столбец «Где реализовано» в `docs\traceability.md` для
    FR-31–FR-44, NFR-13, NFR-15–NFR-17, NFR-19 сверен с фактическими файлами
    `monitor\web\*` и `monitor\web\static\*` — расхождений нет.
