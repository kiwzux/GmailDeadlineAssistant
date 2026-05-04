const API = "http://127.0.0.1:8787";

const state = {
  settings: null,
  unread: [],
  unreadDetails: {},
  expandedUnread: {},
  addedReminders: new Set(),
  deadlines: [],
  expiredUnread: [],
  expiredDeadlines: [],
  accounts: [],
};

const el = (id) => document.getElementById(id);

function escHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

async function api(path, options = {}) {
  const response = await fetch(`${API}${path}`, {
    headers: { "Content-Type": "application/json" },
    ...options,
  });
  if (!response.ok) throw new Error(await response.text());
  return response.json();
}

function setupTabs() {
  document.querySelectorAll(".tab").forEach((tab) => {
    tab.onclick = () => {
      document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
      document.querySelectorAll(".view").forEach((v) => v.classList.remove("active"));
      tab.classList.add("active");
      el(`${tab.dataset.tab}-view`).classList.add("active");
    };
  });
}

function applyTheme() {
  document.body.className = state.settings.dark_theme ? "theme-dark" : "theme-light";
}

function renderAccounts() {
  const list = el("accounts-list");
  list.innerHTML = "";
  for (const acc of state.accounts) {
    const node = document.createElement("div");
    node.className = "item";
    node.innerHTML = `<p><strong>${acc.email}</strong></p>`;
    list.appendChild(node);
  }
}

function renderSettings() {
  el("dark-theme-toggle").checked = state.settings.dark_theme;
  el("calendar-sync-toggle").checked = !!state.settings.calendar_sync_enabled;
  if (el("llm-url-input")) el("llm-url-input").value = state.settings.llm_api_url || "";
  if (el("llm-key-input")) el("llm-key-input").value = state.settings.llm_api_key || "";
  const hasQuotaError = !!state.settings.llm_quota_error;
  const settingsTabBtn = document.querySelector('.tab[data-tab="settings"]');
  const settingsView = el("settings-view");
  const settingsTopAlert = el("settings-top-alert");
  if (settingsTabBtn) settingsTabBtn.classList.toggle("has-error", hasQuotaError);
  if (settingsView) settingsView.classList.toggle("has-error", hasQuotaError);
  if (settingsTopAlert) {
    settingsTopAlert.classList.toggle("hidden", !hasQuotaError);
    settingsTopAlert.textContent = hasQuotaError
      ? `Ошибка нейронки: ${state.settings.llm_quota_error_text || "Проверьте API URL/API key."}`
      : "";
  }
  const llmWarning = el("llm-warning");
  if (llmWarning) {
    if (hasQuotaError) {
      llmWarning.classList.remove("hidden");
      llmWarning.innerHTML = `<p><strong>Проблема с нейронкой:</strong> ${escHtml(state.settings.llm_quota_error_text || "Проверьте API URL/API key и доступность модели.")}</p>`;
    } else {
      llmWarning.classList.add("hidden");
      llmWarning.innerHTML = "";
    }
  }
  applyTheme();
}

function unreadMessageCardHtml(msg) {
  const expanded = !!state.expandedUnread[msg.id];
  const details = state.unreadDetails[msg.id];
  const n = details?.deadlines?.length ?? 0;
  const deadlinesHtml =
    details && Array.isArray(details.deadlines) && n > 0
      ? details.deadlines
          .map((d) => {
            const addKey = `${msg.id}|${d.id}`;
            const added = state.addedReminders.has(addKey);
            return `
            <div class="deadline-row">
              <div>
                <p>${escHtml(d.text)}</p>
                <p class="muted">${escHtml(d.context || "")}</p>
                <p class="muted">До: ${escHtml(d.due_at || "—")}</p>
              </div>
              <button type="button" class="primary add-reminder ${added ? "is-added" : ""}" data-mid="${msg.id}" data-did="${d.id}" ${added ? "disabled" : ""}>${added ? "Добавлено" : "Добавить"}</button>
            </div>`;
          })
          .join("")
      : "";
  const countLine =
    expanded && details && n > 0 ? `<p class="muted">Найдено дедлайнов: ${n}</p>` : "";
  const loadingSnippet = expanded && !details;
  return `
    <div class="item" data-msg-id="${msg.id}">
      <div class="row-between">
        <p><strong>${escHtml(msg.subject)}</strong></p>
        <button type="button" class="arrow-btn" data-id="${msg.id}" aria-expanded="${expanded}">${expanded ? "▾" : "▸"}</button>
      </div>
      <p>Ближайший дедлайн: ${escHtml(msg.nearest_due_at || "не найден")}</p>
      <div class="${expanded ? "" : "hidden"}">
        ${countLine}
        ${deadlinesHtml}
        <p class="mail-text">${
          loadingSnippet
            ? "Загрузка..."
            : details?.snippet
              ? `Сокращенный текст письма:\n${escHtml(details.snippet)}`
              : ""
        }</p>
        ${
          !loadingSnippet && details?.gmail_url
            ? `<p class="muted"><a href="${escHtml(details.gmail_url)}" target="_blank" rel="noreferrer">Открыть письмо в Gmail</a></p>`
            : ""
        }
        <div class="row-actions row-actions-bottom">
          <button type="button" class="ghost msg-action" data-id="${msg.id}" data-action="not_interesting">Не интересно</button>
          <button type="button" class="primary msg-action" data-id="${msg.id}" data-action="mark">Важное</button>
          <button type="button" class="ghost msg-action" data-id="${msg.id}" data-action="read">Прочитано</button>
        </div>
      </div>
    </div>`;
}

function renderUnreadList() {
  const list = el("unread-list");
  if (!state.unread.length) {
    list.innerHTML = `<div class="item"><p>Нет непрочитанных с дедлайнами.</p></div>`;
    return;
  }
  list.innerHTML = state.unread.map((msg) => unreadMessageCardHtml(msg)).join("");
}

function renderExpiredUnread() {
  const list = el("expired-unread-list");
  if (!state.expiredUnread.length) {
    list.innerHTML = `<div class="item"><p>нет писем с истекшим дедлайном</p></div>`;
    return;
  }
  list.innerHTML = state.expiredUnread.map((msg) => unreadMessageCardHtml(msg)).join("");
}

function setupUnreadViewDelegation() {
  const root = el("unread-view");
  if (root.dataset.delegationBound === "1") return;
  root.dataset.delegationBound = "1";
  root.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn || !root.contains(btn)) return;
    e.preventDefault();
    e.stopPropagation();

    if (btn.classList.contains("arrow-btn")) {
      const id = btn.dataset.id;
      state.expandedUnread[id] = !state.expandedUnread[id];
      if (state.expandedUnread[id] && !state.unreadDetails[id]) {
        state.unreadDetails[id] = await api(`/unread-deadlines/${id}`);
      }
      renderExpiredUnread();
      renderUnreadList();
      return;
    }

    if (btn.classList.contains("add-reminder")) {
      if (btn.disabled) return;
      const mid = btn.dataset.mid;
      const did = btn.dataset.did;
      const detail = state.unreadDetails[mid];
      if (!detail?.deadlines) return;
      const d = detail.deadlines.find((x) => x.id === did);
      if (!d) return;
      await api("/deadlines", {
        method: "POST",
        body: JSON.stringify({ text: d.text, due_at: d.due_at, topic: d.topic }),
      });
      state.addedReminders.add(`${mid}|${did}`);
      await loadDeadlines();
      renderExpiredUnread();
      renderUnreadList();
      return;
    }

    if (btn.classList.contains("msg-action")) {
      await api(`/unread-deadlines/${btn.dataset.id}/action`, {
        method: "POST",
        body: JSON.stringify({ action: btn.dataset.action }),
      });
      await loadUnread();
    }
  });
}

function deadlineCard(d) {
  const dueLocal = (d.due_at || "").replace(" ", "T");
  const t = escHtml(d.text);
  return `
    <div class="item deadline-card">
      <div class="deadline-card-top">
        <div class="deadline-card-main">
          <p class="deadline-action">${t}</p>
          <p class="deadline-due muted">До: ${escHtml(d.due_at)}</p>
        </div>
        <div class="deadline-card-actions">
          <button type="button" class="icon-btn toggle-edit" data-id="${d.id}" title="Изменить">✎</button>
          <button type="button" class="ghost done-btn" data-id="${d.id}">Сделано</button>
        </div>
      </div>
      <div class="edit-panel hidden" id="edit-${d.id}">
        <input type="text" class="edit-text" data-id="${d.id}" value="${escHtml(d.text)}" placeholder="${escHtml(d.text)}" />
        <input type="datetime-local" class="edit-due" data-id="${d.id}" value="${dueLocal}" />
        <button type="button" class="primary save-edit" data-id="${d.id}">Сохранить</button>
      </div>
    </div>
  `;
}

function bindDeadlineActions() {
  document.querySelectorAll(".toggle-edit").forEach((btn) => {
    btn.onclick = () => {
      el(`edit-${btn.dataset.id}`).classList.toggle("hidden");
    };
  });
  document.querySelectorAll(".save-edit").forEach((btn) => {
    btn.onclick = async () => {
      const id = btn.dataset.id;
      const text = document.querySelector(`.edit-text[data-id="${id}"]`).value.trim();
      const dueRaw = document.querySelector(`.edit-due[data-id="${id}"]`).value;
      if (!text || !dueRaw) return;
      await api(`/deadlines/${id}`, {
        method: "PATCH",
        body: JSON.stringify({ text, due_at: dueRaw.replace("T", " ") }),
      });
      await loadDeadlines();
    };
  });
  document.querySelectorAll(".done-btn").forEach((btn) => {
    btn.onclick = async () => {
      await api(`/deadlines/${btn.dataset.id}`, { method: "DELETE" });
      await loadDeadlines();
    };
  });
}

function renderDeadlines() {
  const active = el("deadlines-list");
  const expired = el("expired-deadlines-list");
  active.innerHTML = state.deadlines.length
    ? state.deadlines.map((d) => deadlineCard(d)).join("")
    : `<div class="item"><p>Активных дедлайнов нет.</p></div>`;
  expired.innerHTML = state.expiredDeadlines.length
    ? state.expiredDeadlines.map((d) => deadlineCard(d)).join("")
    : `<div class="item"><p>Истекших дедлайнов нет</p></div>`;
  bindDeadlineActions();
}

async function saveSettings() {
  await api("/settings", { method: "POST", body: JSON.stringify(state.settings) });
}

async function loadSettings() {
  state.settings = await api("/settings");
  renderSettings();
}

async function loadUnread() {
  const data = await api("/unread-deadlines");
  state.unread = data.messages || [];
  state.expiredUnread = data.expired_messages || [];
  const keepIds = new Set([...state.unread, ...state.expiredUnread].map((m) => m.id));
  state.addedReminders = new Set([...state.addedReminders].filter((k) => keepIds.has(k.split("|")[0])));
  renderExpiredUnread();
  renderUnreadList();
  if (chrome?.action) {
    const count = state.unread.length;
    await chrome.action.setBadgeText({ text: count > 0 ? String(count) : "" });
    await chrome.action.setBadgeBackgroundColor({ color: "#23c552" });
  }
}

async function loadDeadlines() {
  const data = await api("/deadlines");
  state.deadlines = data.deadlines || [];
  state.expiredDeadlines = data.expired_deadlines || [];
  renderDeadlines();
}

async function loadAccounts() {
  state.accounts = (await api("/gmail/accounts")).accounts;
  renderAccounts();
}

function bindEvents() {
  el("connect-account-btn").onclick = async () => {
    await api("/gmail/connect", { method: "POST" });
    await Promise.all([loadAccounts(), loadUnread(), loadDeadlines()]);
  };
  el("dark-theme-toggle").onchange = async (e) => {
    state.settings.dark_theme = e.target.checked;
    await saveSettings();
    renderSettings();
  };
  el("calendar-sync-toggle").onchange = async (e) => {
    state.settings.calendar_sync_enabled = e.target.checked;
    await saveSettings();
  };
  el("save-llm-btn").onclick = async () => {
    const llm_api_url = el("llm-url-input").value.trim();
    const llm_api_key = el("llm-key-input").value.trim();
    await api("/settings/llm", {
      method: "POST",
      body: JSON.stringify({ llm_api_url, llm_api_key }),
    });
    state.settings.llm_api_url = llm_api_url;
    state.settings.llm_api_key = llm_api_key;
    state.settings.llm_quota_error = false;
    state.settings.llm_quota_error_text = "";
    renderSettings();
    el("llm-config-wrap").open = false;
  };
}

async function bootstrap() {
  setupTabs();
  setupUnreadViewDelegation();
  bindEvents();
  await Promise.all([loadSettings(), loadUnread(), loadDeadlines(), loadAccounts()]);
}

bootstrap().catch(() => alert("Не удалось подключиться к backend."));
