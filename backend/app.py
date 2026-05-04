from __future__ import annotations

import json
import uuid
from datetime import datetime
from pathlib import Path
from threading import Thread
from time import sleep
from typing import Any

from dateutil import parser as date_parser
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

from ai_pipeline import analyze_message, detect_deadlines, estimate_topic_importance
from gmail_client import (
    add_star,
    create_calendar_event,
    delete_calendar_event,
    connect_account,
    decode_message_body,
    fetch_message,
    get_header,
    list_messages,
    load_calendar_service,
    load_service,
    mark_as_read,
    update_calendar_event,
)
from storage import (
    DB_FILE,
    DATA_DIR,
    ensure_data_files,
    fetch_all,
    fetch_one,
    get_settings as get_db_settings,
    now_iso,
    run_many_write,
    run_write,
    save_settings,
)


CLIENT_SECRET_FILE = Path(__file__).parent / "google_client_secret.json"
AI_AUDIT_EXPORT_FILE = DATA_DIR / f"ai_last_10_{DB_FILE.stem}.json"

app = FastAPI(title="Gmail Deadline Assistant")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class SettingsPayload(BaseModel):
    dark_theme: bool
    calendar_sync_enabled: bool


class MessageActionPayload(BaseModel):
    action: str


class ReminderPayload(BaseModel):
    text: str
    due_at: str
    topic: str = "Прочее"


class DeadlineEditPayload(BaseModel):
    text: str
    due_at: str


class MissedFeedbackPayload(BaseModel):
    text: str
    due_at: str
    context: str | None = None


class ManualReviewPayload(BaseModel):
    subject: str
    body: str
    sent_at: str | None = None


class DeadlineUserExamplePayload(BaseModel):
    text: str
    due_at: str
    topic: str | None = None


class LlmConfigPayload(BaseModel):
    llm_api_url: str
    llm_api_key: str


def _load_accounts() -> dict[str, Any]:
    return {"accounts": fetch_all("SELECT email, last_seen_message_id, last_sync_at FROM accounts ORDER BY email")}


def _save_accounts(data: dict[str, Any]) -> None:
    for acc in data.get("accounts", []):
        run_write(
            "INSERT INTO accounts(email, last_seen_message_id, last_sync_at) VALUES (?, ?, ?) "
            "ON CONFLICT(email) DO UPDATE SET last_seen_message_id=excluded.last_seen_message_id, last_sync_at=excluded.last_sync_at",
            (acc["email"], acc.get("last_seen_message_id"), acc.get("last_sync_at")),
        )


def _find_account(email: str) -> dict[str, Any] | None:
    return fetch_one("SELECT email, last_seen_message_id, last_sync_at FROM accounts WHERE email=?", (email,))


def _topic_similarity(a: str, b: str) -> float:
    aa = set(a.lower().split())
    bb = set(b.lower().split())
    if not aa or not bb:
        return 0.0
    return len(aa & bb) / len(aa | bb)


def _upsert_topic(topic: str, delta: int) -> None:
    topic = topic or "Прочее"
    existing = fetch_all("SELECT name, importance FROM topics")
    matched = False
    for item in existing:
        if _topic_similarity(topic, item["name"]) >= 0.8:
            matched = True
            new_score = max(0, min(100, int(item["importance"]) + delta))
            run_write("UPDATE topics SET importance=? WHERE name=?", (new_score, item["name"]))
            run_write(
                "UPDATE unread_messages SET importance=? WHERE lower(topic)=lower(?)",
                (new_score, item["name"]),
            )
    if not matched:
        base = 50 if delta <= 0 else 70
        run_write("INSERT OR REPLACE INTO topics(name, importance) VALUES (?, ?)", (topic, base))


def _ensure_topic_exists(topic: str) -> None:
    topic_name = (topic or "Прочее").strip() or "Прочее"
    exists = fetch_one("SELECT name FROM topics WHERE lower(name)=lower(?)", (topic_name,))
    if exists:
        return
    run_write("INSERT INTO topics(name, importance) VALUES (?, ?)", (topic_name, 50))


def _push_unread_deadline(item: dict[str, Any], deadlines: list[dict[str, str]]) -> None:
    existing = fetch_one("SELECT id FROM unread_messages WHERE id=?", (item["id"],))
    if existing:
        return
    run_write(
        "INSERT INTO unread_messages(id, account_email, subject, sent_at, body_raw, gmail_url, snippet, topic, importance, is_read, collapsed, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 0, 1, ?)",
        (
            item["id"],
            item["account_email"],
            item["subject"],
            item["sent_at"],
            item["body_raw"],
            item.get("gmail_url", ""),
            item["snippet"],
            item["topic"],
            item["importance"],
            now_iso(),
        ),
    )
    rows = []
    for d in deadlines:
        rows.append((str(uuid.uuid4()), item["id"], d["text"], d.get("context", d["text"]), d["due_at"], d["topic"], 0))
    if rows:
        run_many_write(
            "INSERT INTO message_deadlines(id, message_id, text, context, due_at, topic, expired) VALUES (?, ?, ?, ?, ?, ?, ?)",
            rows,
        )


def _build_gmail_message_url(email: str, message_id: str) -> str:
    return f"https://mail.google.com/mail/u/{email}/#inbox/{message_id}"


def _parse_sent_date(header_value: str) -> str:
    try:
        dt = date_parser.parse(header_value)
        return dt.strftime("%d.%m.%Y %H:%M")
    except Exception:
        return header_value


def _export_last_10_ai_checks() -> None:
    log_rows = fetch_all("SELECT message_id, subject, has_deadline, detected_json, created_at FROM ai_audit_log ORDER BY id DESC LIMIT 10")
    export_rows = []
    for row in log_rows:
        parsed: dict[str, Any] = {}
        try:
            parsed = json.loads(row.get("detected_json") or "{}")
        except Exception:
            parsed = {}
        export_rows.append(
            {
                "message_id": row.get("message_id"),
                "subject": row.get("subject"),
                "has_deadline": row.get("has_deadline", 0),
                "ai_status": int(parsed.get("ai_status", 2)),
                "ai_status_title": parsed.get("ai_status_title", "нейронка дала информацию"),
                "checked_by_llm": bool(parsed.get("checked_by_llm", False)),
                "error_type": parsed.get("error_type", ""),
                "error_message": parsed.get("error_message", ""),
                "detected_json": row.get("detected_json"),
                "created_at": row.get("created_at"),
            }
        )
    AI_AUDIT_EXPORT_FILE.write_text(json.dumps(export_rows, ensure_ascii=False, indent=2), encoding="utf-8")


def _retry_ai_errors_after_key_update() -> None:
    rows = fetch_all(
        "SELECT id, account_email FROM failed_messages WHERE needs_retry=1 ORDER BY last_failed_at DESC LIMIT 200"
    )
    for row in rows:
        email = row.get("account_email")
        message_id = row.get("id")
        if not email or not message_id:
            continue
        try:
            _process_message(email, message_id)
        except Exception:
            continue


def _mark_message_failed(email: str, message_id: str, error_type: str, error_message: str) -> None:
    run_write(
        "INSERT INTO failed_messages(id, account_email, error_type, error_message, retry_count, last_failed_at, needs_retry) "
        "VALUES (?, ?, ?, ?, 1, ?, 1) "
        "ON CONFLICT(id) DO UPDATE SET "
        "account_email=excluded.account_email, "
        "error_type=excluded.error_type, "
        "error_message=excluded.error_message, "
        "retry_count=failed_messages.retry_count + 1, "
        "last_failed_at=excluded.last_failed_at, "
        "needs_retry=1",
        (message_id, email, error_type, error_message, now_iso()),
    )


def _clear_message_failed(message_id: str) -> None:
    run_write("DELETE FROM failed_messages WHERE id=?", (message_id,))


def _retry_failed_messages() -> None:
    rows = fetch_all(
        "SELECT id, account_email FROM failed_messages WHERE needs_retry=1 ORDER BY last_failed_at ASC LIMIT 30"
    )
    for row in rows:
        message_id = row.get("id")
        email = row.get("account_email")
        if not message_id or not email:
            continue
        if fetch_one("SELECT id FROM processed_messages WHERE id=?", (message_id,)):
            _clear_message_failed(message_id)
            continue
        try:
            _process_message(email, message_id)
        except Exception:
            continue


def _log_ai_status(
    message_id: str,
    subject: str,
    ai_status: int,
    has_deadline: int = 0,
    *,
    checked_by_llm: bool = False,
    summary: str = "",
    deadlines: list[dict[str, Any]] | None = None,
    error_type: str = "",
    error_message: str = "",
) -> None:
    status_titles = {
        0: "не прочитано программой",
        1: "передали в нейронку",
        2: "нейронка дала информацию",
        3: "ошибка",
    }
    payload = {
        "ai_status": ai_status,
        "ai_status_title": status_titles.get(ai_status, "unknown"),
        "checked_by_llm": checked_by_llm,
        "summary": summary,
        "deadlines": deadlines or [],
        "error_type": error_type,
        "error_message": error_message,
    }
    run_write("DELETE FROM ai_audit_log WHERE message_id=?", (message_id,))
    run_write(
        "INSERT INTO ai_audit_log(message_id, subject, has_deadline, detected_json, created_at) VALUES (?, ?, ?, ?, ?)",
        (message_id, subject, has_deadline, json.dumps(payload, ensure_ascii=False), now_iso()),
    )
    run_write("DELETE FROM ai_audit_log WHERE id NOT IN (SELECT id FROM ai_audit_log ORDER BY id DESC LIMIT 10)")
    _export_last_10_ai_checks()


def _process_message(email: str, message_id: str) -> None:
    llm_settings = get_db_settings()
    if not (llm_settings.get("llm_api_url") and llm_settings.get("llm_api_key")):
        return
    # Уже обработано программой — не гоняем нейронку повторно (якорь last_seen может отсутствовать в текущей выборке is:unread).
    if fetch_one("SELECT id FROM processed_messages WHERE id=?", (message_id,)):
        return
    service = load_service(DATA_DIR, email)
    raw = fetch_message(service, message_id)
    body = decode_message_body(raw)
    subject = get_header(raw, "Subject") or "Без темы"
    sent_at = _parse_sent_date(get_header(raw, "Date"))
    _log_ai_status(raw["id"], subject, 1, checked_by_llm=False)
    analysis = analyze_message(subject, body, sent_at)
    if not analysis.checked_by_llm:
        error_text = analysis.error_message or "Нейронка вернула ошибку. Проверьте настройки подключения."
        save_settings(
            {
                "llm_quota_error": True,
                "llm_quota_error_text": f"{analysis.error_type or 'llm_error'}: {error_text}",
            }
        )
        _mark_message_failed(email, raw["id"], analysis.error_type or "llm_error", error_text)
        _log_ai_status(
            raw["id"],
            subject,
            3,
            checked_by_llm=False,
            error_type=analysis.error_type,
            error_message=analysis.error_message,
        )
        return
    deadlines = analysis.deadlines
    normalized_deadlines = [{"text": d.text, "context": d.context, "due_at": d.due_at, "topic": d.topic} for d in deadlines]
    for d in deadlines:
        _ensure_topic_exists(d.topic)
    save_settings({"llm_quota_error": False, "llm_quota_error_text": ""})
    _clear_message_failed(raw["id"])
    _log_ai_status(
        raw["id"],
        subject,
        2,
        has_deadline=1 if deadlines else 0,
        checked_by_llm=True,
        summary=analysis.summary,
        deadlines=normalized_deadlines,
    )
    run_write(
        "INSERT OR REPLACE INTO processed_messages(id, account_email, has_deadline, processed_at) VALUES (?, ?, ?, ?)",
        (raw["id"], email, 1 if deadlines else 0, now_iso()),
    )
    if not deadlines:
        return

    topic = deadlines[0].topic if deadlines else "Прочее"
    topics_data = {"topics": fetch_all("SELECT name, importance FROM topics")}
    importance = estimate_topic_importance(topic, topics_data)
    if importance < 30:
        return

    _push_unread_deadline(
        {
            "id": raw["id"],
            "account_email": email,
            "subject": subject,
            "sent_at": sent_at,
            "body_raw": body,
            "gmail_url": _build_gmail_message_url(email, raw["id"]),
            "snippet": analysis.summary or (body[:450] + ("..." if len(body) > 450 else "")),
            "topic": topic,
            "importance": importance,
        },
        normalized_deadlines,
    )


def _sync_account(email: str) -> None:
    account = _find_account(email)
    if not account:
        return
    llm_settings = get_db_settings()
    if not (llm_settings.get("llm_api_url") and llm_settings.get("llm_api_key")):
        return
    service = load_service(DATA_DIR, email)

    # last_seen_message_id — id последнего письма, которое программа уже обработала (не «прочитано человеком»).
    first_sync = account.get("last_seen_message_id") is None
    if first_sync:
        message_refs = list_messages(service, query=None, max_results=10)
    else:
        message_refs = list_messages(service, query="is:unread", max_results=30)

    newest_id = None
    for ref in message_refs:
        msg_id = ref["id"]
        if not newest_id:
            newest_id = msg_id
        if not first_sync and msg_id == account.get("last_seen_message_id"):
            break
        _process_message(email, msg_id)

    if newest_id:
        data = _load_accounts()
        for acc in data.get("accounts", []):
            if acc.get("email") == email:
                acc["last_seen_message_id"] = newest_id
                acc["last_sync_at"] = datetime.now().isoformat()
                break
        _save_accounts(data)


def _sync_loop() -> None:
    while True:
        try:
            _retry_failed_messages()
            for acc in _load_accounts().get("accounts", []):
                _sync_account(acc["email"])
        except Exception:
            pass
        sleep(60)


def _mark_expired() -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    run_write("UPDATE deadlines SET expired=1 WHERE due_at < ?", (now,))
    run_write("UPDATE message_deadlines SET expired=1 WHERE due_at < ?", (now,))


def _calendar_upsert_for_deadline(deadline_id: str) -> None:
    settings = get_db_settings()
    if not settings.get("calendar_sync_enabled"):
        return
    row = fetch_one("SELECT * FROM deadlines WHERE id=?", (deadline_id,))
    if not row:
        return
    account = fetch_one("SELECT email FROM accounts ORDER BY email LIMIT 1")
    if not account:
        return
    service = load_calendar_service(DATA_DIR, account["email"])
    if row.get("calendar_event_id"):
        update_calendar_event(service, row["calendar_event_id"], row["text"], row["due_at"], "Deadline Sense")
    else:
        event_id = create_calendar_event(service, row["text"], row["due_at"], "Deadline Sense")
        run_write("UPDATE deadlines SET calendar_event_id=? WHERE id=?", (event_id, deadline_id))


def _calendar_delete_for_deadline(deadline_id: str) -> None:
    settings = get_db_settings()
    if not settings.get("calendar_sync_enabled"):
        return
    row = fetch_one("SELECT * FROM deadlines WHERE id=?", (deadline_id,))
    if not row or not row.get("calendar_event_id"):
        return
    account = fetch_one("SELECT email FROM accounts ORDER BY email LIMIT 1")
    if not account:
        return
    service = load_calendar_service(DATA_DIR, account["email"])
    try:
        delete_calendar_event(service, row["calendar_event_id"])
    except Exception:
        pass


@app.on_event("startup")
def startup() -> None:
    ensure_data_files()
    Thread(target=_sync_loop, daemon=True).start()


@app.get("/health")
def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/settings")
def get_settings_handler() -> dict[str, Any]:
    return get_db_settings()


@app.post("/settings")
def update_settings(payload: SettingsPayload) -> dict[str, Any]:
    save_settings(payload.model_dump())
    return payload.model_dump()


@app.get("/gmail/accounts")
def gmail_accounts() -> dict[str, Any]:
    rows = fetch_all("SELECT email FROM accounts ORDER BY email")
    return {"accounts": [{"email": r["email"]} for r in rows]}


@app.post("/gmail/connect")
def gmail_connect() -> dict[str, Any]:
    if not CLIENT_SECRET_FILE.exists():
        raise HTTPException(
            status_code=400,
            detail="Добавь backend/google_client_secret.json из Google Cloud OAuth credentials",
        )
    email = connect_account(DATA_DIR, CLIENT_SECRET_FILE)
    data = _load_accounts()
    if not any(acc.get("email") == email for acc in data.get("accounts", [])):
        data["accounts"].append(
            {
                "id": str(uuid.uuid4()),
                "email": email,
                "last_seen_message_id": None,
                "last_sync_at": None,
            }
        )
        _save_accounts(data)
    _sync_account(email)
    return {"email": email}


@app.get("/unread-deadlines")
def unread_deadlines() -> dict[str, Any]:
    _mark_expired()
    items = fetch_all(
        "SELECT m.id, m.account_email, m.subject, m.sent_at, m.snippet, m.topic, m.importance, "
        "MIN(d.due_at) AS nearest_due_at "
        "FROM unread_messages m "
        "INNER JOIN message_deadlines d ON d.message_id=m.id "
        "WHERE m.is_read=0 AND m.importance>=30 "
        "GROUP BY m.id "
        "HAVING COUNT(d.id) > 0 AND SUM(CASE WHEN d.expired=0 THEN 1 ELSE 0 END) > 0 "
        "ORDER BY nearest_due_at ASC"
    )
    expired = fetch_all(
        "SELECT m.id, m.account_email, m.subject, m.sent_at, m.snippet, m.topic, m.importance, "
        "MIN(d.due_at) AS nearest_due_at "
        "FROM unread_messages m "
        "INNER JOIN message_deadlines d ON d.message_id=m.id "
        "WHERE m.is_read=0 AND m.importance>=30 "
        "GROUP BY m.id "
        "HAVING COUNT(d.id) > 0 AND SUM(CASE WHEN d.expired=0 THEN 1 ELSE 0 END) = 0 "
        "ORDER BY nearest_due_at ASC"
    )
    return {"messages": items, "expired_messages": expired}


@app.get("/unread-deadlines/{message_id}")
def unread_deadline_detail(message_id: str) -> dict[str, Any]:
    item = fetch_one("SELECT * FROM unread_messages WHERE id=?", (message_id,))
    if not item:
        raise HTTPException(status_code=404, detail="Message not found")
    deadlines = fetch_all(
        "SELECT id, text, context, due_at, topic, expired FROM message_deadlines WHERE message_id=? ORDER BY due_at",
        (message_id,),
    )
    gmail_url = item.get("gmail_url", "") or _build_gmail_message_url(item["account_email"], item["id"])
    if not item.get("gmail_url"):
        run_write("UPDATE unread_messages SET gmail_url=? WHERE id=?", (gmail_url, message_id))
    return {
        "id": item["id"],
        "account_email": item["account_email"],
        "subject": item["subject"],
        "sent_at": item["sent_at"],
        "snippet": item.get("snippet", ""),
        "gmail_url": gmail_url,
        "topic": item["topic"],
        "importance": item["importance"],
        "deadlines": deadlines,
    }


@app.post("/unread-deadlines/{message_id}/action")
def unread_deadline_action(message_id: str, payload: MessageActionPayload) -> dict[str, Any]:
    target = fetch_one("SELECT * FROM unread_messages WHERE id=?", (message_id,))
    if not target:
        raise HTTPException(status_code=404, detail="Message not found")

    email = target["account_email"]
    service = load_service(DATA_DIR, email)
    if payload.action == "star":
        add_star(service, message_id)
        _upsert_topic(target.get("topic", "Прочее"), +5)
        mark_as_read(service, message_id)
        run_write("UPDATE unread_messages SET is_read=1 WHERE id=?", (message_id,))
    elif payload.action == "mark":
        add_star(service, message_id)
        _upsert_topic(target.get("topic", "Прочее"), +5)
        mark_as_read(service, message_id)
        run_write("UPDATE unread_messages SET is_read=1 WHERE id=?", (message_id,))
    elif payload.action == "not_interesting":
        _upsert_topic(target.get("topic", "Прочее"), -5)
        mark_as_read(service, message_id)
        run_write("UPDATE unread_messages SET is_read=1 WHERE id=?", (message_id,))
    elif payload.action == "read":
        mark_as_read(service, message_id)
        run_write("UPDATE unread_messages SET is_read=1 WHERE id=?", (message_id,))
    return {"ok": True}


@app.post("/unread-deadlines/{message_id}/missed-check")
def missed_check(message_id: str) -> dict[str, Any]:
    item = fetch_one("SELECT * FROM unread_messages WHERE id=?", (message_id,))
    if not item:
        raise HTTPException(status_code=404, detail="Message not found")
    found = detect_deadlines(item["body_raw"], item["sent_at"])
    if not found:
        return {"found": False, "deadlines": []}
    return {
        "found": True,
        "deadlines": [{"text": d.text, "context": d.context, "due_at": d.due_at, "topic": d.topic} for d in found],
    }


@app.post("/unread-deadlines/{message_id}/missed-feedback")
def missed_feedback(message_id: str, payload: MissedFeedbackPayload) -> dict[str, Any]:
    target = fetch_one("SELECT topic FROM unread_messages WHERE id=?", (message_id,))
    topic = (target or {}).get("topic") or "Прочее"
    text = payload.text.strip()
    due_at = payload.due_at.strip()
    if not text or not due_at:
        raise HTTPException(status_code=400, detail="Нужны text и due_at")
    run_write(
        "INSERT INTO ai_review_feedback(message_id, quote, created_at) VALUES (?, ?, ?)",
        (message_id, f"{text} | {due_at} | {payload.context or ''}", now_iso()),
    )
    add_deadline(ReminderPayload(text=text, due_at=due_at, topic=topic))
    return {"message": "Прошу прощения за неудобство, учту это в будущем."}


@app.post("/unread-deadlines/{message_id}/add-detected")
def add_detected_deadlines(message_id: str) -> dict[str, Any]:
    item = fetch_one("SELECT * FROM unread_messages WHERE id=?", (message_id,))
    if not item:
        raise HTTPException(status_code=404, detail="Message not found")
    found = detect_deadlines(item["body_raw"], item["sent_at"])
    for d in found:
        run_write(
            "INSERT OR IGNORE INTO message_deadlines(id, message_id, text, context, due_at, topic, expired) VALUES (?, ?, ?, ?, ?, ?, 0)",
            (str(uuid.uuid4()), message_id, d.text, d.context, d.due_at, d.topic),
        )
    _upsert_topic(item["topic"], +5)
    return {"ok": True}


@app.get("/deadlines")
def list_deadlines() -> dict[str, Any]:
    _mark_expired()
    items = fetch_all("SELECT * FROM deadlines WHERE expired=0 ORDER BY due_at ASC")
    expired = fetch_all("SELECT * FROM deadlines WHERE expired=1 ORDER BY due_at ASC")
    return {"deadlines": items, "expired_deadlines": expired}


@app.post("/deadlines")
def add_deadline(payload: ReminderPayload) -> dict[str, Any]:
    existing = fetch_one("SELECT id FROM deadlines WHERE lower(trim(text))=lower(trim(?)) AND due_at=?", (payload.text, payload.due_at))
    if existing:
        return {"ok": True, "duplicate": True, "id": existing["id"]}
    deadline_id = str(uuid.uuid4())
    run_write(
        "INSERT INTO deadlines(id, source_message_id, text, due_at, topic, calendar_event_id, expired) VALUES (?, NULL, ?, ?, ?, NULL, 0)",
        (deadline_id, payload.text, payload.due_at, payload.topic),
    )
    _calendar_upsert_for_deadline(deadline_id)
    return {"ok": True}


@app.patch("/deadlines/{deadline_id}")
def edit_deadline(deadline_id: str, payload: DeadlineEditPayload) -> dict[str, Any]:
    run_write("UPDATE deadlines SET text=?, due_at=?, expired=0 WHERE id=?", (payload.text, payload.due_at, deadline_id))
    _calendar_upsert_for_deadline(deadline_id)
    return {"ok": True}


@app.delete("/deadlines/{deadline_id}")
def delete_deadline(deadline_id: str) -> dict[str, Any]:
    _calendar_delete_for_deadline(deadline_id)
    run_write("DELETE FROM deadlines WHERE id=?", (deadline_id,))
    return {"ok": True}


@app.get("/ai/audit")
def ai_audit() -> dict[str, Any]:
    items = fetch_all(
        "SELECT t.subject, t.has_deadline, t.detected_json, t.created_at "
        "FROM ai_audit_log t "
        "JOIN (SELECT message_id, MAX(id) AS max_id FROM ai_audit_log GROUP BY message_id) latest "
        "ON latest.max_id = t.id "
        "ORDER BY t.id DESC LIMIT 10"
    )
    return {"items": items}


@app.post("/manual-review")
def manual_review(payload: ManualReviewPayload) -> dict[str, Any]:
    sent_at = payload.sent_at or datetime.now().strftime("%d.%m.%Y %H:%M")
    analysis = analyze_message(payload.subject or "Без темы", payload.body, sent_at)
    if not analysis.checked_by_llm:
        raise HTTPException(status_code=503, detail="Нейронка недоступна или не вернула корректный ответ")
    found = analysis.deadlines
    return {
        "summary": analysis.summary,
        "found": [{"text": d.text, "context": d.context, "due_at": d.due_at, "topic": d.topic} for d in found],
    }


@app.post("/manual-feedback")
def manual_feedback(payload: ManualReviewPayload) -> dict[str, Any]:
    run_write(
        "INSERT INTO ai_review_feedback(message_id, quote, created_at) VALUES (?, ?, ?)",
        (f"manual:{uuid.uuid4()}", payload.body[:2000], now_iso()),
    )
    return {"message": "Прошу прощения за неудобство, учту это в будущем."}


@app.post("/deadline-user-example")
def deadline_user_example(payload: DeadlineUserExamplePayload) -> dict[str, Any]:
    text = payload.text.strip()
    due_at = payload.due_at.strip()
    if len(text) < 3 or len(due_at) < 10:
        raise HTTPException(status_code=400, detail="Нужны описание и дата дедлайна")
    topic = (payload.topic or "Пользовательский дедлайн").strip() or "Пользовательский дедлайн"
    add_deadline(ReminderPayload(text=text, due_at=due_at, topic=topic))
    run_write(
        "INSERT INTO deadline_user_examples(example_text, context_subject, created_at) VALUES (?, ?, ?)",
        (f"{text} | {due_at}", topic[:500], now_iso()),
    )
    return {
        "message": "Прошу прощения за промах. Сохранил дедлайн и учту это, чтобы в будущем определять точнее.",
    }


@app.post("/settings/llm")
def update_llm_settings(payload: LlmConfigPayload) -> dict[str, Any]:
    llm_api_url = payload.llm_api_url.strip()
    llm_api_key = payload.llm_api_key.strip()
    save_settings(
        {
            "llm_api_url": llm_api_url,
            "llm_api_key": llm_api_key,
            "llm_quota_error": False,
            "llm_quota_error_text": "",
        }
    )
    if llm_api_url and llm_api_key:
        _retry_ai_errors_after_key_update()
        for acc in _load_accounts().get("accounts", []):
            try:
                _sync_account(acc["email"])
            except Exception:
                continue
    return {"ok": True, "llm_api_url": llm_api_url}

