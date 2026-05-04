from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from threading import Lock
from typing import Any


DATA_DIR = Path(__file__).parent / "data"
_DEVICE_NAME = re.sub(r"[^A-Za-z0-9._-]+", "_", os.getenv("COMPUTERNAME", "default-device")).strip("._-") or "default-device"
DB_FILE = DATA_DIR / f"assistant_{_DEVICE_NAME}.db"

_LOCK = Lock()


def ensure_data_files() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _LOCK:
        conn = _connect()
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS accounts (
                email TEXT PRIMARY KEY,
                last_seen_message_id TEXT,
                last_sync_at TEXT
            );
            CREATE TABLE IF NOT EXISTS topics (
                name TEXT PRIMARY KEY,
                importance INTEGER NOT NULL DEFAULT 50
            );
            CREATE TABLE IF NOT EXISTS unread_messages (
                id TEXT PRIMARY KEY,
                account_email TEXT NOT NULL,
                subject TEXT NOT NULL,
                sent_at TEXT NOT NULL,
                body_raw TEXT NOT NULL,
                body_short TEXT NOT NULL DEFAULT '',
                gmail_url TEXT NOT NULL DEFAULT '',
                snippet TEXT NOT NULL,
                topic TEXT NOT NULL,
                importance INTEGER NOT NULL DEFAULT 50,
                is_read INTEGER NOT NULL DEFAULT 0,
                collapsed INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS message_deadlines (
                id TEXT PRIMARY KEY,
                message_id TEXT NOT NULL,
                text TEXT NOT NULL,
                context TEXT NOT NULL DEFAULT '',
                due_at TEXT NOT NULL,
                topic TEXT NOT NULL,
                expired INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(message_id) REFERENCES unread_messages(id) ON DELETE CASCADE
            );
            CREATE TABLE IF NOT EXISTS processed_messages (
                id TEXT PRIMARY KEY,
                account_email TEXT NOT NULL,
                has_deadline INTEGER NOT NULL DEFAULT 0,
                processed_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS failed_messages (
                id TEXT PRIMARY KEY,
                account_email TEXT NOT NULL,
                error_type TEXT NOT NULL,
                error_message TEXT NOT NULL,
                retry_count INTEGER NOT NULL DEFAULT 0,
                last_failed_at TEXT NOT NULL,
                needs_retry INTEGER NOT NULL DEFAULT 1
            );
            CREATE TABLE IF NOT EXISTS deadlines (
                id TEXT PRIMARY KEY,
                source_message_id TEXT,
                text TEXT NOT NULL,
                due_at TEXT NOT NULL,
                topic TEXT NOT NULL,
                calendar_event_id TEXT,
                expired INTEGER NOT NULL DEFAULT 0
            );
            CREATE TABLE IF NOT EXISTS ai_review_feedback (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT NOT NULL,
                quote TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS ai_audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message_id TEXT NOT NULL,
                subject TEXT NOT NULL,
                has_deadline INTEGER NOT NULL,
                detected_json TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS deadline_user_examples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                example_text TEXT NOT NULL,
                context_subject TEXT,
                created_at TEXT NOT NULL
            );
            """
        )
        _bootstrap_settings(conn)
        _bootstrap_topics(conn)
        _ensure_column(conn, "unread_messages", "body_short", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "unread_messages", "gmail_url", "TEXT NOT NULL DEFAULT ''")
        _ensure_column(conn, "message_deadlines", "context", "TEXT NOT NULL DEFAULT ''")
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_deadlines_unique_text_due "
            "ON deadlines(lower(trim(text)), due_at)"
        )
        conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_message_deadlines_unique_per_message "
            "ON message_deadlines(message_id, lower(trim(text)), due_at)"
        )
        conn.commit()
        conn.close()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_FILE)
    conn.row_factory = sqlite3.Row
    return conn


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, definition: str) -> None:
    rows = conn.execute(f"PRAGMA table_info({table})").fetchall()
    existing_columns = {str(row["name"]) for row in rows}
    if column in existing_columns:
        return
    conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def _bootstrap_settings(conn: sqlite3.Connection) -> None:
    defaults = {
        "dark_theme": True,
        "calendar_sync_enabled": False,
        "llm_api_url": "",
        "llm_api_key": "",
        "llm_quota_error": False,
        "llm_quota_error_text": "",
    }
    for key, value in defaults.items():
        conn.execute(
            "INSERT OR IGNORE INTO settings(key, value) VALUES (?, ?)",
            (key, json.dumps(value, ensure_ascii=False)),
        )


def _bootstrap_topics(conn: sqlite3.Connection) -> None:
    default_topics = [
        "оплата",
        "счета",
        "подписки",
        "налоги",
        "курсы",
        "обучение",
        "экзамены",
        "домашнее задание",
        "конференции",
        "вебинары",
        "митапы",
        "проекты",
        "дедлайны работы",
        "документы",
        "договоры",
        "банки",
        "покупки",
        "доставка",
        "поездки",
        "билеты",
        "врачи",
        "лекарства",
        "семья",
        "дети",
        "досуг",
        "встречи",
        "спорт",
        "прочее",
    ]
    for topic in default_topics:
        conn.execute(
            "INSERT OR IGNORE INTO topics(name, importance) VALUES (?, ?)",
            (topic, 50),
        )


def get_settings() -> dict[str, Any]:
    ensure_data_files()
    with _LOCK:
        conn = _connect()
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
        conn.close()
    result: dict[str, Any] = {}
    for row in rows:
        result[row["key"]] = json.loads(row["value"])
    return result


def save_settings(data: dict[str, Any]) -> None:
    ensure_data_files()
    with _LOCK:
        conn = _connect()
        for key, value in data.items():
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, json.dumps(value, ensure_ascii=False)),
            )
        conn.commit()
        conn.close()


def run_write(query: str, params: tuple[Any, ...] = ()) -> None:
    ensure_data_files()
    with _LOCK:
        conn = _connect()
        conn.execute(query, params)
        conn.commit()
        conn.close()


def run_many_write(query: str, params_seq: list[tuple[Any, ...]]) -> None:
    ensure_data_files()
    with _LOCK:
        conn = _connect()
        conn.executemany(query, params_seq)
        conn.commit()
        conn.close()


def fetch_all(query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    ensure_data_files()
    with _LOCK:
        conn = _connect()
        rows = conn.execute(query, params).fetchall()
        conn.close()
    return [dict(r) for r in rows]


def fetch_one(query: str, params: tuple[Any, ...] = ()) -> dict[str, Any] | None:
    rows = fetch_all(query, params)
    return rows[0] if rows else None


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def fetch_deadline_examples(limit: int = 15) -> list[str]:
    """Тексты дедлайнов, которые пользователь добавил вручную (для подсказки модели)."""
    ensure_data_files()
    with _LOCK:
        conn = _connect()
        rows = conn.execute(
            "SELECT example_text FROM deadline_user_examples ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()
        conn.close()
    return [str(r["example_text"]) for r in rows if r["example_text"]]
