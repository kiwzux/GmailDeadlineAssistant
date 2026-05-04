const API = "http://127.0.0.1:8787";

function getCurrentSubject() {
  const h = document.querySelector("h2.hP, h2[data-legacy-thread-id]");
  return h?.textContent?.trim() || "Без темы";
}

function getCurrentBody() {
  const blocks = Array.from(document.querySelectorAll("div.a3s.aiL"));
  return blocks.map((b) => b.innerText || "").join("\n\n").trim();
}

/** Дата из интерфейса Gmail (если есть), для «завтра» и русских дат в нейронке */
function getSentAtHint() {
  const n = document.querySelector(
    ".gH .gK span[title], .gH .g3[title], span.g3[title], .gK span[title]"
  );
  const title = n?.getAttribute?.("title")?.trim();
  if (title && title.length > 4) return title;
  const t = document.querySelector(".gH .gK .g2, .gH .gK span");
  const txt = t?.textContent?.trim();
  return txt && txt.length > 3 ? txt : null;
}

function isReadingPaneOpen() {
  const body = getCurrentBody();
  if (!body || body.length < 40) return false;
  const h = location.hash || "";
  if (h.length < 12) return false;
  return /#(?:inbox|sent|drafts|spam|trash|all|starred|imp|chats|label\/[^/]+)\/[A-Za-z0-9_-]+/.test(h);
}

async function api(path, body) {
  const r = await fetch(`${API}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

function removeFloatingUi() {
  document.getElementById("ds-missed-btn")?.remove();
  document.getElementById("ds-modal")?.remove();
}

function closeModal() {
  document.getElementById("ds-modal")?.remove();
}

function openModal(html) {
  closeModal();
  const modal = document.createElement("div");
  modal.id = "ds-modal";
  modal.className = "ds-modal";
  modal.innerHTML = html;
  document.body.appendChild(modal);
}

function ensureFloatingButton() {
  if (!isReadingPaneOpen()) {
    removeFloatingUi();
    return;
  }
  if (document.getElementById("ds-missed-btn")) return;
  const btn = document.createElement("button");
  btn.id = "ds-missed-btn";
  btn.className = "ds-floating";
  btn.textContent = "Здесь был важный дедлайн";
  btn.onclick = openReviewModal;
  document.body.appendChild(btn);
}

async function saveUserExample(text, dueAt, topic) {
  const res = await api("/deadline-user-example", {
    text,
    due_at: dueAt,
    topic: topic || undefined,
  });
  openModal(`<p>${res.message}</p><div class="ds-row"><button class="ds-ghost" id="ds-close">Закрыть</button></div>`);
  document.getElementById("ds-close").onclick = closeModal;
}

function showFoundMoreForm(subject) {
  openModal(`
    <p>Укажи дедлайн вручную:</p>
    <input id="ds-extra-text" type="text" placeholder="Что сделать" />
    <input id="ds-extra-due" type="datetime-local" />
    <input id="ds-extra-topic" type="text" placeholder="Тема (необязательно)" value="${escapeHtml(subject || "")}" />
    <div class="ds-row">
      <button class="ds-primary" id="ds-save-extra">Сохранить дедлайн</button>
      <button class="ds-ghost" id="ds-close">Закрыть</button>
    </div>
  `);
  document.getElementById("ds-save-extra").onclick = () => {
    const text = document.getElementById("ds-extra-text").value.trim();
    const dueRaw = document.getElementById("ds-extra-due").value.trim();
    const topic = document.getElementById("ds-extra-topic").value.trim();
    if (!text || !dueRaw) return;
    saveUserExample(text, dueRaw.replace("T", " "), topic || subject);
  };
  document.getElementById("ds-close").onclick = closeModal;
}

async function openReviewModal() {
  if (!isReadingPaneOpen()) return;
  const subject = getCurrentSubject();
  const body = getCurrentBody();
  const sentAt = getSentAtHint();
  if (!body) {
    openModal("<p>Открой письмо (текст письма не найден).</p>");
    return;
  }
  openModal("<p>Проверяю письмо...</p>");
  try {
    const result = await api("/manual-review", { subject, body, sent_at: sentAt || undefined });
    const found = result.found || [];

    if (!found.length) {
      openModal(`
        <p>Дедлайны не найдены автоматически.</p>
        <button class="ds-primary" id="ds-found-more">Нашёл ещё дедлайн</button>
        <div class="ds-row"><button class="ds-ghost" id="ds-close">Закрыть</button></div>
      `);
      document.getElementById("ds-found-more").onclick = () => showFoundMoreForm(subject);
      document.getElementById("ds-close").onclick = closeModal;
      return;
    }

    const rows = found
      .map(
        (d, i) => `
      <div class="ds-deadline-row">
        <div class="ds-deadline-text">
          <strong>${i + 1}.</strong> ${escapeHtml(d.text)}<br/>
          <span class="ds-due">${escapeHtml(d.context || "")}</span><br/>
          <span class="ds-due">${escapeHtml(d.due_at || "—")}</span>
        </div>
        <button class="ds-ghost ds-add-one" data-idx="${i}">Добавить</button>
      </div>`
      )
      .join("");

    openModal(`
      <p>Найдены дедлайны:</p>
      <div class="ds-deadline-list">${rows}</div>
      <button class="ds-primary" id="ds-add-all">Добавить все</button>
      <button class="ds-primary" id="ds-found-more">Нашёл ещё дедлайн</button>
      <div class="ds-row"><button class="ds-ghost" id="ds-close">Закрыть</button></div>
    `);

    document.querySelectorAll(".ds-add-one").forEach((btn) => {
      btn.onclick = async () => {
        const d = found[Number(btn.dataset.idx)];
        await api("/deadlines", {
          text: d.text,
          due_at: d.due_at || "",
          topic: d.topic || "Прочее",
        });
        btn.textContent = "Добавлено";
        btn.disabled = true;
      };
    });
    document.getElementById("ds-add-all").onclick = async () => {
      for (const d of found) {
        await api("/deadlines", { text: d.text, due_at: d.due_at || "", topic: d.topic || "Прочее" });
      }
      openModal(`<p>Все добавлены в список дедлайнов.</p><div class="ds-row"><button class="ds-ghost" id="ds-close">Закрыть</button></div>`);
      document.getElementById("ds-close").onclick = closeModal;
    };
    document.getElementById("ds-found-more").onclick = () => showFoundMoreForm(subject);
    document.getElementById("ds-close").onclick = closeModal;
  } catch {
    openModal("<p>Не удалось связаться с локальным сервером.</p>");
  }
}

function escapeHtml(s) {
  return String(s)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

function observeGmail() {
  const tick = () => ensureFloatingButton();
  tick();
  const obs = new MutationObserver(() => tick());
  obs.observe(document.body, { childList: true, subtree: true });
  window.addEventListener("hashchange", tick);
}

observeGmail();
