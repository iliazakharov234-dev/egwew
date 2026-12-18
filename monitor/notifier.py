# -*- coding: utf-8 -*-
"""Уведомления об инцидентах: журнал, webhook, SMTP (FR-45—FR-48)."""
from __future__ import annotations

import json
import logging
import queue
import smtplib
import ssl
import threading
import time
import urllib.error
import urllib.request
from email.message import EmailMessage
from typing import Any, Callable, Iterable, Mapping

from .models import AppConfig, Clock, SmtpConfig, Target, WebhookConfig, format_utc, parse_utc

logger = logging.getLogger("monitor.notifier")


def _clean_text(value: Any) -> str:
    text = str(value if value is not None else "")
    return "".join(" " if ord(ch) < 32 else ch for ch in text)


def build_event_payload(
    event_type: str,
    timestamp: str,
    target: Target | Mapping[str, Any],
    incident: Mapping[str, Any],
) -> dict[str, Any]:
    """Формирует полезную нагрузку уведомления и details_json события."""
    if isinstance(target, Mapping):
        target_obj = {
            "id": int(target["id"]),
            "name": str(target.get("name", "")),
            "address": str(target.get("address", "")),
            "port": int(target.get("port", 0)),
        }
    else:
        target_obj = {
            "id": int(target.id),
            "name": target.name,
            "address": target.address,
            "port": int(target.port),
        }

    opened_at = incident.get("opened_at")
    closed_at = incident.get("closed_at")
    duration_s = incident.get("duration_s")
    if duration_s is None and closed_at:
        try:
            duration_s = (
                parse_utc(str(closed_at)) - parse_utc(str(opened_at))
            ).total_seconds()
        except Exception:
            duration_s = None
    incident_obj = {
        "id": int(incident["id"]) if incident.get("id") is not None else None,
        "opened_at": opened_at,
        "closed_at": closed_at,
        "reason_kind": incident.get("reason_kind"),
        "reason_status": incident.get("reason_status"),
        "reason_details": incident.get("reason_details", ""),
        "duration_s": duration_s,
    }
    return {
        "event": str(event_type),
        "timestamp": str(timestamp),
        "target": target_obj,
        "incident": incident_obj,
    }


class JournalChannel:
    """Канал журнала: всегда включён, пишет английское сообщение в logging."""

    name = "journal"

    def send(self, payload: Mapping[str, Any]) -> bool:
        event = str(payload.get("event", ""))
        target = payload.get("target") or {}
        incident = payload.get("incident") or {}
        target_id = target.get("id")
        incident_id = incident.get("id")
        name = _clean_text(target.get("name", ""))
        if event == "incident_opened":
            logger.warning(
                'Incident opened for target "%s" (target_id=%s, incident_id=%s)',
                name,
                target_id,
                incident_id,
            )
        elif event == "incident_closed":
            logger.info(
                'Incident closed for target "%s" (target_id=%s, incident_id=%s)',
                name,
                target_id,
                incident_id,
            )
        else:
            logger.info(
                "Notification event %s for target_id=%s incident_id=%s",
                _clean_text(event),
                target_id,
                incident_id,
            )
        return True


class WebhookChannel:
    """POST JSON на настроенный URL с повторами и нарастающей паузой."""

    name = "webhook"

    def __init__(
        self,
        config: WebhookConfig,
        sleep: Callable[[float], None] | None = None,
    ) -> None:
        self._config = config
        self._sleep = sleep or time.sleep

    def send(self, payload: Mapping[str, Any]) -> bool:
        cfg = self._config
        event = _clean_text(payload.get("event", ""))
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        attempts = max(1, int(cfg.retries))
        last_error = ""
        for attempt in range(1, attempts + 1):
            try:
                request = urllib.request.Request(
                    cfg.url,
                    data=body,
                    headers={"Content-Type": "application/json; charset=utf-8"},
                    method="POST",
                )
                with urllib.request.urlopen(request, timeout=cfg.timeout_s) as response:
                    status = getattr(response, "status", None)
                    if status is None:
                        status = response.getcode()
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
        logger.error(
            "Webhook delivery failed for event %s after %d attempt(s): %s",
            event,
            attempts,
            _clean_text(last_error),
        )
        return False


class SmtpChannel:
    """Отправка письма через smtplib; пароль берётся из AppConfig (env)."""

    name = "smtp"

    def __init__(self, config: SmtpConfig) -> None:
        self._config = config

    def _redact(self, text: str) -> str:
        password = self._config.password
        if password:
            text = text.replace(password, "***")
        return _clean_text(text)

    def send(self, payload: Mapping[str, Any]) -> bool:
        cfg = self._config
        event = str(payload.get("event", ""))
        target = payload.get("target") or {}
        target_name = _clean_text(target.get("name", ""))
        if event == "incident_opened":
            subject = f"[Monitor] Incident opened: {target_name}"
        elif event == "incident_closed":
            subject = f"[Monitor] Incident closed: {target_name}"
        else:
            subject = f"[Monitor] Notification: {event}"
        body_text = json.dumps(payload, ensure_ascii=False, indent=2)
        message = EmailMessage()
        message["From"] = cfg.from_addr
        message["To"] = ", ".join(cfg.to_addrs)
        message["Subject"] = subject
        message.set_content(body_text, subtype="plain", charset="utf-8")

        server: Any = None
        try:
            timeout = float(cfg.timeout_s)
            if cfg.security == "ssl":
                server = smtplib.SMTP_SSL(
                    cfg.host,
                    int(cfg.port),
                    timeout=timeout,
                    context=ssl.create_default_context(),
                )
            else:
                server = smtplib.SMTP(cfg.host, int(cfg.port), timeout=timeout)
                if cfg.security == "starttls":
                    server.ehlo()
                    server.starttls(context=ssl.create_default_context())
                    server.ehlo()
            if cfg.username:
                server.login(cfg.username, cfg.password)
            server.send_message(message)
            return True
        except Exception as exc:
            logger.error(
                "SMTP delivery failed for event %s: %s",
                _clean_text(event),
                self._redact(f"{type(exc).__name__}: {exc}"),
            )
            return False
        finally:
            if server is not None:
                try:
                    server.quit()
                except Exception:
                    try:
                        server.close()
                    except Exception:
                        pass


class Notifier:
    """Очередь уведомлений и поток monitor-notifier."""

    def __init__(
        self,
        config: AppConfig,
        clock: Clock | None = None,
        *,
        queue_size: int = 1000,
        sleep: Callable[[float], None] | None = None,
        channels: Iterable[Any] | None = None,
    ) -> None:
        self._config = config
        self._clock = clock
        self._queue: "queue.Queue[Any]" = queue.Queue(maxsize=max(1, int(queue_size)))
        self._thread: threading.Thread | None = None
        self._abandoned = False
        self._lock = threading.Lock()
        if channels is not None:
            self._channels = list(channels)
        else:
            notif = config.notifications
            chans: list[Any] = [JournalChannel()]
            if notif.webhook.enabled:
                chans.append(WebhookChannel(notif.webhook, sleep=sleep))
            if notif.smtp.enabled:
                chans.append(SmtpChannel(notif.smtp))
            self._channels = chans
        self._stop_sentinel = object()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> None:
        with self._lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._abandoned = False
            self._thread = threading.Thread(
                target=self._run, name="monitor-notifier", daemon=True
            )
            self._thread.start()

    def notify(self, payload: Mapping[str, Any]) -> bool:
        """Неблокирующая постановка задания в очередь."""
        try:
            self._queue.put_nowait(dict(payload))
            return True
        except queue.Full:
            logger.warning(
                "Notification queue is full; event %s dropped",
                _clean_text(payload.get("event", "")),
            )
            return False

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            try:
                if item is self._stop_sentinel:
                    return
                if self._abandoned:
                    continue
                self._deliver(item)
            finally:
                self._queue.task_done()

    def _deliver(self, payload: Mapping[str, Any]) -> None:
        event = _clean_text(payload.get("event", ""))
        for channel in self._channels:
            name = getattr(channel, "name", type(channel).__name__)
            try:
                channel.send(payload)
            except Exception as exc:
                logger.error(
                    "Notification channel %s failed for event %s: %s",
                    name,
                    event,
                    _clean_text(f"{type(exc).__name__}: {exc}"),
                )

    def stop(self, timeout: float = 5.0) -> None:
        """Дожидается опустошения очереди в пределах timeout; идемпотентен."""
        with self._lock:
            thread = self._thread
            if thread is None or not thread.is_alive():
                return
            deadline = time.monotonic() + max(0.0, float(timeout))
            sentinel_placed = False
            while True:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                try:
                    self._queue.put(self._stop_sentinel, timeout=min(0.05, remaining))
                    sentinel_placed = True
                    break
                except queue.Full:
                    continue
            if not sentinel_placed:
                self._abandoned = True
                logger.warning(
                    "Notifier queue still full at stop; %d pending notification(s) dropped",
                    self._queue.qsize(),
                )
                return
            remaining = max(0.0, deadline - time.monotonic())
            thread.join(remaining)
            if thread.is_alive():
                self._abandoned = True
                pending = self._queue.qsize()
                logger.warning(
                    "Notifier stop timed out; %d pending notification(s) dropped",
                    pending,
                )
