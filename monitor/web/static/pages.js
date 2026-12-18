"use strict";

/* Единая константа интервала автообновления, миллисекунды. */
const REFRESH_INTERVAL_MS = 5000;

(function () {
  const api = window.MonitorApi;
  const charts = window.MonitorCharts;

  const TEXT_LOADING = "Загрузка…";
  const TEXT_FORBIDDEN = "Недостаточно прав";
  const TEXT_NO_DATA = "Нет данных";
  const TEXT_EMPTY_TARGETS = "Целей пока нет";
  const TEXT_EMPTY_INCIDENTS = "Инцидентов не найдено";
  const TEXT_EMPTY_RUNS = "Прогонов пока нет";
  const TEXT_EMPTY_USERS = "Пользователей нет";
  const TEXT_NETWORK = "Нет связи с сервером. Повторная попытка…";

  // ------------------------------------------------------------------
  // Вспомогательные функции DOM: только createElement и textContent
  // ------------------------------------------------------------------
  function byId(id) {
    return document.getElementById(id);
  }

  function clear(node) {
    if (!node) {
      return;
    }
    while (node.firstChild) {
      node.removeChild(node.firstChild);
    }
  }

  function h(tag, attributes) {
    const node = document.createElement(tag);
    if (attributes) {
      const keys = Object.keys(attributes);
      for (const key of keys) {
        const value = attributes[key];
        if (value === null || value === undefined || value === false) {
          continue;
        }
        if (key === "text") {
          node.textContent = String(value);
        } else if (key === "class") {
          node.className = String(value);
        } else if (value === true) {
          node.setAttribute(key, "");
        } else {
          node.setAttribute(key, String(value));
        }
      }
    }
    for (let index = 2; index < arguments.length; index += 1) {
      const child = arguments[index];
      if (child === null || child === undefined || child === false) {
        continue;
      }
      if (Array.isArray(child)) {
        for (const item of child) {
          if (item === null || item === undefined || item === false) {
            continue;
          }
          if (item && item.nodeType) {
            node.appendChild(item);
          } else {
            node.appendChild(document.createTextNode(String(item)));
          }
        }
      } else if (child && child.nodeType) {
        node.appendChild(child);
      } else {
        node.appendChild(document.createTextNode(String(child)));
      }
    }
    return node;
  }

  function setHidden(target, hidden) {
    const element = typeof target === "string" ? byId(target) : target;
    if (element) {
      element.hidden = !!hidden;
    }
  }

  function setText(id, value) {
    const element = byId(id);
    if (element) {
      element.textContent = String(value);
    }
  }

  function showBanner(message) {
    const banner = byId("banner");
    if (banner) {
      banner.textContent = String(message);
      banner.hidden = false;
    }
  }

  function clearBanner() {
    const banner = byId("banner");
    if (banner) {
      banner.textContent = "";
      banner.hidden = true;
    }
  }

  function setStale(stale) {
    setHidden("stale-note", !stale);
  }

  function setLoading(visible) {
    setHidden("state-loading", !visible);
  }

  function clearErrorState() {
    const element = byId("state-error");
    if (element) {
      element.textContent = "";
      element.hidden = true;
    }
  }

  function setErrorState(message) {
    setLoading(false);
    setHidden("state-forbidden", true);
    const element = byId("state-error");
    if (element) {
      element.textContent = message || "Ошибка загрузки данных";
      element.hidden = false;
    }
  }

  function setForbiddenState() {
    setLoading(false);
    clearErrorState();
    setHidden("state-empty", true);
    setHidden("state-forbidden", false);
  }

  function handleLoadError(error, options) {
    const opts = options || {};
    if (!error) {
      return;
    }
    if (error.status === 401) {
      return;
    }
    if (error.status === 403) {
      clearBanner();
      setStale(false);
      setForbiddenState();
      if (typeof opts.hideContent === "function") {
        opts.hideContent();
      }
      return;
    }
    if (!error.status || error.network) {
      showBanner(TEXT_NETWORK);
      if (opts.hasData) {
        setStale(true);
      } else {
        setLoading(false);
        setErrorState(TEXT_NETWORK);
      }
      return;
    }
    showBanner(error.message || "Ошибка загрузки данных");
    if (opts.hasData) {
      setStale(true);
    } else {
      setLoading(false);
      setErrorState(error.message || "Ошибка загрузки данных");
    }
  }

  function clearFieldErrors(form) {
    if (!form) {
      return;
    }
    const elements = form.querySelectorAll(".field-error");
    for (const element of elements) {
      element.textContent = "";
    }
  }

  function setFieldError(form, field, message) {
    if (!form) {
      return;
    }
    const element = form.querySelector('[data-error-for="' + field + '"]');
    if (element) {
      element.textContent = message || "";
    }
  }

  function showFormMessage(target, message) {
    const element = typeof target === "string" ? byId(target) : target;
    if (!element) {
      return;
    }
    element.textContent = message || "";
    element.hidden = !message;
  }

  // ------------------------------------------------------------------
  // Сессия и права
  // ------------------------------------------------------------------
  const sessionState = { user: null, loaded: false };

  function isAdmin() {
    return !!(sessionState.user && sessionState.user.role === "admin");
  }

  function applySessionUser(user) {
    sessionState.user = user || null;
    sessionState.loaded = true;
    const admin = isAdmin();
    const nodes = document.querySelectorAll("[data-admin-only]");
    for (const node of nodes) {
      node.hidden = !admin;
    }
    const currentUser = document.querySelector(".current-user");
    if (currentUser && user && user.username) {
      currentUser.textContent = String(user.username);
    }
  }

  async function loadSession() {
    if (sessionState.loaded) {
      return sessionState.user;
    }
    try {
      const data = await api.json("GET", "/api/auth/session");
      if (data && data.csrf_token) {
        api.setCsrfToken(data.csrf_token);
      }
      applySessionUser(data ? data.user : null);
      return sessionState.user;
    } catch (error) {
      if (error && error.status === 401) {
        return null;
      }
      throw error;
    }
  }

  function bindLogout() {
    const button = byId("logout-button");
    if (!button) {
      return;
    }
    button.addEventListener("click", async function () {
      button.disabled = true;
      try {
        await api.request("POST", "/api/auth/logout", { redirectOn401: false });
      } catch (error) {
        // Сессия могла истечь — в любом случае переходим на страницу входа.
      }
      window.location.assign("/login");
    });
  }

  // ------------------------------------------------------------------
  // Периодическое обновление с паузой при скрытой вкладке
  // ------------------------------------------------------------------
  function createPoller(loadFunction) {
    let timer = null;
    let busy = false;
    let stopped = false;
    let started = false;

    async function tick(initial) {
      if (stopped || document.hidden || busy) {
        return;
      }
      busy = true;
      try {
        await loadFunction({ initial: !!initial });
      } catch (error) {
        // Ошибки загрузки обрабатываются внутри loadFunction.
      } finally {
        busy = false;
      }
      schedule();
    }

    function schedule() {
      if (stopped || document.hidden) {
        return;
      }
      if (timer !== null) {
        clearTimeout(timer);
      }
      timer = setTimeout(function () {
        timer = null;
        tick(false);
      }, REFRESH_INTERVAL_MS);
    }

    function start() {
      stopped = false;
      started = true;
      tick(true);
    }

    function stop() {
      stopped = true;
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
    }

    function refreshNow() {
      if (stopped) {
        start();
        return;
      }
      if (timer !== null) {
        clearTimeout(timer);
        timer = null;
      }
      if (!document.hidden) {
        if (!busy) {
          tick(false);
        } else {
          schedule();
        }
      }
    }

    document.addEventListener("visibilitychange", function () {
      if (!started) {
        return;
      }
      if (document.hidden) {
        if (timer !== null) {
          clearTimeout(timer);
          timer = null;
        }
      } else if (!stopped) {
        if (timer !== null) {
          clearTimeout(timer);
          timer = null;
        }
        if (!busy) {
          tick(false);
        } else {
          schedule();
        }
      }
    });

    return { start: start, stop: stop, refreshNow: refreshNow };
  }

  // ------------------------------------------------------------------
  // Страница входа
  // ------------------------------------------------------------------
  function initLoginPage() {
    const form = byId("login-form");
    if (!form) {
      return;
    }
    const formError = byId("form-error");
    const usernameInput = byId("username");
    const passwordInput = byId("password");
    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      clearFieldErrors(form);
      showFormMessage(formError, "");
      const username = usernameInput.value.trim();
      const password = passwordInput.value;
      let valid = true;
      if (!username) {
        setFieldError(form, "username", "Введите логин");
        valid = false;
      }
      if (!password) {
        setFieldError(form, "password", "Введите пароль");
        valid = false;
      }
      if (!valid) {
        return;
      }
      const button = byId("login-button");
      if (button) {
        button.disabled = true;
      }
      try {
        await api.request("POST", "/api/auth/login", {
          body: { username: username, password: password },
          redirectOn401: false
        });
        window.location.assign("/summary");
      } catch (error) {
        if (error.status === 401) {
          showFormMessage(formError, error.message || "Неверный логин или пароль");
        } else if (error.status === 400 && error.field) {
          setFieldError(form, error.field, error.message || "Неверное значение");
        } else if (error.status === 429) {
          showFormMessage(
            formError,
            error.message || "Слишком много неудачных попыток входа. Повторите попытку позже."
          );
        } else if (error.status === 403) {
          showFormMessage(
            formError,
            error.message || "Не удалось проверить защиту формы. Обновите страницу."
          );
        } else if (!error.status || error.network) {
          showFormMessage(formError, TEXT_NETWORK);
        } else {
          showFormMessage(formError, error.message || "Не удалось выполнить вход");
        }
      } finally {
        if (button) {
          button.disabled = false;
        }
      }
    });
  }

  // ------------------------------------------------------------------
  // Сводка состояний
  // ------------------------------------------------------------------
  function initSummaryPage() {
    const tbody = byId("targets-body");
    if (!tbody) {
      return;
    }
    let hasData = false;

    function renderTargets(items) {
      clear(tbody);
      for (const item of items) {
        const nameLink = h(
          "a",
          { href: "/targets/" + encodeURIComponent(String(item.id)) },
          String(item.name || "Без имени")
        );
        const badge = h(
          "span",
          { class: api.stateClass(item.state) },
          api.stateLabel(item.state)
        );
        if (item.enabled === false) {
          badge.appendChild(document.createTextNode(" (отключена)"));
        }
        const responseText =
          item.last_response_ms === null || item.last_response_ms === undefined
            ? "—"
            : api.formatNumber(item.last_response_ms, 1) + " мс";
        tbody.appendChild(
          h(
            "tr",
            null,
            h("td", null, nameLink),
            h("td", null, String(item.address || "")),
            h("td", null, badge),
            h("td", null, item.last_run_at ? api.formatTime(item.last_run_at) : TEXT_NO_DATA),
            h("td", null, responseText)
          )
        );
      }
    }

    async function load() {
      try {
        await loadSession();
        const data = await api.json("GET", "/api/targets?include_disabled=true");
        const items = data && Array.isArray(data.items) ? data.items : [];
        renderTargets(items);
        hasData = true;
        clearBanner();
        setStale(false);
        setLoading(false);
        clearErrorState();
        setHidden("state-forbidden", true);
        setHidden("state-empty", items.length > 0);
        setHidden("targets-container", items.length === 0);
        const adminNodes = document.querySelectorAll("[data-admin-only]");
        for (const node of adminNodes) {
          node.hidden = !isAdmin();
        }
      } catch (error) {
        handleLoadError(error, {
          hasData: hasData,
          hideContent: function () {
            setHidden("targets-container", true);
          }
        });
      }
    }

    createPoller(load).start();
  }

  // ------------------------------------------------------------------
  // Общие строки таблиц
  // ------------------------------------------------------------------
  function buildRunRow(run) {
    const resultBadge = h(
      "span",
      { class: run.success ? "badge badge-up" : "badge badge-down" },
      run.success ? "Успех" : "Неудача"
    );
    const probes = Array.isArray(run.probes) ? run.probes : [];
    const probesText = probes
      .map(function (probe) {
        return api.kindLabel(probe.kind) + ": " + api.probeStatusLabel(probe.status);
      })
      .join("; ");
    const causeText = run.failure_kind
      ? api.kindLabel(run.failure_kind) + ": " + api.probeStatusLabel(run.failure_status)
      : "—";
    return h(
      "tr",
      null,
      h("td", null, api.formatTime(run.started_at)),
      h("td", null, resultBadge),
      h("td", null, api.formatNumber(run.duration_ms, 1) + " мс"),
      h("td", null, causeText),
      h("td", null, probesText || "—")
    );
  }

  function buildIncidentRow(incident, includeTargetName) {
    const closedText = incident.is_open
      ? "открыт"
      : incident.closed_at
      ? api.formatTime(incident.closed_at)
      : "—";
    const durationText = incident.is_open ? "—" : api.formatDuration(incident.duration_s);
    const reasonText =
      api.kindLabel(incident.reason_kind) +
      ": " +
      api.probeStatusLabel(incident.reason_status) +
      (incident.reason_details ? " — " + String(incident.reason_details) : "");
    const cells = [];
    if (includeTargetName) {
      cells.push(h("td", null, String(incident.target_name || "—")));
    }
    cells.push(h("td", null, api.formatTime(incident.opened_at)));
    cells.push(h("td", null, closedText));
    cells.push(h("td", null, durationText));
    cells.push(h("td", null, reasonText));
    return h.apply(null, ["tr", null].concat(cells));
  }

  // ------------------------------------------------------------------
  // Страница цели
  // ------------------------------------------------------------------
  function renderAvailabilityCard(containerId, title, report) {
    const box = byId(containerId);
    if (!box) {
      return;
    }
    clear(box);
    box.appendChild(h("h3", null, title));
    if (
      !report ||
      report.no_data ||
      report.availability_pct === null ||
      report.availability_pct === undefined
    ) {
      box.appendChild(h("p", { class: "state-no-data" }, TEXT_NO_DATA));
      return;
    }
    box.appendChild(
      h("p", { class: "availability-value" }, api.formatPercent(report.availability_pct))
    );
    box.appendChild(
      h(
        "p",
        { class: "muted" },
        "Успешных прогонов: " +
          String(report.successful_runs) +
          " из " +
          String(report.total_runs)
      )
    );
    box.appendChild(
      h(
        "p",
        { class: "muted" },
        "Цель SLO " +
          api.formatPercent(report.slo_target_pct) +
          ": " +
          (report.meets_slo ? "выполнена" : "не выполнена")
      )
    );
    const stats = report.response_time;
    if (stats && stats.count > 0) {
      box.appendChild(
        h(
          "p",
          { class: "muted" },
          "Среднее " +
            api.formatNumber(stats.avg_ms, 1) +
            " мс, мин " +
            api.formatNumber(stats.min_ms, 1) +
            " мс, макс " +
            api.formatNumber(stats.max_ms, 1) +
            " мс, p95 " +
            api.formatNumber(stats.p95_ms, 1) +
            " мс"
        )
      );
    } else {
      box.appendChild(h("p", { class: "muted" }, "Статистика времени ответа: нет данных"));
    }
    if (report.kind_used) {
      box.appendChild(
        h("p", { class: "muted" }, "Вид проверки: " + api.kindLabel(report.kind_used))
      );
    }
    if (Array.isArray(report.no_data_intervals) && report.no_data_intervals.length > 0) {
      box.appendChild(
        h(
          "p",
          { class: "muted" },
          "Простой монитора: " + String(report.no_data_intervals.length) + " интервал(ов)"
        )
      );
    }
  }

  function initTargetPage() {
    const targetId = document.body.dataset.targetId || "";
    const detailsList = byId("target-details");
    if (!targetId || !detailsList) {
      return;
    }
    const targetUrl = "/api/targets/" + encodeURIComponent(targetId);
    let hasData = false;
    let currentTarget = null;

    function appendDetail(label, value) {
      detailsList.appendChild(h("dt", null, label));
      const dd = h("dd");
      if (value && value.nodeType) {
        dd.appendChild(value);
      } else {
        dd.textContent = value === null || value === undefined ? "—" : String(value);
      }
      detailsList.appendChild(dd);
    }

    function showActionError(message) {
      showFormMessage("action-error", message);
    }

    function renderTarget(target, av1, av7, av30, chart, incidentsPage, runs) {
      const title = byId("target-title");
      if (title) {
        title.textContent = "Цель: " + String(target.name || "Без имени");
      }
      clear(detailsList);
      const stateBadge = h(
        "span",
        { class: api.stateClass(target.state) },
        api.stateLabel(target.state)
      );
      let failureText = "—";
      if (target.last_failure) {
        failureText =
          api.kindLabel(target.last_failure.kind) +
          ": " +
          api.probeStatusLabel(target.last_failure.status);
      }
      const checks = Array.isArray(target.checks) ? target.checks : [];
      appendDetail("Адрес", String(target.address || ""));
      appendDetail("Порт", String(target.port));
      appendDetail("Виды проверок", checks.map(api.kindLabel).join(", ") || "—");
      appendDetail("Интервал", String(target.interval_s) + " с");
      appendDetail("Таймаут", String(target.timeout_s) + " с");
      appendDetail(
        "Пороги N / M",
        String(target.failure_threshold) + " / " + String(target.recovery_threshold)
      );
      appendDetail("Ожидаемая подстрока", target.expected_substring || "—");
      appendDetail("Запрещённая подстрока", target.forbidden_substring || "—");
      appendDetail("Состояние", stateBadge);
      appendDetail(
        "Последняя проверка",
        target.last_run_at ? api.formatTime(target.last_run_at) : TEXT_NO_DATA
      );
      appendDetail(
        "Время ответа",
        target.last_response_ms === null || target.last_response_ms === undefined
          ? "—"
          : api.formatNumber(target.last_response_ms, 1) + " мс"
      );
      appendDetail("Последняя ошибка", failureText);
      appendDetail("Успешных подряд", String(target.consecutive_successes));
      appendDetail("Неудач подряд", String(target.consecutive_failures));
      appendDetail("Включена", target.enabled ? "Да" : "Нет");
      appendDetail(
        "Открытый инцидент",
        target.open_incident_id === null || target.open_incident_id === undefined
          ? "нет"
          : String(target.open_incident_id)
      );

      const editLink = byId("edit-link");
      if (editLink) {
        editLink.setAttribute("href", "/targets/" + encodeURIComponent(targetId) + "/edit");
      }
      const toggleButton = byId("toggle-enabled");
      if (toggleButton) {
        toggleButton.textContent = target.enabled ? "Отключить" : "Включить";
      }
      const exportLink = byId("export-csv");
      if (exportLink) {
        const now = new Date();
        const from30 = api.utcIsoDaysAgo(30, now);
        const to = api.toUtcIso(now);
        exportLink.setAttribute(
          "href",
          targetUrl +
            "/history.csv?from=" +
            encodeURIComponent(from30) +
            "&to=" +
            encodeURIComponent(to)
        );
      }

      renderAvailabilityCard("avail-24h", "За 24 часа", av1);
      renderAvailabilityCard("avail-7d", "За 7 суток", av7);
      renderAvailabilityCard("avail-30d", "За 30 суток", av30);

      if (charts && typeof charts.renderResponseChart === "function") {
        charts.renderResponseChart(byId("chart-container"), chart);
      }

      const runsBody = byId("runs-body");
      if (runsBody) {
        clear(runsBody);
        for (const run of runs) {
          runsBody.appendChild(buildRunRow(run));
        }
        setHidden("runs-empty", runs.length > 0);
        setHidden("runs-table-wrap", runs.length === 0);
      }

      const incidentsBody = byId("target-incidents-body");
      if (incidentsBody) {
        clear(incidentsBody);
        const incidents =
          incidentsPage && Array.isArray(incidentsPage.items) ? incidentsPage.items : [];
        for (const incident of incidents) {
          incidentsBody.appendChild(buildIncidentRow(incident, false));
        }
        setHidden("incidents-empty", incidents.length > 0);
        setHidden("target-incidents-wrap", incidents.length === 0);
      }
    }

    async function load() {
      try {
        await loadSession();
        const now = new Date();
        const to = api.toUtcIso(now);
        const from1 = api.utcIsoDaysAgo(1, now);
        const from7 = api.utcIsoDaysAgo(7, now);
        const from30 = api.utcIsoDaysAgo(30, now);
        const period = function (from) {
          return "?from=" + encodeURIComponent(from) + "&to=" + encodeURIComponent(to);
        };
        const results = await Promise.all([
          api.json("GET", targetUrl),
          api.json("GET", targetUrl + "/availability" + period(from1)),
          api.json("GET", targetUrl + "/availability" + period(from7)),
          api.json("GET", targetUrl + "/availability" + period(from30)),
          api.json("GET", targetUrl + "/chart" + period(from30)),
          api.json(
            "GET",
            "/api/incidents?target_id=" +
              encodeURIComponent(targetId) +
              "&from=" +
              encodeURIComponent(from30) +
              "&to=" +
              encodeURIComponent(to) +
              "&limit=20&offset=0"
          ),
          api.json("GET", targetUrl + "/history" + period(from1) + "&limit=1&offset=0")
        ]);
        const target = results[0];
        const av1 = results[1];
        const av7 = results[2];
        const av30 = results[3];
        const chart = results[4];
        const incidentsPage = results[5];
        const historyFirst = results[6];
        let runs = [];
        if (historyFirst && historyFirst.total > 0) {
          const offset = Math.max(0, historyFirst.total - 20);
          const page = await api.json(
            "GET",
            targetUrl + "/history" + period(from1) + "&limit=20&offset=" + offset
          );
          runs = page && Array.isArray(page.items) ? page.items.slice().reverse() : [];
        }
        currentTarget = target;
        renderTarget(target, av1, av7, av30, chart, incidentsPage, runs);
        hasData = true;
        clearBanner();
        setStale(false);
        setLoading(false);
        clearErrorState();
        setHidden("state-forbidden", true);
        setHidden("target-content", false);
      } catch (error) {
        handleLoadError(error, {
          hasData: hasData,
          hideContent: function () {
            setHidden("target-content", true);
          }
        });
      }
    }

    const toggleButton = byId("toggle-enabled");
    if (toggleButton) {
      toggleButton.addEventListener("click", async function () {
        if (!currentTarget) {
          return;
        }
        const action = currentTarget.enabled ? "/disable" : "/enable";
        try {
          await api.request("POST", targetUrl + action);
          showActionError("");
          await load();
        } catch (error) {
          showActionError(error.message || "Не удалось изменить состояние цели");
        }
      });
    }
    const deleteButton = byId("delete-target");
    if (deleteButton) {
      deleteButton.addEventListener("click", async function () {
        if (!window.confirm("Удалить цель и всю её историю?")) {
          return;
        }
        try {
          await api.request("DELETE", targetUrl);
          window.location.assign("/summary");
        } catch (error) {
          showActionError(error.message || "Не удалось удалить цель");
        }
      });
    }

    createPoller(load).start();
  }

  // ------------------------------------------------------------------
  // Форма цели
  // ------------------------------------------------------------------
  function initTargetFormPage() {
    const form = byId("target-form");
    if (!form) {
      return;
    }
    const mode = document.body.dataset.mode || "new";
    const targetId = document.body.dataset.targetId || "";
    const formError = byId("form-error");

    function fillTargetForm(target) {
      byId("name").value = target.name || "";
      byId("address").value = target.address || "";
      byId("port").value = String(target.port);
      const checks = Array.isArray(target.checks) ? target.checks : [];
      for (const kind of ["dns", "icmp", "tcp", "http"]) {
        const box = byId("check-" + kind);
        if (box) {
          box.checked = checks.indexOf(kind) !== -1;
        }
      }
      byId("interval_s").value = String(target.interval_s);
      byId("timeout_s").value = String(target.timeout_s);
      byId("failure_threshold").value = String(target.failure_threshold);
      byId("recovery_threshold").value = String(target.recovery_threshold);
      byId("expected_substring").value = target.expected_substring || "";
      byId("forbidden_substring").value = target.forbidden_substring || "";
      byId("enabled").checked = !!target.enabled;
    }

    function parseNumber(raw) {
      const text = String(raw).trim().replace(",", ".");
      if (text === "") {
        return null;
      }
      const value = Number(text);
      return Number.isFinite(value) ? value : null;
    }

    function parseInteger(raw) {
      const text = String(raw).trim();
      if (!/^\d+$/.test(text)) {
        return null;
      }
      return Number(text);
    }

    function collectAndValidate() {
      const errors = {};
      const name = byId("name").value.trim();
      if (!name) {
        errors.name = "Введите имя цели";
      } else if (name.length > 100) {
        errors.name = "Имя не должно превышать 100 символов";
      } else if (/[\u0000-\u001f\u007f]/.test(name)) {
        errors.name = "Имя не должно содержать управляющих символов";
      }

      const address = byId("address").value.trim();
      if (!address) {
        errors.address = "Введите адрес цели";
      } else if (address.length > 255) {
        errors.address = "Адрес не должен превышать 255 символов";
      } else if (/\s/.test(address)) {
        errors.address = "Адрес не должен содержать пробелов";
      } else if (address.indexOf("://") !== -1 && !/^https?:\/\/\S+$/i.test(address)) {
        errors.address = "Адрес должен начинаться с http или https и содержать хост";
      }

      const port = parseInteger(byId("port").value);
      if (port === null || port < 1 || port > 65535) {
        errors.port = "Порт должен быть целым числом от 1 до 65535";
      }

      const checks = ["dns", "icmp", "tcp", "http"].filter(function (kind) {
        const box = byId("check-" + kind);
        return !!(box && box.checked);
      });
      if (checks.length === 0) {
        errors.checks = "Выберите хотя бы один вид проверки";
      }

      const interval = parseNumber(byId("interval_s").value);
      if (interval === null) {
        errors.interval_s = "Интервал должен быть числом";
      } else if (interval < 5) {
        errors.interval_s = "Интервал должен быть не меньше 5 с";
      } else if (interval > 86400) {
        errors.interval_s = "Интервал должен быть не больше 86400 с";
      }

      const timeout = parseNumber(byId("timeout_s").value);
      if (timeout === null) {
        errors.timeout_s = "Таймаут должен быть числом";
      } else if (timeout <= 0) {
        errors.timeout_s = "Таймаут должен быть больше 0 с";
      } else if (timeout > 300) {
        errors.timeout_s = "Таймаут должен быть не больше 300 с";
      }

      const failureThreshold = parseInteger(byId("failure_threshold").value);
      if (failureThreshold === null || failureThreshold < 1 || failureThreshold > 100) {
        errors.failure_threshold = "Порог N должен быть целым числом от 1 до 100";
      }

      const recoveryThreshold = parseInteger(byId("recovery_threshold").value);
      if (recoveryThreshold === null || recoveryThreshold < 1 || recoveryThreshold > 100) {
        errors.recovery_threshold = "Порог M должен быть целым числом от 1 до 100";
      }

      const expected = byId("expected_substring").value;
      if (expected.length > 256) {
        errors.expected_substring = "Строка должна содержать не более 256 символов";
      }
      const forbidden = byId("forbidden_substring").value;
      if (forbidden.length > 256) {
        errors.forbidden_substring = "Строка должна содержать не более 256 символов";
      }

      const payload = {
        name: name,
        address: address,
        port: port,
        checks: checks,
        interval_s: interval,
        timeout_s: timeout,
        failure_threshold: failureThreshold,
        recovery_threshold: recoveryThreshold,
        expected_substring: expected === "" ? null : expected,
        forbidden_substring: forbidden === "" ? null : forbidden,
        enabled: !!byId("enabled").checked
      };
      return { errors: errors, payload: payload };
    }

    async function initForm() {
      try {
        await loadSession();
        if (!isAdmin()) {
          setForbiddenState();
          form.hidden = true;
          return;
        }
        if (mode === "edit" && targetId) {
          const target = await api.json("GET", "/api/targets/" + encodeURIComponent(targetId));
          fillTargetForm(target);
        }
        setLoading(false);
        clearErrorState();
        setHidden("state-forbidden", true);
        form.hidden = false;
      } catch (error) {
        handleLoadError(error, {
          hasData: false,
          hideContent: function () {
            form.hidden = true;
          }
        });
      }
    }

    form.addEventListener("submit", async function (event) {
      event.preventDefault();
      clearFieldErrors(form);
      showFormMessage(formError, "");
      const result = collectAndValidate();
      const errorFields = Object.keys(result.errors);
      if (errorFields.length > 0) {
        for (const field of errorFields) {
          setFieldError(form, field, result.errors[field]);
        }
        return;
      }
      const button = byId("submit-button");
      if (button) {
        button.disabled = true;
      }
      try {
        const isEdit = mode === "edit" && targetId !== "";
        const url = isEdit
          ? "/api/targets/" + encodeURIComponent(targetId)
          : "/api/targets";
        const method = isEdit ? "PUT" : "POST";
        const saved = await api.json(method, url, result.payload, { redirectOn401: true });
        const savedId = saved && saved.id ? saved.id : targetId;
        window.location.assign("/targets/" + encodeURIComponent(String(savedId)));
      } catch (error) {
        if (error.status === 400) {
          if (error.field) {
            setFieldError(form, error.field, error.message || "Неверное значение");
          } else {
            showFormMessage(formError, error.message || "Неверные данные");
          }
        } else if (error.status === 403) {
          showFormMessage(formError, error.message || TEXT_FORBIDDEN);
        } else if (error.status === 404) {
          showFormMessage(formError, error.message || "Цель не найдена");
        } else if (error.status === 401) {
          // Перенаправление на /login выполнено в api.js.
        } else if (!error.status || error.network) {
          showFormMessage(formError, TEXT_NETWORK);
        } else {
          showFormMessage(formError, error.message || "Не удалось сохранить цель");
        }
      } finally {
        if (button) {
          button.disabled = false;
        }
      }
    });

    initForm();
  }

  // ------------------------------------------------------------------
  // Журнал инцидентов
  // ------------------------------------------------------------------
  function initIncidentsPage() {
    const tbody = byId("incidents-body");
    if (!tbody) {
      return;
    }
    const targetSelect = byId("filter-target");
    const statusSelect = byId("filter-status");
    const fromInput = byId("filter-from");
    const toInput = byId("filter-to");
    const filtersError = byId("filters-error");
    let targetsLoaded = false;
    let hasData = false;

    function setDefaultRange() {
      const now = new Date();
      fromInput.value = api.localInputValue(new Date(now.getTime() - 86400000));
      toInput.value = api.localInputValue(now);
    }

    if (!fromInput.value && !toInput.value) {
      setDefaultRange();
    }

    function fillTargetOptions(items) {
      const selected = targetSelect.value;
      clear(targetSelect);
      targetSelect.appendChild(h("option", { value: "" }, "Все цели"));
      for (const item of items) {
        const label =
          String(item.name || "Без имени") + (item.enabled === false ? " (отключена)" : "");
        targetSelect.appendChild(h("option", { value: String(item.id) }, label));
      }
      if (selected) {
        targetSelect.value = selected;
      }
      if (targetSelect.selectedIndex === -1) {
        targetSelect.selectedIndex = 0;
      }
    }

    function render(data) {
      const items = data && Array.isArray(data.items) ? data.items : [];
      clear(tbody);
      for (const incident of items) {
        tbody.appendChild(buildIncidentRow(incident, true));
      }
      setHidden("incidents-container", items.length === 0);
      setHidden("state-empty", items.length > 0);
      const total = data && typeof data.total === "number" ? data.total : items.length;
      setText(
        "incidents-summary",
        "Показано " + items.length + " из " + total + " (сначала новые)"
      );
      setLoading(false);
      clearErrorState();
      setHidden("state-forbidden", true);
    }

    async function load() {
      try {
        await loadSession();
        if (!targetsLoaded) {
          const targetsData = await api.json("GET", "/api/targets?include_disabled=true");
          fillTargetOptions(targetsData && Array.isArray(targetsData.items) ? targetsData.items : []);
          targetsLoaded = true;
        }
        const params = [];
        if (targetSelect.value) {
          params.push("target_id=" + encodeURIComponent(targetSelect.value));
        }
        params.push("status=" + encodeURIComponent(statusSelect.value || "all"));
        let queryError = "";
        if (fromInput.value) {
          const fromUtc = api.parseLocalInput(fromInput.value);
          if (!fromUtc) {
            queryError = "Поле «С»: некорректная дата и время";
          } else {
            params.push("from=" + encodeURIComponent(fromUtc));
          }
        }
        if (toInput.value) {
          const toUtc = api.parseLocalInput(toInput.value);
          if (!toUtc) {
            queryError = "Поле «По»: некорректная дата и время";
          } else {
            params.push("to=" + encodeURIComponent(toUtc));
          }
        }
        if (queryError) {
          showFormMessage(filtersError, queryError);
          setLoading(false);
          return;
        }
        params.push("limit=100");
        params.push("offset=0");
        let data;
        try {
          data = await api.json("GET", "/api/incidents?" + params.join("&"));
        } catch (requestError) {
          if (requestError.status === 400) {
            showFormMessage(
              filtersError,
              requestError.message || "Неверные параметры фильтра"
            );
            setLoading(false);
            return;
          }
          throw requestError;
        }
        showFormMessage(filtersError, "");
        render(data);
        hasData = true;
        clearBanner();
        setStale(false);
        setLoading(false);
      } catch (error) {
        handleLoadError(error, {
          hasData: hasData,
          hideContent: function () {
            setHidden("incidents-container", true);
          }
        });
      }
    }

    const poller = createPoller(load);
    const form = byId("incidents-filters");
    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        showFormMessage(filtersError, "");
        poller.refreshNow();
      });
    }
    const resetButton = byId("filter-reset");
    if (resetButton) {
      resetButton.addEventListener("click", function () {
        targetSelect.value = "";
        statusSelect.value = "all";
        setDefaultRange();
        showFormMessage(filtersError, "");
        poller.refreshNow();
      });
    }
    statusSelect.addEventListener("change", function () {
      poller.refreshNow();
    });
    targetSelect.addEventListener("change", function () {
      poller.refreshNow();
    });
    poller.start();
  }

  // ------------------------------------------------------------------
  // Пользователи (только администратор)
  // ------------------------------------------------------------------
  function initUsersPage() {
    const tbody = byId("users-body");
    if (!tbody) {
      return;
    }
    let usersCache = [];
    const usersError = byId("users-error");
    const createForm = byId("create-user-form");
    const createError = byId("create-user-error");
    const requestButton = createForm
      ? createForm.querySelector('button[type="submit"]')
      : null;
    const passwordForm = byId("change-password-form");
    const passwordSelect = byId("password-user");
    const passwordInput = byId("new-password-value");
    const passwordError = byId("change-password-error");
    const passwordOk = byId("change-password-ok");

    async function deleteUser(user) {
      if (!window.confirm("Удалить пользователя «" + user.username + "»?")) {
        return;
      }
      showFormMessage(usersError, "");
      try {
        await api.request("DELETE", "/api/users/" + encodeURIComponent(String(user.id)));
        await loadUsers();
      } catch (error) {
        showFormMessage(usersError, error.message || "Не удалось удалить пользователя");
      }
    }

    function fillPasswordSelect() {
      const selected = passwordSelect.value;
      clear(passwordSelect);
      for (const user of usersCache) {
        passwordSelect.appendChild(
          h(
            "option",
            { value: String(user.id) },
            String(user.username) + " (" + api.roleLabel(user.role) + ")"
          )
        );
      }
      if (selected) {
        passwordSelect.value = selected;
      }
      if (passwordSelect.selectedIndex === -1 && usersCache.length > 0) {
        passwordSelect.selectedIndex = 0;
      }
    }

    function renderUsers() {
      clear(tbody);
      for (const user of usersCache) {
        const deleteButton = h(
          "button",
          { type: "button", class: "btn btn-danger btn-small" },
          "Удалить"
        );
        deleteButton.addEventListener("click", function () {
          deleteUser(user);
        });
        tbody.appendChild(
          h(
            "tr",
            null,
            h("td", null, String(user.id)),
            h("td", null, String(user.username)),
            h("td", null, api.roleLabel(user.role)),
            h("td", null, api.formatTime(user.created_at)),
            h("td", null, deleteButton)
          )
        );
      }
      setHidden("users-empty", usersCache.length > 0);
      setHidden("users-container", usersCache.length === 0);
      fillPasswordSelect();
    }

    async function loadUsers() {
      try {
        await loadSession();
        if (!isAdmin()) {
          setForbiddenState();
          setHidden("users-container", true);
          return;
        }
        const data = await api.json("GET", "/api/users");
        usersCache = data && Array.isArray(data.items) ? data.items : [];
        renderUsers();
        setLoading(false);
        clearErrorState();
        setHidden("state-forbidden", true);
      } catch (error) {
        handleLoadError(error, {
          hasData: false,
          hideContent: function () {
            setHidden("users-container", true);
          }
        });
      }
    }

    if (createForm) {
      createForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        clearFieldErrors(createForm);
        showFormMessage(createError, "");
        const usernameInput = byId("new-username");
        const passwordInputCreate = byId("new-password");
        const roleSelect = byId("new-role");
        const username = usernameInput.value.trim();
        const password = passwordInputCreate.value;
        const role = roleSelect.value;
        let valid = true;
        if (!/^[A-Za-z0-9_.-]{3,32}$/.test(username)) {
          setFieldError(
            createForm,
            "username",
            "Логин: 3–32 символа (латинские буквы, цифры, точка, дефис, подчёркивание)"
          );
          valid = false;
        }
        if (password.length < 8 || password.length > 128) {
          setFieldError(createForm, "password", "Пароль должен содержать от 8 до 128 символов");
          valid = false;
        }
        if (role !== "admin" && role !== "viewer") {
          setFieldError(createForm, "role", "Выберите роль");
          valid = false;
        }
        if (!valid) {
          return;
        }
        if (requestButton) {
          requestButton.disabled = true;
        }
        try {
          await api.request("POST", "/api/users", {
            body: { username: username, password: password, role: role }
          });
          createForm.reset();
          clearFieldErrors(createForm);
          await loadUsers();
        } catch (error) {
          if (error.status === 400 && error.field) {
            setFieldError(createForm, error.field, error.message || "Неверное значение");
          } else if (error.status === 409) {
            setFieldError(
              createForm,
              "username",
              error.message || "Пользователь с таким именем уже существует"
            );
          } else if (error.status === 403) {
            showFormMessage(createError, error.message || TEXT_FORBIDDEN);
          } else if (error.status === 401) {
            // Перенаправление выполнено в api.js.
          } else if (!error.status || error.network) {
            showFormMessage(createError, TEXT_NETWORK);
          } else {
            showFormMessage(createError, error.message || "Не удалось создать пользователя");
          }
        } finally {
          if (requestButton) {
            requestButton.disabled = false;
          }
        }
      });
    }

    if (passwordForm) {
      passwordForm.addEventListener("submit", async function (event) {
        event.preventDefault();
        clearFieldErrors(passwordForm);
        showFormMessage(passwordError, "");
        setHidden(passwordOk, true);
        const userId = passwordSelect.value;
        const newPassword = passwordInput.value;
        let valid = true;
        if (!userId) {
          showFormMessage(passwordError, "Выберите пользователя");
          valid = false;
        }
        if (newPassword.length < 8 || newPassword.length > 128) {
          setFieldError(
            passwordForm,
            "new_password",
            "Пароль должен содержать от 8 до 128 символов"
          );
          valid = false;
        }
        if (!valid) {
          return;
        }
        try {
          await api.request("POST", "/api/users/" + encodeURIComponent(userId) + "/password", {
            body: { new_password: newPassword }
          });
          passwordInput.value = "";
          setHidden(passwordOk, false);
        } catch (error) {
          if (error.status === 400 && error.field) {
            setFieldError(passwordForm, error.field, error.message || "Неверное значение");
          } else if (error.status === 404) {
            showFormMessage(passwordError, error.message || "Пользователь не найден");
          } else if (error.status === 403) {
            showFormMessage(passwordError, error.message || TEXT_FORBIDDEN);
          } else if (error.status === 401) {
            // Перенаправление выполнено в api.js.
          } else if (!error.status || error.network) {
            showFormMessage(passwordError, TEXT_NETWORK);
          } else {
            showFormMessage(passwordError, error.message || "Не удалось сменить пароль");
          }
        }
      });
    }

    loadUsers();
  }

  // ------------------------------------------------------------------
  // Запуск по типу страницы
  // ------------------------------------------------------------------
  document.addEventListener("DOMContentLoaded", function () {
    bindLogout();
    const page = document.body ? document.body.dataset.page || "" : "";
    if (page === "login") {
      initLoginPage();
    } else if (page === "summary") {
      initSummaryPage();
    } else if (page === "target") {
      initTargetPage();
    } else if (page === "target-form") {
      initTargetFormPage();
    } else if (page === "incidents") {
      initIncidentsPage();
    } else if (page === "users") {
      initUsersPage();
    }
  });
})();
