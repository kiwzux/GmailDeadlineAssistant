# Как следить за базой данных

Проект хранит данные в SQLite: `backend/data/assistant_<COMPUTERNAME>.db`.

## Чем открыть базу

- **DB Browser for SQLite**: самый простой GUI.
- **DBeaver**: универсальный клиент БД.
- **CLI SQLite**: `sqlite3 backend/data/assistant_<COMPUTERNAME>.db`.

## Что смотреть регулярно

- таблица `unread_messages` - непрочитанные письма с дедлайнами;
- таблица `message_deadlines` - дедлайны внутри писем;
- таблица `deadlines` - общий список дедлайнов;
- таблица `topics` - важность подтем (0..100);
- таблица `ai_review_feedback` - ручные примеры, где модель ошиблась (цитата);
- таблица `deadline_user_examples` - примеры дедлайнов от пользователя (кнопка «Нашёл ещё дедлайн» в Gmail), подмешиваются в промпт;
- таблица `ai_audit_log` - последние 10 писем, которые проверяла модель;
- таблица `accounts` - `last_seen_message_id` = последнее письмо, уже обработанное **синхронизацией программы** (не статус «прочитано» в Gmail).
- таблица `processed_messages` - защита от повторного прогона одной и той же почты через нейронку.

## Полезные SQL-запросы

```sql
SELECT id, subject, topic, importance
FROM unread_messages
WHERE is_read = 0
ORDER BY created_at DESC
LIMIT 20;
```

```sql
SELECT text, due_at, expired
FROM deadlines
ORDER BY due_at ASC;
```

```sql
SELECT name, importance
FROM topics
ORDER BY importance DESC;
```

```sql
SELECT example_text, context_subject, created_at
FROM deadline_user_examples
ORDER BY id DESC
LIMIT 20;
```

## Файл-лог последних писем

Для быстрого просмотра есть файл:

- `backend/data/ai_last_10_assistant_<COMPUTERNAME>.json`

В нем лежат последние 10 писем, просмотренных нейронкой (и с дедлайнами, и без дедлайнов).
