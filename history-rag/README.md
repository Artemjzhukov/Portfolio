# Local Knowledge Assistant (RAG) — Design Notes

## Оценка ЕГЭ: Assessment Knowledge Base
Скоринг работ (0/1/2/3) — в `TaskRubric` (`data/criteria/{subject}/task_{N}_{год}.json`,
дискретные ступени `deduction_ladder`). Знание о формате экзамена по годам
(типы заданий, структура КИМ, изменения формата) — отдельные реестры
`data/kb/{subject}_{task_types,exam_years,format_changes}.json`, код —
`app/kb_schemas.py` + `app/services/knowledge_base.py`. Полный дизайн:
[`docs/assessment_knowledge_base.md`](docs/assessment_knowledge_base.md),
решение — [`docs/adr/0001-assessment-kb.md`](docs/adr/0001-assessment-kb.md).
Неверифицированные записи (`status=unverified`) в выдачу не попадают.

## Status
In progress. Current corpus: 5000 documents, 15000 pages, Russian.

## Architecture Decisions
- **Chunking**:D ocuments are currently added to the vector store without splitting. Planned: RecursiveCharacterTextSplitter  
  (~500 tokens, 15% overlap), structure-aware where possible. Rationale: preserves semantic units in historical narratives, avoids splitting events mid-chunk.  
- **Embeddings**: HuggingFace — chosen for Russian/English.
- **Vector Store**: Qdrant (Docker) — cosine similarity, top-k=5.
- **Generation**: Llama 3 8B via Ollama, quantized Q4/Q5 for local 
  inference speed.
- **Hallucination mitigation**: strict context-grounded system prompt + 
  source citation return.

## Why fully local
Source materials are privacy-sensitive (tutor-owned historical archives); 
zero external API calls is a hard requirement, not a default preference.

## Known Gaps (in progress)  
- **Vector dimension conflict handling**: not yet automated. Collection is created only if absent; changing the embedding model requires manual  
  collection recreation. Planned: compare existing collection's vector size against the active embedding model at startup, and either version   
  the collection name or raise an explicit, actionable error.  
- **Pydantic validation**: not yet implemented. Planned: a document schema (content, source, date, topic) validated before ingestion.  
- **Source citations**: format_docs currently concatenates raw page_content with no metadata; answers can't currently cite which document/chunk was used.  
- **Cross-machine portability**: currently relies on localhost defaults for Qdrant/Ollama; environment-variable config exists (QDRANT_HOST, OLLAMA_URL)  
  but hasn't been tested end-to-end on a genuinely separate client/server setup.  
- **Retrieval**: dense-only (top-k=3), no hybrid/BM25, no reranking, no similarity-score threshold — low-relevance results are currently filtered  
  only via the system prompt, not programmatically.  
- **No conversation memory** — each query is stateless.

    
- planned: RAGAS
- Reindexing currently full-batch; incremental upsert planned as corpus grows.

---

# Интеграция с n8n

Готовый воркфлоу: `n8n/workflow.json` (импорт в n8n: Workflows → Import from File).

## Схема потока

```
Webhook (POST /webhook/exam-submission)
  → POST {ASSESSMENT_URL}/process-submission/async   (202 + job_id)
  → Telegram ack ученику ("работа принята, идёт проверка")
  → Respond to Webhook ({ok, job_id})
  → Wait 2 мин → GET /results/{job_id} → (цикл, пока queued/running)
  → IF done|error
      ├─ done  → Telegram короткий отчёт (HTML) → отчёт файлом (.md) → Notion
      └─ error → Telegram преподавателю (TUTOR_CHAT_ID) с причиной
```

## Переменные окружения n8n

| Переменная | Значение |
|---|---|
| `ASSESSMENT_URL` | `http://<host>:8000` (адрес микросервиса) |
| `ASSESSMENT_API_KEY` | значение `API_KEY` из `.env` сервиса |
| `NOTION_DATABASE_ID` | id базы Notion для отчётов |
| `TUTOR_CHAT_ID` | chat_id преподавателя (ветка ошибок) |

> Доступ `$env` в узлах разрешён по умолчанию в self-hosted n8n. Если
> запрещён (`N8N_BLOCK_ENV_ACCESS_IN_NODE=true`) — снимите запрет или
> впишите значения в узлы напрямую.

## Credentials

После импорта привяжите: Telegram (бот, созданный через @BotFather) к узлам
«Telegram …», Notion integration (с доступом к базе) к «Notion Create Page».
Если поле «Parse Settings/HTML» не подтянулось — включите HTML вручную в
узлах «Telegram Short Report» и «Telegram Ack».

## База Notion

Свойства (английские имена — осознанно, для стабильности API):

| Свойство | Тип | Источник |
|---|---|---|
| Name | title | `student_id — дата` |
| Score | number | `total_score` |
| Percentage | number | `percentage` |
| NeedsReview | checkbox | `needs_human_review` (вид «Проверить вручную») |
| SummaryMd | rich_text | `summary_feedback` (полный отчёт) |
| JobId | rich_text | `job_id` (трассировка в docker logs) |
| Student | rich_text | `student_id` |

Дедупликация повторных отправок обеспечена идемпотентностью сервиса
(`reused: true` → Notion-страница не создаётся второй раз).

## Как тестировать

```bash
# сервис поднят (uvicorn или docker compose), n8n открыта:
# 1. Импортируйте workflow.json, привяжите credentials, включите воркфлоу.
# 2. Отправьте тестовый webhook:
curl -X POST "http://<n8n>/webhook/exam-submission" \
  -H "Content-Type: application/json" \
  -d '{"file_bytes":"<base64>","file_name":"work.txt","submission_type":"standard_test","subject_id":"history","student_id":"tg_12345","answer_key":{"1":"3"}}'
# 3. В Telegram: ack → через ~2 мин короткий отчёт + файл; в Notion — страница.
```

## Загрузка корпуса в Qdrant (для RAG-рекомендаций)

Скрипт: `scripts/upload_corpus.py` — обходит каталог, извлекает текст
(.txt/.md/.docx/.pdf), режет на чанки (RecursiveCharacterTextSplitter),
валидирует и грузит в коллекцию `history_docs`.

```bash
# проба (без записи):
python scripts/upload_corpus.py --dir history_database --limit 3 --dry-run
# загрузка части корпуса:
python scripts/upload_corpus.py --dir history_database --limit 5
# загрузка всего + переопределение подключения:
python scripts/upload_corpus.py --dir D:\\corpus --host localhost --port 6333 --collection history_docs
```

- Метаданные: `topic` = имя родительской папки, `doc_date` = год из имени файла.
- Чанки: 800 символов / перекрытие 150 (настраивается).
- Пример микрокорпуса для проверки: `scripts/sample_corpus/` (реформы
  Александра II, 2 файла + карта). Проверка поиска после загрузки — `docker cp`
  `scripts/verify_rag.py` в контейнер и `python /tmp/verify_rag.py`
  (с `-e PYTHONPATH=/srv -w /srv`).
- Эмбеддинги — та же модель, что при создании коллекции
  (`paraphrase-multilingual-MiniLM-L12-v2`); смена модели = пересоздание
  коллекции (иначе размерность не совпадёт).

### Иллюстрации (фото людей, карты) — без OCR

```bash
# рядом с фото можно положить captions.json: {"файл.jpg": "Подпись для поиска"}
python scripts/upload_corpus.py --dir scripts\\sample_corpus --images --host localhost --port 6333
```

- Файлы копируются в `data/media/<topic>/` (bind mount в compose), в Qdrant
  создаётся точка с подписью и полем `image` (относительный путь).
- Сервис раздаёт их по HTTP: `http://<host>:8000/media/<topic>/<file>` —
  эти ссылки попадают в `recommended_topics` отчёта (🖼). Для публичного
  сервера задай `PUBLIC_MEDIA_URL` в `.env` (напр. `http://vps:8000/media`).
- OCR для иллюстраций не выполняется (по договорённости): вектор строится по
  подписи из `captions.json` или по теме+имени файла. Форматы: jpg/jpeg/png/webp
  (HEIC от телефонов сначала конвертируй в JPEG).
- Не поддерживается: если подпись-файл не задан и имя файла нерговорящее,
  поиск найдёт иллюстрацию только по теме — подписи (`captions.json`) сильно
  улучшают поиск.

---

# Микросервис оценки работ (EGE & Standard Tests)

FastAPI-сервис в `app/`: принимает работу ученика от n8n, распознаёт текст
(PDF/DOCX напрямую, изображения/сканы — Vision OCR), проверяет и возвращает
структурированный отчёт на русском для Notion/Telegram.

## API

### `POST /process-submission`

Вход (JSON):

```json
{
  "file_bytes": "<base64>",              // ИЛИ "file_url": "https://..."
  "file_name": "work.jpg",               // опционально, помогает определить тип
  "submission_type": "standard_test",    // "standard_test" | "ege_exam"
  "subject_id": "history",               // имя папки рубрик в data/criteria/
  "student_id": "tg_12345",              // telegram_chat_id
  "answer_key": {"1": "3", "2": "5"}     // ОПЦИОНАЛЬНО: переопределяет эталоны из data/answer_keys/{subject_id}.json
}
```

Эталонные ответы могут храниться в сервисе: `data/answer_keys/{subject_id}.json`:

```json
{
  "schema_version": 1,
  "subject_id": "history",
  "answers": {"1": "3", "2": "5", "3": "Александр Второй"}
}
```

Приоритет: `payload.answer_key` (явное переопределение) → файл хранилища.
Если эталонов нет нигде, `standard_test` помечается для ручной проверки,
а не падает.

Выход — `AssessmentResult`: `total_score`, `max_possible_score`, `percentage`,
`summary_feedback` (Markdown, русский), `task_breakdown[]` (`status`:
`Correct | Partially Correct | Incorrect | Not Submitted`, `deduction_reason`,
`recommended_topics` из RAG), `needs_human_review`, `warnings[]`.

Авторизация: если в `.env` задан `API_KEY`, запрос должен содержать заголовок
`X-API-Key: <значение>`.

### `GET /health`

`{"status": "ok", "llm_provider": "...", "qdrant_ready": bool}`

### Асинхронный путь (рекомендуется для n8n)

Полная оценка ЕГЭ занимает минуты — n8n не должен ждать по HTTP. Схема:
webhook → `POST /process-submission/async` → мгновенный ack в Telegram →
опрос → отправка отчёта.

```
POST /process-submission/async          # 202 {"job_id", "status": "queued", "reused"}
GET  /results/{job_id}                  # {"status": "queued|running|done|error", "result": {...}}
```

- Повторный POST того же submission (ученик + файл + ключи + рубрики) →
  **мгновенный 200 с готовым результатом** и `reused: true` — двойной оплаты
  LLM и дубликатов в Notion нет (идемпотентность по SHA-256 входа).
- Джобы хранятся в SQLite (`JOBS_DB_PATH`, по умолчанию
  `assessment_jobs.db`) — это же и audit log: кто, когда, с каким файлом,
  с каким результатом/ошибкой. Зависшая (>20 мин) queued/running джоба
  автоматически перезапускается; `error`-джоба перезапускается при повторном
  POST.

## Как оценивается

- **standard_test** — детерминированно: нормализация (регистр, ё→е, пунктуация,
  числа «03»=«3»), толерантность к опечаткам (fuzzy ≥ 0.85), множества для
  мультивыбора («1,3,4» = «4,1,3»). Баллы бинарные.
- **ege_exam** — часть 1 по `answer_key`; часть 2 по рубрикам
  `data/criteria/{subject}/task_{N}.json` через LLM со строгим JSON-выходом.
  Балл LLM выбирает только из дискретных ступеней рубрики
  (`deduction_ladder`), любое снижение требует дословной цитаты из ответа и
  причины; спорные оценки помечаются `needs_human_review` и идут на ручную
  проверку (Notion). Критерии с `factcheck_topics` дополнительно проверяются
  по хранилищу Qdrant.

## Рубрики

Формат — `TaskRubric` из `app/schemas.py`. Инварианты, проверяемые Pydantic:
`sum(criteria.max_points) == max_points`, у каждого критерия ровно одна
ступень с `points == max_points` и одна с `points == 0`, уникальные `K*`-ID.

В комплекте: `history/task_18_2025.json` … `task_21_2025.json` — рабочие рубрики
2025 г. (аргументация, причинно-следственные связи, анализ ситуации, сравнение).
`social_studies/examples/essay_mini_2015_2021.json` — **пример** мини-сочинения
2016–2021 гг.: он не ФИПИ, лежит вне шаблона `task_*.json` и поэтому в
`load_rubrics` не попадает. Официальной рубрики задания 24 (план, критерии
24.1/24.2) в комплекте нет намеренно — см. `docs/kb_social_studies_task_type_taxonomy.md`,
решение D4.

**Как добавить задание 22–27** (скопируйте и заполните):

```json
{
  "schema_version": 1,
  "subject_id": "history",
  "task_number": 22,
  "year_variant": "2025",
  "max_points": 2,
  "part": 2,
  "criteria": [
    {
      "criterion_id": "K1",
      "title_ru": "Название критерия",
      "description_ru": "Что должен сделать ученик.",
      "max_points": 1,
      "deduction_ladder": [
        {"points": 0, "condition_ru": "Когда ставится 0"},
        {"points": 1, "condition_ru": "Когда ставится 1"}
      ],
      "factcheck_topics": []
    }
  ]
}
```

Правила: имя файла `task_{N}.json` в папке предмета; сумма
`criteria[].max_points` строго равна `max_points`; каждая ступень — дискретный
балл из официальной шкалы. Все файлы автоматически проверяются тестом
`TestAllRubricsOnDisk` (инварианты + лестницы) — запустите `pytest` после
добавления. `factcheck_topics` — темы для RAG-фактчека: заполняйте, если
критерий может быть нарушен фактической ошибкой (дата, событие, личность).

## Запуск

```bash
docker compose up --build        # FastAPI на :8000, Qdrant на :6333
# локально:
pip install -r requirements.txt
uvicorn app.main:app --port 8000
```

Тесты: `.venv\Scripts\python -m pytest tests -q` (57 тестов, LLM замокан).
Смоук-тест: поднять сервер и выполнить `.venv\Scripts\python scripts\smoke_test.py`.

## Настройки (.env)

`LLM_PROVIDER=openai|ollama`, `OPENAI_API_KEY`, `OPENAI_EVAL_MODEL`,
`OPENAI_OCR_MODEL` (Vision OCR рукописей требует OpenAI: Llama/llava
недостаточны для строгой транскрипции), `QDRANT_HOST/PORT/COLLECTION`,
`CONSISTENCY_VOTES` (медиана из N голосов для спорных критериев),
`OCR_CONFIDENCE_THRESHOLD`, `RAG_TOP_K`, `API_KEY`.

### OpenRouter вместо OpenAI

Любой OpenAI-совместимый провайдер работает через `LLM_BASE_URL`:

```env
LLM_PROVIDER=openai
LLM_BASE_URL=https://openrouter.ai/api/v1
OPENAI_API_KEY=sk-or-v1-...
OPENAI_EVAL_MODEL=openai/gpt-4o
OPENAI_OCR_MODEL=openai/gpt-4o
LLM_STRICT_JSON=false   # если модель не поддерживает Structured Outputs
```

При `LLM_STRICT_JSON=false` сервис переключается на `json_object`-режим:
схема встраивается в промпт, ответ валидируется Pydantic и при невалидном
JSON повторяется запрос (retry) — защита от галлюцинаций сохраняется.

## Известные ограничения

- Vision OCR — только через OpenAI; при `LLM_PROVIDER=ollama` изображения и
  сканы возвращают ошибку 502 с понятным сообщением.
- `percentage` и статусы считаются кодом, LLM не влияет на подсчёт итогов.
- Файлы > `MAX_FILE_MB` по `file_url` отклоняются с 413.

### Telegram-отправка

Ответ содержит готовые пейлоады:
- `telegram_short` — короткое HTML-сообщение (≤3500 знаков): балл + топ-3
  проблемных задания. Отправлять с `parse_mode=HTML`.
- `summary_feedback` — полный отчёт; отправлять **файлом** (send_document),
  а не сообщением.

Историю решений и правок по фазам см. `CHANGELOG.md` (рус.) и
`CHANGELOG_EN.md` (англ.). Логи: каждый этап пишет `job=<id>` (docker logs).

---

# Дашборд ученика (HTML)

- `POST /dashboard/token` (JSON: `student_id`, `telegram_chat_id`, `ttl_hours?=72`) —
  выпускает одноразовую ссылку `{PUBLIC_BASE_URL}/dashboard/{student_id}?token=...`,
  старые токены пары отзываются. Telegram-бот вызывает для команды `/dashboard`.
- `GET /dashboard/{student_id}?token=...` — русский мобильный HTML: итог,
  последние работы (≤10), разбор заданий, план повторения с материалами.
  Ссылка одноразовая (TTL 72 ч); чат сверяется по БД токена.

## Материалы для закрепления тем (ведёт учитель)

Два источника; JSON материалов хранится в репозитории, а `data/media/` —
локальный каталог, игнорируемый git:
1. `data/media/<тема>/*` — файлы прикрепляются к строке темы **автоматически**
   (заголовок = имя файла, ссылка `/media/<тема>/<файл>`). Каталог не
   коммитится в git и монтируется в контейнер через bind mount.
2. `data/materials/{subject_id}.json` — тренажёры и внешние ссылки (в репозитории):

```json
{
  "schema_version": 1,
  "subject_id": "history",
  "topics": {
    "Отмена крепостного права": [
      {"title_ru": "Тренажёр", "url": "https://...", "kind": "link"}
    ]
  }
}
```

Тема сопоставляется со строкой `recommended_topics` проваленных заданий
(регистр и кавычки не важны). `kind`: `link` | `pdf` | `file`.

---

# Фоновый синк результатов (Notion + Telegram push)

После успешной оценки `_run_job` выпускает одноразовый токен дашборда и
планирует неблокирующую отправку (поток-демон, API не ждёт):
- `NOTION_WEBHOOK_URL=` — POST JSON `NotionSyncPayload` (ученик, тест, балл, %,
  ISO-дата, `dashboard_url`, `job_id`, флаг ревью). Только по тестам —
  HTML-дашборд, как раньше, ведёт отчётность по всем материалам.
- `TELEGRAM_WEBHOOK_URL=` — POST JSON `TelegramResultMessage` (HTML ≤4096,
  текст «Вариант проверен! Ваш результат: X из Y (Z%)», ссылка — отдельным полем).
- Пусто = канал выключен (тихий пропуск). Ошибки сети — в лог `job=<id>`, API не падает.
- Оба URL — generic HTTPS-вебхуки n8n-релея (он уже умеет доставлять в Notion/Telegram).

Вход от n8n расширен: `telegram_chat_id` (иначе пуш некому слать),
`student_name` (иначе в Notion уходит `student_id`).

