"use strict";

/*
 * Обёртка над fetch для REST API: добавляет X-CSRF-Token к изменяющим
 * запросам, разбирает JSON-ошибки и предоставляет функции форматирования.
 */
(function () {
  const CSRF_HEADER = "X-CSRF-Token";
  const NETWORK_ERROR_TEXT = "Нет связи с сервером. Повторная попытка…";

  function getMeta(name) {
    const element = document.querySelector('meta[name="' + name + '"]');
    return element ? element.getAttribute("content") || "" : "";
  }

  function getCsrfToken() {
    return getMeta("csrf-token");
  }

  function setCsrfToken(token) {
    const element = document.querySelector('meta[name="csrf-token"]');
    if (element && token) {
      element.setAttribute("content", String(token));
    }
  }

  class ApiError extends Error {
    constructor(status, payload, rawText) {
      const details = payload && payload.error ? payload.error : {};
      const message = details.message || "Ошибка запроса (" + status + ")";
      super(message);
      this.name = "ApiError";
      this.status = status;
      this.code = details.code || "error";
      this.field = details.field || null;
      this.payload = payload || null;
      this.rawText = rawText || "";
      this.network = false;
    }
  }

  async function request(method, url, options) {
    const opts = options || {};
    const upper = String(method || "GET").toUpperCase();
    const headers = Object.assign({ Accept: "application/json" }, opts.headers || {});
    const hasBody = opts.body !== undefined && opts.body !== null;
    if (hasBody) {
      headers["Content-Type"] = "application/json";
    }
    if (upper !== "GET" && upper !== "HEAD") {
      const token = getCsrfToken();
      if (token) {
        headers[CSRF_HEADER] = token;
      }
    }
    let response;
    try {
      response = await fetch(url, {
        method: upper,
        headers: headers,
        body: hasBody ? JSON.stringify(opts.body) : undefined,
        credentials: "same-origin",
        cache: "no-store"
      });
    } catch (networkFailure) {
      const error = new ApiError(0, null, "");
      error.network = true;
      error.message = NETWORK_ERROR_TEXT;
      throw error;
    }
    const contentType = response.headers.get("Content-Type") || "";
    let rawText = "";
    if (response.status !== 204) {
      try {
        rawText = await response.text();
      } catch (readFailure) {
        rawText = "";
      }
    }
    let payload = null;
    if (rawText && contentType.toLowerCase().indexOf("application/json") !== -1) {
      try {
        payload = JSON.parse(rawText);
      } catch (parseFailure) {
        payload = null;
      }
    }
    if (!response.ok) {
      const error = new ApiError(response.status, payload, rawText);
      if (response.status === 401 && opts.redirectOn401 !== false) {
        if (window.location.pathname !== "/login") {
          window.location.assign("/login");
        }
      }
      throw error;
    }
    return {
      status: response.status,
      data: payload,
      text: rawText,
      contentType: contentType
    };
  }

  async function json(method, url, body, options) {
    const opts = Object.assign({}, options || {});
    if (body !== undefined) {
      opts.body = body;
    }
    const result = await request(method, url, opts);
    return result.data;
  }

  const timeFormatter = new Intl.DateTimeFormat("ru-RU", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit"
  });

  function formatTime(iso) {
    if (!iso) {
      return "—";
    }
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) {
      return "—";
    }
    return timeFormatter.format(date);
  }

  function pad2(value) {
    return String(value).padStart(2, "0");
  }

  function toUtcIso(date) {
    return date.toISOString().slice(0, 19) + "Z";
  }

  function utcIsoDaysAgo(days, now) {
    const base = now instanceof Date ? now : new Date();
    return toUtcIso(new Date(base.getTime() - days * 86400000));
  }

  function localInputValue(date) {
    const value = date instanceof Date ? date : new Date();
    return (
      value.getFullYear() +
      "-" +
      pad2(value.getMonth() + 1) +
      "-" +
      pad2(value.getDate()) +
      "T" +
      pad2(value.getHours()) +
      ":" +
      pad2(value.getMinutes())
    );
  }

  function parseLocalInput(value) {
    if (!value) {
      return null;
    }
    const date = new Date(value);
    if (Number.isNaN(date.getTime())) {
      return null;
    }
    return toUtcIso(date);
  }

  function stateLabel(state) {
    if (state === "UP") {
      return "Доступна";
    }
    if (state === "DOWN") {
      return "Недоступна";
    }
    return "Нет данных";
  }

  function stateClass(state) {
    if (state === "UP") {
      return "badge badge-up";
    }
    if (state === "DOWN") {
      return "badge badge-down";
    }
    return "badge badge-unknown";
  }

  function kindLabel(kind) {
    if (kind === "dns") {
      return "DNS";
    }
    if (kind === "icmp") {
      return "ICMP";
    }
    if (kind === "tcp") {
      return "TCP";
    }
    if (kind === "http") {
      return "HTTP(S)";
    }
    if (kind === "run") {
      return "Прогон";
    }
    return kind || "—";
  }

  function roleLabel(role) {
    return role === "admin" ? "Администратор" : "Наблюдатель";
  }

  function probeStatusLabel(status) {
    if (status === "success") {
      return "успех";
    }
    if (status === "timeout") {
      return "таймаут";
    }
    if (status === "refused") {
      return "соединение отклонено";
    }
    if (status === "dns_error") {
      return "ошибка DNS";
    }
    if (status === "http_error") {
      return "ошибка HTTP";
    }
    if (status === "content_mismatch") {
      return "несовпадение содержимого";
    }
    if (status === "error") {
      return "ошибка";
    }
    return status || "—";
  }

  function formatNumber(value, digits) {
    if (value === null || value === undefined) {
      return "—";
    }
    const number = Number(value);
    if (!Number.isFinite(number)) {
      return "—";
    }
    const precision = digits === undefined ? 1 : digits;
    return number.toFixed(precision);
  }

  function formatPercent(value) {
    if (value === null || value === undefined) {
      return "Нет данных";
    }
    const number = Number(value);
    if (!Number.isFinite(number)) {
      return "Нет данных";
    }
    return number.toFixed(2) + " %";
  }

  function formatDuration(seconds) {
    if (seconds === null || seconds === undefined) {
      return "—";
    }
    const total = Math.max(0, Math.round(Number(seconds)));
    if (!Number.isFinite(total)) {
      return "—";
    }
    const hours = Math.floor(total / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    const secs = total % 60;
    if (hours > 0) {
      return hours + " ч " + minutes + " мин " + secs + " с";
    }
    if (minutes > 0) {
      return minutes + " мин " + secs + " с";
    }
    return secs + " с";
  }

  window.MonitorApi = {
    ApiError: ApiError,
    NETWORK_ERROR_TEXT: NETWORK_ERROR_TEXT,
    request: request,
    json: json,
    getCsrfToken: getCsrfToken,
    setCsrfToken: setCsrfToken,
    getMeta: getMeta,
    formatTime: formatTime,
    toUtcIso: toUtcIso,
    utcIsoDaysAgo: utcIsoDaysAgo,
    localInputValue: localInputValue,
    parseLocalInput: parseLocalInput,
    stateLabel: stateLabel,
    stateClass: stateClass,
    kindLabel: kindLabel,
    roleLabel: roleLabel,
    probeStatusLabel: probeStatusLabel,
    formatNumber: formatNumber,
    formatPercent: formatPercent,
    formatDuration: formatDuration
  };
})();
