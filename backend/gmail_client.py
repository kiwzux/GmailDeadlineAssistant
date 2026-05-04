from __future__ import annotations

import base64
import re
from pathlib import Path
from typing import Any

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build


SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
    "https://www.googleapis.com/auth/calendar.events",
]


def token_path(data_dir: Path, email: str) -> Path:
    safe = email.replace("@", "_at_").replace(".", "_")
    return data_dir / f"token_{safe}.json"


def connect_account(data_dir: Path, client_secret_path: Path) -> str:
    flow = InstalledAppFlow.from_client_secrets_file(str(client_secret_path), SCOPES)
    creds = flow.run_local_server(port=0)
    service = build("gmail", "v1", credentials=creds, cache_discovery=False)
    profile = service.users().getProfile(userId="me").execute()
    email = profile["emailAddress"]
    token_path(data_dir, email).write_text(creds.to_json(), encoding="utf-8")
    return email


def load_service(data_dir: Path, email: str):
    path = token_path(data_dir, email)
    if not path.exists():
        raise FileNotFoundError(f"Не найден токен для аккаунта {email}")
    creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        path.write_text(creds.to_json(), encoding="utf-8")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


def fetch_message(service, message_id: str) -> dict[str, Any]:
    return (
        service.users()
        .messages()
        .get(userId="me", id=message_id, format="full")
        .execute()
    )


def list_messages(service, query: str | None = None, max_results: int = 10) -> list[dict[str, Any]]:
    resp = (
        service.users()
        .messages()
        .list(userId="me", q=query, maxResults=max_results)
        .execute()
    )
    return resp.get("messages", [])


def get_header(msg: dict[str, Any], header_name: str) -> str:
    for header in msg.get("payload", {}).get("headers", []):
        if header.get("name", "").lower() == header_name.lower():
            return header.get("value", "")
    return ""


def _strip_html(html: str) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text)
    return text.strip()


def decode_message_body(msg: dict[str, Any]) -> str:
    """Собирает весь текст письма: все text/plain части, иначе text/html (очищенный)."""
    payload = msg.get("payload", {})
    plain_parts: list[str] = []
    html_parts: list[str] = []

    def walk(part: dict[str, Any]) -> None:
        mime = (part.get("mimeType") or "").lower()
        body = part.get("body", {}).get("data")
        if body:
            raw = base64.urlsafe_b64decode(body + "===").decode("utf-8", errors="ignore")
            if mime == "text/plain" and raw.strip():
                plain_parts.append(raw.strip())
            elif mime == "text/html" and raw.strip():
                html_parts.append(raw.strip())
        for sub in part.get("parts", []) or []:
            walk(sub)

    walk(payload)
    if plain_parts:
        return "\n\n".join(plain_parts)
    if html_parts:
        return _strip_html("\n\n".join(html_parts))
    return ""


def mark_as_read(service, message_id: str) -> None:
    service.users().messages().modify(
        userId="me", id=message_id, body={"removeLabelIds": ["UNREAD"]}
    ).execute()


def add_star(service, message_id: str) -> None:
    service.users().messages().modify(
        userId="me", id=message_id, body={"addLabelIds": ["STARRED"]}
    ).execute()


def load_calendar_service(data_dir: Path, email: str):
    path = token_path(data_dir, email)
    if not path.exists():
        raise FileNotFoundError(f"Не найден токен для аккаунта {email}")
    creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        path.write_text(creds.to_json(), encoding="utf-8")
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def create_calendar_event(service, summary: str, due_at: str, description: str = "") -> str:
    event = {
        "summary": summary,
        "description": description,
        "start": {"dateTime": due_at.replace(" ", "T") + ":00+03:00", "timeZone": "Europe/Moscow"},
        "end": {"dateTime": due_at.replace(" ", "T") + ":30+03:00", "timeZone": "Europe/Moscow"},
    }
    created = service.events().insert(calendarId="primary", body=event).execute()
    return created["id"]


def update_calendar_event(service, event_id: str, summary: str, due_at: str, description: str = "") -> None:
    event = {
        "summary": summary,
        "description": description,
        "start": {"dateTime": due_at.replace(" ", "T") + ":00+03:00", "timeZone": "Europe/Moscow"},
        "end": {"dateTime": due_at.replace(" ", "T") + ":30+03:00", "timeZone": "Europe/Moscow"},
    }
    service.events().update(calendarId="primary", eventId=event_id, body=event).execute()


def delete_calendar_event(service, event_id: str) -> None:
    service.events().delete(calendarId="primary", eventId=event_id).execute()
