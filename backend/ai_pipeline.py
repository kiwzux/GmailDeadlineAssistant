from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from urllib import error, request
from urllib.parse import urlparse

from storage import fetch_deadline_examples, get_settings


@dataclass
class DeadlineItem:
    text: str
    context: str
    due_at: str
    topic: str


@dataclass
class AnalysisResult:
    summary: str
    deadlines: list[DeadlineItem]
    checked_by_llm: bool
    error_type: str = ""
    error_message: str = ""


SYSTEM_PROMPT = """Ты анализатор email-писем для ассистента дедлайнов.
Вход:
- тема письма
- дата/время отправки письма
- текст письма

Сделай строго по шагам:
1) Найди ВСЕ дедлайны из темы и текста письма (их может быть несколько).
2) Учитывай относительные даты: "сегодня", "завтра", "послезавтра", "в понедельник", "в мае" и похожие,
   используя дату отправки письма как опорную, 3.05.2026 - это воскресенье.
3) Для каждого дедлайна верни:
   - text: короткое действие (пример: "идем завтра гулять" -> "прогулка")
   - context: короткий фрагмент письма-основание
   - due_at: дата и время в формате "YYYY-MM-DD HH:MM"
   - topic: конкретная небольшая тема (например: "оплата", "курсы", "конференции", "договор", "доставка", "билеты", "налоги", "вебинар", "документы"). Не используй слишком общие категории без необходимости.
4) Если время в письме не указано, ставь "00:00".
5) Сократи письмо до связного краткого summary: убрать воду, оставить суть.

Правила:
- Ничего не выдумывай.
- Если дедлайнов нет, верни пустой список deadlines.
- Ответ строго JSON-объект без markdown и комментариев.

Формат:
{
  "summary": "краткая связная суть",
  "deadlines": [
    {
      "text": "краткое действие",
      "context": "фрагмент письма",
      "due_at": "YYYY-MM-DD HH:MM",
      "topic": "сфера"
    }
  ]
}
"""


def _safe_text(value: Any, fallback: str = "") -> str:
    if value is None:
        return fallback
    text = str(value).strip()
    return text or fallback


def _normalize_llm_url(url: str) -> str:
    raw = _safe_text(url)
    if not raw:
        return ""
    parsed = urlparse(raw)
    if not parsed.scheme:
        raw = f"https://{raw}"
    return raw


def _build_auth_headers(api_key: str, provider: str = "openai") -> dict[str, str]:
    key = _safe_text(api_key)
    if not key:
        return {}
    
    # GigaChat special auth
    if provider == "gigachat":
        return {"Authorization": f"Bearer {key}"}
    
    # Standard OpenAI-like auth
    if key.lower().startswith("authorization:"):
        return {"Authorization": key.split(":", 1)[1].strip()}
    if key.startswith(("Bearer ", "Api-Key ", "Basic ", "OAuth ")):
        return {"Authorization": key}
    if key.lower().startswith("x-api-key:"):
        return {"x-api-key": key.split(":", 1)[1].strip()}
    return {"Authorization": f"Bearer {key}"}


def _detect_provider(url: str, settings: dict) -> str:
    """Определяет провайдера по URL или явной настройке"""
    provider = _safe_text(settings.get("llm_provider", "")).lower()
    if provider:
        return provider
    
    url_lower = url.lower()
    if "gigachat" in url_lower or "sberbank" in url_lower:
        return "gigachat"
    elif "yandex" in url_lower or "yandexcloud" in url_lower:
        return "yandex"
    elif "openrouter" in url_lower:
        return "openrouter"
    elif "groq" in url_lower:
        return "groq"
    elif "cerebras" in url_lower:
        return "cerebras"
    elif "github" in url_lower or "models.inference" in url_lower:
        return "github"
    return "openai"


def _build_payload(prompt: str, model: str, provider: str) -> dict[str, Any]:
    """Строит payload в зависимости от провайдера"""
    if provider == "gigachat":
        # GigaChat использует немного другой формат
        return {
            "model": model or "GigaChat",
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.1,
            "max_tokens": 2000,
        }
    elif provider == "yandex":
        # YandexGPT специфичный формат
        return {
            "modelUri": model or "gpt://latest/yandexgpt-lite",
            "completionOptions": {
                "temperature": 0.1,
                "maxTokens": 2000,
            },
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
        }
    else:
        # OpenAI-compatible (OpenRouter, Groq, Cerebras, GitHub)
        return {
            "model": model or "gpt-4o-mini",
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": prompt},
            ],
            "temperature": 0.1,
            "response_format": {"type": "json_object"},
        }


def _extract_json(text: str) -> dict[str, Any]:
    cleaned = _safe_text(text)
    if not cleaned:
        return {}
    try:
        loaded = json.loads(cleaned)
        return loaded if isinstance(loaded, dict) else {}
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{[\s\S]*\}", cleaned)
    if not match:
        return {}
    try:
        loaded = json.loads(match.group(0))
        return loaded if isinstance(loaded, dict) else {}
    except json.JSONDecodeError:
        return {}


def _normalize_due_at(value: str) -> str:
    raw = _safe_text(value)
    if not raw:
        return ""
    try:
        dt = datetime.fromisoformat(raw.replace("T", " ").replace("Z", ""))
        return dt.strftime("%Y-%m-%d %H:%M")
    except ValueError:
        pass
    m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:\s+(\d{2}:\d{2}))?$", raw)
    if not m:
        return ""
    return f"{m.group(1)} {m.group(2) or '00:00'}"


def _normalize_deadlines(raw_deadlines: Any) -> list[DeadlineItem]:
    if not isinstance(raw_deadlines, list):
        return []
    result: list[DeadlineItem] = []
    for row in raw_deadlines:
        if not isinstance(row, dict):
            continue
        text = _safe_text(row.get("text"))
        due_at = _normalize_due_at(_safe_text(row.get("due_at")))
        if not text or not due_at:
            continue
        result.append(
            DeadlineItem(
                text=text[:200],
                context=_safe_text(row.get("context"), text)[:400],
                due_at=due_at,
                topic=_safe_text(row.get("topic"), "Прочее")[:100],
            )
        )
    return result


import ssl

import ssl

def _call_llm(subject: str, body: str, sent_at: str) -> tuple[dict[str, Any], str, str]:
    settings = get_settings()
    llm_url = _normalize_llm_url(_safe_text(settings.get("llm_api_url")))
    llm_key = _safe_text(settings.get("llm_api_key"))
    llm_model = _safe_text(settings.get("llm_model"))
    
    if not llm_url or not llm_key:
        return {}, "config_missing", "llm_api_url или llm_api_key не заполнены"
    
    provider = _detect_provider(llm_url, settings)
    
    # Для GigaChat может понадобиться отдельный ключ
    if provider == "gigachat":
        llm_key = _safe_text(settings.get("gigachat_api_key", llm_key))
        llm_model = _safe_text(settings.get("gigachat_model", llm_model or "GigaChat"))

    examples = fetch_deadline_examples(limit=8)
    examples_block = "\n".join(f"- {item}" for item in examples) if examples else "- (нет примеров)"
    user_prompt = (
        f"Тема письма:\n{subject or 'Без темы'}\n\n"
        f"Дата/время отправки:\n{sent_at}\n\n"
        f"Текст письма:\n{body}\n\n"
        f"Примеры пользовательских дедлайнов:\n{examples_block}\n"
    )
    
    payload = _build_payload(user_prompt, llm_model, provider)
    headers = {"Content-Type": "application/json", **_build_auth_headers(llm_key, provider)}
    
    req = request.Request(
        llm_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    
    # SSL-контекст для GigaChat
    ssl_context = None
    if provider == "gigachat":
        ssl_context = ssl._create_unverified_context()
    
    try:
        with request.urlopen(req, timeout=30, context=ssl_context) as response:
            raw_text = response.read().decode("utf-8", errors="ignore")
    except error.HTTPError as exc:
        if provider == "gigachat" and exc.code == 403:
            return {}, "ssl_error", "GigaChat: возможно, требуется отключить проверку SSL (verify_ssl_certs=False) или установить сертификат"
        return {}, "http_error", f"HTTP {exc.code}"
    except error.URLError as exc:
        error_msg = _safe_text(exc.reason, "network error")
        if "SSL" in error_msg or "CERTIFICATE" in error_msg:
            return {}, "ssl_error", f"SSL ошибка: {error_msg} — для GigaChat добавьте verify_ssl_certs=False в настройках"
        return {}, "network_error", error_msg
    except TimeoutError:
        return {}, "timeout", "request timeout"
    except Exception as exc:
        return {}, "request_error", _safe_text(exc, "request error")
    
    # 🔥 ВОТ ЭТУ ЧАСТЬ ВЫ УДАЛИЛИ — ВЕРНИТЕ ЕЁ!
    # ========= НАЧАЛО ПАРСИНГА =========
    outer = _extract_json(raw_text)
    
    # GigaChat ответ может быть в другом формате
    if provider == "gigachat" and "choices" in outer:
        try:
            content = outer["choices"][0]["message"]["content"]
            inner = _extract_json(_safe_text(content))
            if inner:
                return inner, "", ""
        except (KeyError, IndexError, TypeError):
            pass
    
    # OpenAI-compatible формат (OpenRouter, Groq, Cerebras, GitHub)
    if "choices" in outer:
        try:
            content = outer["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            return {}, "invalid_response_shape", "response has no choices[0].message.content"
        inner = _extract_json(_safe_text(content))
        if not inner:
            return {}, "invalid_json_content", "message.content is not valid JSON object"
        return inner, "", ""
    
    # YandexGPT формат
    if "result" in outer:
        try:
            content = outer["result"]["alternatives"][0]["message"]["text"]
            inner = _extract_json(_safe_text(content))
            if inner:
                return inner, "", ""
        except (KeyError, IndexError, TypeError):
            pass
    
    if not outer:
        return {}, "invalid_json_response", "response is not valid JSON object"
    return outer, "", ""


def analyze_message(subject: str, body: str, sent_at: str) -> AnalysisResult:
    payload, error_type, error_message = _call_llm(subject, body, sent_at)
    if error_type:
        return AnalysisResult(
            summary="",
            deadlines=[],
            checked_by_llm=False,
            error_type=error_type,
            error_message=error_message,
        )
    summary = _safe_text(payload.get("summary"))
    deadlines = _normalize_deadlines(payload.get("deadlines"))
    return AnalysisResult(summary=summary[:1000], deadlines=deadlines, checked_by_llm=True)


def detect_deadlines(body: str, sent_at: str, subject: str = "Без темы") -> list[DeadlineItem]:
    result = analyze_message(subject, body, sent_at)
    return result.deadlines if result.checked_by_llm else []


def _topic_similarity(a: str, b: str) -> float:
    aa = set(_safe_text(a).lower().split())
    bb = set(_safe_text(b).lower().split())
    if not aa or not bb:
        return 0.0
    return len(aa & bb) / len(aa | bb)


def estimate_topic_importance(topic: str, topics_data: dict[str, Any]) -> int:
    topic_name = _safe_text(topic, "Прочее")
    rows = topics_data.get("topics", []) if isinstance(topics_data, dict) else []
    best_score: int | None = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        name = _safe_text(row.get("name"))
        try:
            score = int(row.get("importance", 50))
        except (TypeError, ValueError):
            score = 50
        if _topic_similarity(topic_name, name) >= 0.8:
            best_score = score if best_score is None else max(best_score, score)
    if best_score is None:
        return 60
    return max(0, min(100, best_score))