# -*- coding: utf-8 -*-
"""Маршрутизация веб-части: шаблоны путей, параметры, ответы и ошибки.

Поддерживаются шаблоны вида ``/api/targets/{id:[1-9][0-9]*}``. Сначала путь
сопоставляется с шаблонами, затем проверяется метод; для известного пути с
неподдерживаемым методом возникает MethodNotAllowed со списком Allow.
"""
from __future__ import annotations

import inspect
import re
from dataclasses import dataclass, field
from typing import Any, Callable


@dataclass
class Response:
    """Готовый HTTP-ответ; общие заголовки добавляет сервер."""

    status: int = 200
    body: bytes = b""
    content_type: str | None = None
    headers: list[tuple[str, str]] = field(default_factory=list)
    cache_control: str | None = None


class ApiError(Exception):
    """Ошибка REST API, сериализуемая в JSON по схеме api.md."""

    def __init__(
        self,
        status: int,
        code: str,
        message: str,
        *,
        field: str | None = None,
        headers: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = int(status)
        self.code = str(code)
        self.message = str(message)
        self.field = field
        self.headers = list(headers or [])


class PageError(Exception):
    """Ошибка HTML-маршрута: выводится HTML-страница ошибки."""

    def __init__(
        self,
        status: int,
        title: str,
        message: str = "",
        *,
        link: str = "/summary",
        link_text: str = "К сводке",
        headers: list[tuple[str, str]] | None = None,
    ) -> None:
        super().__init__(message or title)
        self.status = int(status)
        self.title = title
        self.message = message
        self.link = link
        self.link_text = link_text
        self.headers = list(headers or [])


class PathNotFound(Exception):
    """Ни один маршрут не соответствует пути."""


class MethodNotAllowed(Exception):
    """Путь известен, но метод не поддерживается."""

    def __init__(self, allowed: list[str]) -> None:
        super().__init__("method not allowed")
        self.allowed = list(allowed)


class Router:
    """Таблица маршрутов «метод + шаблон пути -> обработчик»."""

    def __init__(self) -> None:
        self._routes: list[tuple[str, re.Pattern[str], Callable[..., Response], tuple[str, ...]]] = []

    def add(
        self, method: str, template: str, handler: Callable[..., Response]
    ) -> None:
        pattern, names = self._compile_template(template)
        params_count = len(inspect.signature(handler).parameters)
        if params_count == 1:
            adapted: Callable[..., Response] = lambda ctx, _params, _h=handler: _h(ctx)
        else:
            adapted = handler
        self._routes.append((method.upper(), re.compile("^" + pattern + "$"), adapted, names))

    @staticmethod
    def _compile_template(template: str) -> tuple[str, tuple[str, ...]]:
        parts: list[str] = []
        names: list[str] = []
        index = 0
        length = len(template)
        while index < length:
            if template[index] == "{":
                end = template.find("}", index)
                if end == -1:
                    raise ValueError(f"незакрытая группа в шаблоне: {template!r}")
                inner = template[index + 1 : end]
                if ":" in inner:
                    name, expr = inner.split(":", 1)
                else:
                    name, expr = inner, "[^/]+"
                name = name.strip()
                if not name or not name.isidentifier():
                    raise ValueError(f"некорректное имя параметра: {name!r}")
                names.append(name)
                parts.append(f"(?P<{name}>{expr})")
                index = end + 1
            else:
                next_group = template.find("{", index)
                if next_group == -1:
                    next_group = length
                parts.append(re.escape(template[index:next_group]))
                index = next_group
        return "".join(parts), tuple(names)

    def resolve(self, method: str, path: str) -> tuple[Callable[..., Response], dict[str, str]]:
        """Находит обработчик; поднимает PathNotFound / MethodNotAllowed."""
        matched: list[tuple[str, re.Match[str], Callable[..., Response], tuple[str, ...]]] = []
        for route_method, regex, handler, names in self._routes:
            match = regex.match(path)
            if match is not None:
                matched.append((route_method, match, handler, names))
        if not matched:
            raise PathNotFound(path)
        allowed: list[str] = []
        for route_method, _match, _handler, _names in matched:
            if route_method not in allowed:
                allowed.append(route_method)
        wanted = method.upper()
        for route_method, match, handler, names in matched:
            if route_method == wanted:
                params = {name: match.group(name) for name in names}
                return handler, params
        raise MethodNotAllowed(allowed)
