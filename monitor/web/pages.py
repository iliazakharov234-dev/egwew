# -*- coding: utf-8 -*-
"""HTML-страницы веб-интерфейса (оболочки) и страницы ошибок.

Страницы — только оболочки: пользовательские данные загружает JavaScript из
REST API. В разметке нет пользовательских строк, кроме экранированного имени
пользователя и meta csrf-token; нет встроенных сценариев и стилей.
"""
from __future__ import annotations

import html
import logging
from typing import Any

from . import auth
from .compat import service_error_kind
from .router import PageError, Response, Router

logger = logging.getLogger(__name__)


def _esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def html_response(
    status: int,
    text: str,
    *,
    headers: list[tuple[str, str]] | None = None,
    cache_control: str = "no-store",
) -> Response:
    return Response(
        status=status,
        body=text.encode("utf-8"),
        content_type="text/html; charset=utf-8",
        headers=list(headers or []),
        cache_control=cache_control,
    )


# ---------------------------------------------------------------------------
# Страницы ошибок
# ---------------------------------------------------------------------------
def render_error_page(error: PageError) -> Response:
    title = _esc(error.title)
    message = _esc(error.message)
    link = _esc(error.link)
    link_text = _esc(error.link_text)
    document = f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title} — Мониторинг доступности</title>
<link rel="stylesheet" href="/static/style.css">
</head>
<body data-page="error">
<main class="content">
<section class="card error-page">
<h1>{title}</h1>
<p>{message}</p>
<p><a class="btn" href="{link}">{link_text}</a></p>
</section>
</main>
</body>
</html>
"""
    return html_response(error.status, document, headers=error.headers)


def page_error_response(error: PageError) -> Response:
    return render_error_page(error)


def internal_error_page() -> Response:
    return render_error_page(
        PageError(
            500,
            "Внутренняя ошибка сервера",
            "Не удалось обработать запрос. Повторите попытку позже.",
            link="/summary",
            link_text="К сводке",
        )
    )


# ---------------------------------------------------------------------------
# Оболочка и общие части
# ---------------------------------------------------------------------------
def _render_shell(
    page: str,
    title: str,
    session: Any,
    body_html: str,
    *,
    scripts: tuple[str, ...] = ("api.js", "pages.js"),
    body_attributes: str = "",
) -> str:
    user = getattr(session, "user", None)
    username = getattr(user, "username", "")
    role = getattr(user, "role", "")
    csrf_token = getattr(session, "csrf_token", "")
    users_link = '<a href="/users">Пользователи</a>' if role == "admin" else ""
    script_tags = "\n".join(
        f'<script src="/static/{_esc(name)}" defer></script>' for name in scripts
    )
    extra_attrs = (" " + body_attributes) if body_attributes else ""
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="csrf-token" content="{_esc(csrf_token)}">
<title>{_esc(title)} — Мониторинг доступности</title>
<link rel="stylesheet" href="/static/style.css">
{script_tags}
</head>
<body data-page="{_esc(page)}"{extra_attrs}>
<header class="topbar">
<a class="brand" href="/summary">Мониторинг доступности</a>
<nav class="nav">
<a href="/summary">Сводка</a>
<a href="/incidents">Инциденты</a>
{users_link}
</nav>
<div class="userbox">
<span class="current-user" title="Текущий пользователь">{_esc(username)}</span>
<button type="button" id="logout-button" class="btn btn-secondary">Выйти</button>
</div>
</header>
<main class="content">
{body_html}
</main>
</body>
</html>
"""


_BANNER = """<div id="banner" class="banner" role="status" hidden></div>
<p id="stale-note" class="stale-note" hidden>Данные устарели — показаны последние полученные значения.</p>"""


def _state_block(empty_text: str | None = None) -> str:
    empty = ""
    if empty_text is not None:
        empty = f'<div id="state-empty" class="state state-empty" hidden>{_esc(empty_text)}</div>\n'
    return (
        '<div id="state-loading" class="state state-loading">Загрузка…</div>\n'
        f"{empty}"
        '<div id="state-forbidden" class="state state-forbidden" hidden>Недостаточно прав</div>\n'
        '<div id="state-error" class="state state-error" role="alert" hidden></div>'
    )


# ---------------------------------------------------------------------------
# Страница входа
# ---------------------------------------------------------------------------
LOGIN_BODY = """<section class="card login-card">
<h1>Вход в систему</h1>
<form id="login-form" novalidate>
<div class="form-row">
<label for="username">Логин</label>
<input id="username" name="username" type="text" autocomplete="username" maxlength="128" autofocus>
<p class="field-error" data-error-for="username"></p>
</div>
<div class="form-row">
<label for="password">Пароль</label>
<input id="password" name="password" type="password" autocomplete="current-password" maxlength="256">
<p class="field-error" data-error-for="password"></p>
</div>
<p id="form-error" class="form-error" role="alert" hidden></p>
<button type="submit" id="login-button" class="btn">Войти</button>
</form>
</section>"""


def render_login_page(csrf_token: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="csrf-token" content="{_esc(csrf_token)}">
<title>Вход — Мониторинг доступности</title>
<link rel="stylesheet" href="/static/style.css">
<script src="/static/api.js" defer></script>
<script src="/static/pages.js" defer></script>
</head>
<body data-page="login" class="login-body">
<main class="content login-page">
{LOGIN_BODY}
</main>
</body>
</html>
"""


# ---------------------------------------------------------------------------
# Сводка
# ---------------------------------------------------------------------------
SUMMARY_BODY = f"""<h1>Сводка состояний</h1>
{_BANNER}
<div class="toolbar">
{{admin_add}}
</div>
{_state_block("Целей пока нет")}
<div id="targets-container" data-live-region hidden>
<div class="table-wrap">
<table class="table">
<thead>
<tr><th>Имя</th><th>Адрес</th><th>Состояние</th><th>Последняя проверка</th><th>Время ответа</th></tr>
</thead>
<tbody id="targets-body"></tbody>
</table>
</div>
</div>"""


def _summary_body(is_admin: bool) -> str:
    add_button = (
        '<a class="btn" href="/targets/new" data-admin-only>Добавить цель</a>'
        if is_admin
        else ""
    )
    return SUMMARY_BODY.replace("{admin_add}", add_button)


# ---------------------------------------------------------------------------
# Страница цели
# ---------------------------------------------------------------------------
TARGET_BODY = f"""<h1 id="target-title">Цель мониторинга</h1>
{_BANNER}
<div id="state-loading" class="state state-loading">Загрузка…</div>
<div id="state-forbidden" class="state state-forbidden" hidden>Недостаточно прав</div>
<div id="state-error" class="state state-error" role="alert" hidden></div>
<div id="target-content" data-live-region hidden>
<section class="card">
<h2>Параметры и состояние</h2>
<div id="action-error" class="form-error" role="alert" hidden></div>
<div class="toolbar" id="target-actions">
{{admin_actions}}
</div>
<dl id="target-details" class="details"></dl>
</section>
<section class="card">
<h2>Доступность</h2>
<div class="availability-grid">
<div class="avail-card" id="avail-24h"></div>
<div class="avail-card" id="avail-7d"></div>
<div class="avail-card" id="avail-30d"></div>
</div>
</section>
<section class="card">
<h2>Время ответа за 30 суток</h2>
<div id="chart-container" class="chart-container"></div>
</section>
<section class="card">
<h2>Последние прогоны</h2>
<div id="runs-empty" class="state state-empty" hidden>Прогонов пока нет</div>
<div id="runs-table-wrap" class="table-wrap">
<table class="table">
<thead><tr><th>Время</th><th>Результат</th><th>Длительность</th><th>Причина</th><th>Проверки</th></tr></thead>
<tbody id="runs-body"></tbody>
</table>
</div>
</section>
<section class="card">
<h2>История инцидентов</h2>
<div id="incidents-empty" class="state state-empty" hidden>Инцидентов нет</div>
<div id="target-incidents-wrap" class="table-wrap">
<table class="table">
<thead><tr><th>Начало</th><th>Окончание</th><th>Длительность</th><th>Причина</th></tr></thead>
<tbody id="target-incidents-body"></tbody>
</table>
</div>
</section>
</div>"""


def _target_body(target_id: int, is_admin: bool) -> str:
    if is_admin:
        actions = (
            f'<a class="btn" id="edit-link" href="/targets/{target_id}/edit" data-admin-only>Изменить</a>\n'
            '<button type="button" class="btn" id="toggle-enabled" data-admin-only>Отключить</button>\n'
            '<button type="button" class="btn btn-danger" id="delete-target" data-admin-only>Удалить</button>\n'
            f'<a class="btn" id="export-csv" href="/api/targets/{target_id}/history.csv" data-admin-only>Экспорт CSV</a>'
        )
    else:
        actions = ""
    return TARGET_BODY.replace("{admin_actions}", actions)


# ---------------------------------------------------------------------------
# Форма цели
# ---------------------------------------------------------------------------
TARGET_FORM_BODY = """<h1>{form_title}</h1>
<div id="banner" class="banner" role="status" hidden></div>
<div id="state-loading" class="state state-loading">Загрузка…</div>
<div id="state-forbidden" class="state state-forbidden" hidden>Недостаточно прав</div>
<div id="state-error" class="state state-error" role="alert" hidden></div>
<form id="target-form" class="card target-form" novalidate hidden>
<div class="form-row">
<label for="name">Имя</label>
<input id="name" name="name" type="text" maxlength="100">
<p class="field-error" data-error-for="name"></p>
</div>
<div class="form-row">
<label for="address">Адрес</label>
<input id="address" name="address" type="text" maxlength="255" placeholder="URL, IP-адрес или домен">
<p class="field-error" data-error-for="address"></p>
</div>
<div class="form-row">
<label for="port">Порт</label>
<input id="port" name="port" type="number" min="1" max="65535" step="1" value="80">
<p class="field-error" data-error-for="port"></p>
</div>
<fieldset class="form-row checks-fieldset">
<legend>Виды проверок</legend>
<label class="checkbox-label"><input type="checkbox" id="check-dns" name="checks" value="dns"> DNS</label>
<label class="checkbox-label"><input type="checkbox" id="check-icmp" name="checks" value="icmp"> ICMP</label>
<label class="checkbox-label"><input type="checkbox" id="check-tcp" name="checks" value="tcp"> TCP</label>
<label class="checkbox-label"><input type="checkbox" id="check-http" name="checks" value="http" checked> HTTP(S)</label>
<p class="field-error" data-error-for="checks"></p>
</fieldset>
<div class="form-grid">
<div class="form-row">
<label for="interval_s">Интервал, с</label>
<input id="interval_s" name="interval_s" type="number" min="5" max="86400" step="any" value="30">
<p class="field-error" data-error-for="interval_s"></p>
</div>
<div class="form-row">
<label for="timeout_s">Таймаут, с</label>
<input id="timeout_s" name="timeout_s" type="number" min="0" max="300" step="any" value="5">
<p class="field-error" data-error-for="timeout_s"></p>
</div>
<div class="form-row">
<label for="failure_threshold">Порог открытия инцидента (N)</label>
<input id="failure_threshold" name="failure_threshold" type="number" min="1" max="100" step="1" value="3">
<p class="field-error" data-error-for="failure_threshold"></p>
</div>
<div class="form-row">
<label for="recovery_threshold">Порог закрытия инцидента (M)</label>
<input id="recovery_threshold" name="recovery_threshold" type="number" min="1" max="100" step="1" value="2">
<p class="field-error" data-error-for="recovery_threshold"></p>
</div>
</div>
<div class="form-row">
<label for="expected_substring">Ожидаемая подстрока</label>
<input id="expected_substring" name="expected_substring" type="text" maxlength="256">
<p class="field-error" data-error-for="expected_substring"></p>
</div>
<div class="form-row">
<label for="forbidden_substring">Запрещённая подстрока</label>
<input id="forbidden_substring" name="forbidden_substring" type="text" maxlength="256">
<p class="field-error" data-error-for="forbidden_substring"></p>
</div>
<div class="form-row">
<label class="checkbox-label"><input type="checkbox" id="enabled" name="enabled" checked> Цель включена</label>
<p class="field-error" data-error-for="enabled"></p>
</div>
<p id="form-error" class="form-error" role="alert" hidden></p>
<div class="toolbar">
<button type="submit" id="submit-button" class="btn">Сохранить</button>
<a class="btn btn-secondary" href="{cancel_href}">Отмена</a>
</div>
</form>"""


def _target_form_body(mode: str, target_id: int | None) -> str:
    if mode == "edit" and target_id is not None:
        title = "Редактирование цели"
        cancel_href = f"/targets/{target_id}"
    else:
        title = "Новая цель"
        cancel_href = "/summary"
    return TARGET_FORM_BODY.replace("{form_title}", title).replace("{cancel_href}", cancel_href)


# ---------------------------------------------------------------------------
# Журнал инцидентов
# ---------------------------------------------------------------------------
INCIDENTS_BODY = f"""<h1>Журнал инцидентов</h1>
{_BANNER}
<form id="incidents-filters" class="card filters" novalidate>
<div class="form-row">
<label for="filter-target">Цель</label>
<select id="filter-target"><option value="">Все цели</option></select>
</div>
<div class="form-row">
<label for="filter-status">Состояние</label>
<select id="filter-status">
<option value="all">Все</option>
<option value="open">Открытые</option>
<option value="closed">Закрытые</option>
</select>
</div>
<div class="form-row">
<label for="filter-from">С</label>
<input id="filter-from" type="datetime-local">
</div>
<div class="form-row">
<label for="filter-to">По</label>
<input id="filter-to" type="datetime-local">
</div>
<div class="toolbar filter-actions">
<button type="submit" class="btn">Применить</button>
<button type="button" class="btn btn-secondary" id="filter-reset">Сбросить</button>
</div>
</form>
<p id="filters-error" class="form-error" role="alert" hidden></p>
{_state_block("Инцидентов не найдено")}
<div id="incidents-container" data-live-region hidden>
<div class="table-wrap">
<table class="table">
<thead><tr><th>Цель</th><th>Начало</th><th>Окончание</th><th>Длительность</th><th>Причина</th></tr></thead>
<tbody id="incidents-body"></tbody>
</table>
</div>
<p id="incidents-summary" class="summary-line"></p>
</div>"""


# ---------------------------------------------------------------------------
# Пользователи
# ---------------------------------------------------------------------------
USERS_BODY = f"""<h1>Пользователи</h1>
{_BANNER}
<div id="state-loading" class="state state-loading">Загрузка…</div>
<div id="state-forbidden" class="state state-forbidden" hidden>Недостаточно прав</div>
<div id="state-error" class="state state-error" role="alert" hidden></div>
<p id="users-error" class="form-error" role="alert" hidden></p>
<div id="users-container" data-live-region hidden>
<div class="table-wrap">
<table class="table">
<thead><tr><th>ID</th><th>Логин</th><th>Роль</th><th>Создан</th><th>Действия</th></tr></thead>
<tbody id="users-body"></tbody>
</table>
</div>
<div id="users-empty" class="state state-empty" hidden>Пользователей нет</div>
</div>
<section class="card">
<h2>Создать пользователя</h2>
<form id="create-user-form" novalidate>
<div class="form-row">
<label for="new-username">Логин</label>
<input id="new-username" name="username" type="text" maxlength="32" autocomplete="off">
<p class="field-error" data-error-for="username"></p>
</div>
<div class="form-row">
<label for="new-password">Пароль</label>
<input id="new-password" name="password" type="password" maxlength="128" autocomplete="new-password">
<p class="field-error" data-error-for="password"></p>
</div>
<div class="form-row">
<label for="new-role">Роль</label>
<select id="new-role" name="role">
<option value="viewer">Наблюдатель</option>
<option value="admin">Администратор</option>
</select>
<p class="field-error" data-error-for="role"></p>
</div>
<p id="create-user-error" class="form-error" role="alert" hidden></p>
<button type="submit" class="btn">Создать</button>
</form>
</section>
<section class="card">
<h2>Сменить пароль</h2>
<form id="change-password-form" novalidate>
<div class="form-row">
<label for="password-user">Пользователь</label>
<select id="password-user" name="user_id"></select>
</div>
<div class="form-row">
<label for="new-password-value">Новый пароль</label>
<input id="new-password-value" name="new_password" type="password" maxlength="128" autocomplete="new-password">
<p class="field-error" data-error-for="new_password"></p>
</div>
<p id="change-password-error" class="form-error" role="alert" hidden></p>
<p id="change-password-ok" class="form-ok" role="status" hidden>Пароль изменён</p>
<button type="submit" class="btn">Сменить пароль</button>
</form>
</section>"""


# ---------------------------------------------------------------------------
# Обработчики страниц
# ---------------------------------------------------------------------------
def _lookup_session(ctx: Any) -> Any | None:
    return auth.get_request_session(ctx)


def _require_page_session(ctx: Any) -> Any:
    session = _lookup_session(ctx)
    if session is None:
        raise PageError(
            401,
            "Требуется вход",
            "Для доступа к странице требуется вход в систему.",
            link="/login",
            link_text="Перейти ко входу",
        )
    return session


def _require_page_admin(session: Any) -> None:
    user = getattr(session, "user", None)
    if getattr(user, "role", None) != "admin":
        raise PageError(
            403,
            "Недостаточно прав",
            "У вас недостаточно прав для просмотра этой страницы.",
            link="/summary",
            link_text="К сводке",
        )


def _require_target_exists(ctx: Any, target_id: int) -> None:
    try:
        ctx.service.get_target(target_id)
    except Exception as exc:
        if service_error_kind(exc) == "NotFoundError":
            raise PageError(
                404,
                "Цель не найдена",
                "Цель мониторинга с указанным идентификатором не существует.",
                link="/summary",
                link_text="К сводке",
            ) from exc
        raise


def page_root(ctx: Any) -> Response:
    session = _lookup_session(ctx)
    location = "/summary" if session is not None else "/login"
    return Response(status=302, headers=[("Location", location)], cache_control="no-store")


def page_login(ctx: Any) -> Response:
    session = _lookup_session(ctx)
    if session is not None:
        return Response(status=302, headers=[("Location", "/summary")], cache_control="no-store")
    token, created = auth.get_or_create_preauth_csrf(ctx)
    headers = [("Set-Cookie", auth.csrf_cookie_header(token))] if created else []
    return html_response(200, render_login_page(token), headers=headers)


def page_summary(ctx: Any) -> Response:
    session = _require_page_session(ctx)
    is_admin = getattr(getattr(session, "user", None), "role", None) == "admin"
    return html_response(
        200, _render_shell("summary", "Сводка состояний", session, _summary_body(is_admin))
    )


def page_target(ctx: Any, params: dict[str, str]) -> Response:
    session = _require_page_session(ctx)
    target_id = int(params["id"])
    _require_target_exists(ctx, target_id)
    is_admin = getattr(getattr(session, "user", None), "role", None) == "admin"
    body = _target_body(target_id, is_admin)
    return html_response(
        200,
        _render_shell(
            "target",
            "Цель мониторинга",
            session,
            body,
            scripts=("api.js", "charts.js", "pages.js"),
            body_attributes=f'data-target-id="{target_id}"',
        ),
    )


def page_target_new(ctx: Any) -> Response:
    session = _require_page_session(ctx)
    _require_page_admin(session)
    return html_response(
        200,
        _render_shell(
            "target-form",
            "Новая цель",
            session,
            _target_form_body("new", None),
            body_attributes='data-mode="new"',
        ),
    )


def page_target_edit(ctx: Any, params: dict[str, str]) -> Response:
    session = _require_page_session(ctx)
    _require_page_admin(session)
    target_id = int(params["id"])
    _require_target_exists(ctx, target_id)
    return html_response(
        200,
        _render_shell(
            "target-form",
            "Редактирование цели",
            session,
            _target_form_body("edit", target_id),
            body_attributes=f'data-mode="edit" data-target-id="{target_id}"',
        ),
    )


def page_incidents(ctx: Any) -> Response:
    session = _require_page_session(ctx)
    return html_response(
        200, _render_shell("incidents", "Журнал инцидентов", session, INCIDENTS_BODY)
    )


def page_users(ctx: Any) -> Response:
    session = _require_page_session(ctx)
    _require_page_admin(session)
    return html_response(200, _render_shell("users", "Пользователи", session, USERS_BODY))


def register_routes(router: Router) -> None:
    id_pattern = r"[1-9][0-9]*"
    router.add("GET", "/", page_root)
    router.add("GET", "/login", page_login)
    router.add("GET", "/summary", page_summary)
    router.add("GET", "/incidents", page_incidents)
    router.add("GET", "/users", page_users)
    router.add("GET", "/targets/new", page_target_new)
    router.add("GET", f"/targets/{{id:{id_pattern}}}/edit", page_target_edit)
    router.add("GET", f"/targets/{{id:{id_pattern}}}", page_target)
