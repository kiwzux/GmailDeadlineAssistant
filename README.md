# Gmail Deadline Assistant (MVP)

Local-first Gmail extension + Python backend for deadline detection and triage.

## Structure

- `backend/` - FastAPI app, Gmail API integration, local SQLite storage, AI pipeline.
- `extension/` - Chrome extension popup UI (4 tabs).
- `INSTALL_RU.md` - step-by-step setup in Russian.
- `DB_MONITORING_RU.md` - monitoring SQLite DB and useful queries.
- `PROJECT_STRUCTURE_RU.md` - architecture and file-by-file explanation.

## Run backend

```bash
cd backend
python -m venv .venv
source .venv/bin/activate  # Windows: .\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app:app --host 127.0.0.1 --port 8787 --reload
```

## Load extension

1. Open `chrome://extensions`.
2. Enable developer mode.
3. Load unpacked `extension/`.

## Notes

- Requires `backend/google_client_secret.json` for Gmail OAuth.
- LLM provider is configured in Settings (`llm_api_url`, `llm_api_key`) and called once per new message.
- Data is isolated per device: DB file is `backend/data/assistant_<COMPUTERNAME>.db`.
