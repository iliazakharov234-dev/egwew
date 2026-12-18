# -*- coding: utf-8 -*-
"""HTML-страницы веб-интерфейса (оболочки) и страницы ошибок.

Страницы — только оболочки: пользовательские данные загружает JavaScript из
REST API. Система локальная, однопользовательская: входа, сессий и ролей нет.
В разметке нет пользовательских строк и встроенных сценариев/стилей.
"""
from __future__ import annotations

import html
import logging
from typing import Any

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
    body_html: str,
    *,
    scripts: tuple[str, ...] = ("api.js", "pages.js"),
    body_attributes: str = "",
) -> str:
    script_tags = "\n".join(
        f'<script src="/static/{_esc(name)}" defer></script>' for name in scripts
    )
    extra_attrs = (" " + body_attributes) if body_attributes else ""
    return f"""<!DOCTYPE html>
<html lang="ru">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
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
</nav>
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
        '<div id="state-error" class="state state-error" role="alert" hidden></div>'
    )


# ---------------------------------------------------------------------------
# Сводка
# ---------------------------------------------------------------------------
SUMMARY_BODY = f"""<h1>Сводка состояний</h1>
{_BANNER}
<div class="toolbar">
<a class="btn" href="/targets/new">Добавить цель</a>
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


# ---------------------------------------------------------------------------
# Страница цели
# ---------------------------------------------------------------------------
TARGET_BODY = f"""<h1 id="target-title">Цель мониторинга</h1>
{_BANNER}
<div id="state-loading" class="state state-loading">Загрузка…</div>
<div id="state-error" class="state state-error" role="alert" hidden></div>
<div id="target-content" data-live-region hidden>
<section class="card">
<h2>Параметры и состояние</h2>
<div id="action-error" class="form-error" role="alert" hidden></div>
<div class="toolbar" id="target-actions">
{{actions}}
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


def _target_body(target_id: int) -> str:
    actions = (
        f'<a class="btn" id="edit-link" href="/targets/{target_id}/edit">Изменить</a>\n'
        '<button type="button" class="btn" id="toggle-enabled">Отключить</button>\n'
        '<button type="button" class="btn btn-danger" id="delete-target">Удалить</button>\n'
        f'<a class="btn" id="export-csv" href="/api/targets/{target_id}/history.csv">Экспорт CSV</a>'
    )
    return TARGET_BODY.replace("{actions}", actions)


# ---------------------------------------------------------------------------
# Форма цели
# ---------------------------------------------------------------------------
TARGET_FORM_BODY = """<h1>{form_title}</h1>
<div id="banner" class="banner" role="status" hidden></div>
<div id="state-loading" class="state state-loading">Загрузка…</div>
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
# Обработчики страниц
# ---------------------------------------------------------------------------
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
    return Response(status=302, headers=[("Location", "/summary")], cache_control="no-store")


def page_summary(ctx: Any) -> Response:
    return html_response(
        200, _render_shell("summary", "Сводка состояний", SUMMARY_BODY)
    )


def page_target(ctx: Any, params: dict[str, str]) -> Response:
    target_id = int(params["id"])
    _require_target_exists(ctx, target_id)
    return html_response(
        200,
        _render_shell(
            "target",
            "Цель мониторинга",
            _target_body(target_id),
            scripts=("api.js", "charts.js", "pages.js"),
            body_attributes=f'data-target-id="{target_id}"',
        ),
    )


def page_target_new(ctx: Any) -> Response:
    return html_response(
        200,
        _render_shell(
            "target-form",
            "Новая цель",
            _target_form_body("new", None),
            body_attributes='data-mode="new"',
        ),
    )


def page_target_edit(ctx: Any, params: dict[str, str]) -> Response:
    target_id = int(params["id"])
    _require_target_exists(ctx, target_id)
    return html_response(
        200,
        _render_shell(
            "target-form",
            "Редактирование цели",
            _target_form_body("edit", target_id),
            body_attributes=f'data-mode="edit" data-target-id="{target_id}"',
        ),
    )


def page_incidents(ctx: Any) -> Response:
    return html_response(
        200, _render_shell("incidents", "Журнал инцидентов", INCIDENTS_BODY)
    )


def register_routes(router: Router) -> None:
    id_pattern = r"[1-9][0-9]*"
    router.add("GET", "/", page_root)
    router.add("GET", "/summary", page_summary)
    router.add("GET", "/incidents", page_incidents)
    router.add("GET", "/targets/new", page_target_new)
    router.add("GET", f"/targets/{{id:{id_pattern}}}/edit", page_target_edit)
    router.add("GET", f"/targets/{{id:{id_pattern}}}", page_target)
