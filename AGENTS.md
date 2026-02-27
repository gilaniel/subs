# AGENTS.md — Полное руководство для AI-агентов

## Описание проекта

**Subtitle Automation Dashboard** — локальный веб-инструмент для автоматизации транскрипции видео и генерации субтитров. Написан на Python (FastAPI) + HTML/Jinja2 (Alpine.js + Tailwind CSS). Данные хранятся в SQLite + JSON-файлах на файловой системе.

## Стек технологий

| Слой | Технология | Заметки |
|------|-----------|---------|
| Backend | FastAPI + Uvicorn | `app/main.py` — entry point |
| ORM | SQLAlchemy | SQLite (`subs.db`) |
| Settings | Pydantic Settings | `.env`, `app/config.py` |
| Frontend | Jinja2 + Alpine.js + Tailwind CSS | Single-page в `templates/project.html` |
| Static assets | `static/` — локальные фоллбэки | Tailwind, Alpine.js, HTMX (для офлайн-работы) |
| Транскрипция | Sonix API | `app/services/sonix.py` |
| AI-верификация | Google Gemini API | Flash → Pro fallback, `app/services/gemini_verifier.py` |
| AI-дубляж | Google Gemini 3 Pro | Index-based segmentation, `app/services/dub_segmenter.py` |
| Видео/Аудио | FFmpeg | `ffmpeg.exe`, `ffprobe.exe` в корне проекта |
| Тесты | Pytest | `tests/` — 221 тест |

## Структура БД

### Таблица `projects`
| Поле | Тип | Описание |
|------|-----|----------|
| `id` | INTEGER PK | - |
| `name` | VARCHAR(255) | Имя проекта |
| `folder_path` | VARCHAR(500) | Абсолютный путь к папке |
| `created_at` | DATETIME | Auto |
| `updated_at` | DATETIME | Nullable |

### Таблица `video_files`
| Поле | Тип | Описание |
|------|-----|----------|
| `id` | INTEGER PK | - |
| `project_id` | FK → projects | - |
| `filename` | VARCHAR(255) | `video.mp4` |
| `relative_path` | VARCHAR(500) | `inbox/video.mp4` |
| `status` | VARCHAR(20) | `new` / `processing` / `done` / `error` |
| `language` | VARCHAR(10) | `ru`, `en`, `fr` |
| `discovered_at` | DATETIME | Время сканирования |
| `processed_at` | DATETIME | Nullable |
| `error_message` | VARCHAR(1000) | Nullable |
| `sonix_media_id` | VARCHAR(100) | ID в Sonix API |
| `scenario_path` | VARCHAR(500) | Путь к `.txt` сценарию |
| `verify_status` | VARCHAR(20) | `idle` / `uploading` / `waiting` / `splitting` / `verifying N/M\|...` / `merging` / `done` / `error` |
| `verify_error` | VARCHAR(1000) | Nullable |
| `proof_status` | VARCHAR(20) | `not_started` / `in_progress` / `approved` |
| `proof_edit_count` | INTEGER | Счётчик правок |
| `enrich_status` | VARCHAR(50) | `idle` / `enriching N/M` / `enrichment_done` / `enrichment_error` |
| `file_size` | INTEGER | Bytes, nullable |
| `duration` | FLOAT | Seconds, nullable |
| `codec` | VARCHAR(50) | `h264`, `hevc`, nullable |
| `width` / `height` | INTEGER | Nullable |

### Таблица `transcription_results`
| Поле | Тип | Описание |
|------|-----|----------|
| `id` | INTEGER PK | - |
| `video_id` | FK → video_files | UNIQUE |
| `json_path` | VARCHAR(500) | Путь к RAW JSON |
| `verified_json_path` | VARCHAR(500) | Путь к AI-verified JSON, nullable |
| `created_at` | DATETIME | Auto |

## Файловая система: хранение данных

Транскрипты хранятся как JSON-файлы в `{project_folder}/output/`:

```
project_folder/
├── inbox/              # Исходные MP4-файлы
├── output/             # Результаты обработки
│   ├── video_transcript_raw.json      # RAW транскрипт от Sonix
│   ├── video_transcript_verified.json # AI-verified транскрипт
│   ├── video_dub.json                 # Dub JSON (phrase-level, для ElevenLabs)
│   ├── video_waveform.json            # Кеш waveform пиков
│   └── segments/       # Сегменты для длинных видео
│       ├── seg_000.mp4
│       ├── seg_000_verified.json
│       ├── seg_001.mp4
│       └── ...
```

### Корень проекта

```
SUBS_PROJECT/
├── app/                # Backend (FastAPI)
│   ├── main.py         # Entry point, static mount
│   ├── config.py       # Pydantic Settings
│   ├── database.py     # SQLAlchemy session
│   ├── models/         # SQLAlchemy models
│   ├── routers/        # API endpoints
│   ├── schemas/        # Pydantic schemas
│   └── services/       # Бизнес-логика
├── templates/          # Jinja2 шаблоны
│   ├── base.html       # Layout + CDN fallback + inline SVG favicon
│   ├── index.html      # Список проектов
│   └── project.html    # SPA: плеер + waveform + субтитры (~2100 строк)
├── static/             # Локальные CDN fallback (офлайн)
│   ├── tailwind.js
│   ├── alpine.min.js
│   ├── htmx.min.js
│   └── htmx-json-enc.js
├── prompts/            # Промпты для AI
│   ├── verify_wordline.txt  # Верификация субтитров
│   ├── verify_subtitles.txt # Проверка субтитров
│   └── enrich_dub.txt       # Дубляж-сегментация
├── tests/              # Pytest тесты (180 тестов)
├── ffmpeg.exe / ffprobe.exe  # FFmpeg бинарники
├── subs.db             # SQLite БД
├── requirements.txt    # Python зависимости
├── .env                # Конфигурация (не в git)
└── AGENTS.md           # Инструкции для AI-агентов
```

## Формат транскрипта (JSON)

Массив word-level объектов:
```json
[
  {"word": "Привет", "start": 0.5, "end": 1.0, "speaker": "Speaker 1", "type": "word"},
  {"word": ",", "start": 1.0, "end": 1.0, "speaker": "Speaker 1", "type": "punctuation"}
]
```

Идентификация слов — по `start` timestamp (tolerance ±0.005s). **НЕ** по индексу массива.

## API Endpoints (роутеры)

### `app/routers/projects.py` — `/api/projects`
- `GET /` — список проектов
- `POST /` — создать проект (name + folder_path)
- `GET /{id}` — проект по ID
- `PUT /{id}` — обновить
- `DELETE /{id}` — удалить (каскад)
- `POST /{id}/scan` — сканировать `inbox/` на новые `.mp4`

### `app/routers/videos.py` — `/api/videos`
- `GET /project/{project_id}` — список видео
- `GET /{id}` — видео по ID
- `GET /{id}/status` — статус обработки
- `POST /{id}/process` — запустить транскрипцию (Sonix)
- `PATCH /{id}/language` — обновить язык
- `POST /{id}/reset` — сбросить на `new`
- `GET /{id}/stream` — стриминг видео (Range request)
- `GET /{id}/waveform` — пики waveform (кеш)
- `PATCH /{id}/scenario` — привязать сценарий
- `POST /{id}/verify` — запустить AI-верификацию
- `GET /{id}/verify-status` — статус верификации
- `POST /{id}/reverify-range` — переверификация диапазонов
- `POST /{id}/approve-proof` — подтвердить корректуру

### `app/routers/exports.py` — `/api/exports`
- `GET /{id}/raw-json` — скачать RAW транскрипт
- `GET /{id}/verified-json` — скачать AI-verified
- `GET /{id}/anomalies?source=ai` — детекция аномалий
- **Word CRUD** (query param `source=raw|ai`, `force=true` для обхода approved guard):
  - `PATCH /{id}/words/{word_start}` — редактировать слово
  - `POST /{id}/words` — добавить слово
  - `DELETE /{id}/words/{word_start}` — удалить слово
  - ⚠️ Все Word CRUD возвращают **409 Conflict** если `proof_status == "approved"` и `force != true`
- **Speaker management** (также защищены approved guard):
  - `PATCH /{id}/speakers` — bulk assign speaker к time range (`{start, end, speaker}`)
  - `PATCH /{id}/speakers/rename` — глобально переименовать спикера (`{old_name, new_name}`)
- `GET /{id}/vtt` — экспорт VTT
- `GET /{id}/minutes` — экспорт Minutes(SRT)
- **Dub export** (дубляж):
  - `POST /{id}/enrich-dub` — запустить AI-сегментацию (фоновая задача)
  - `GET /{id}/enrich-status` — статус обогащения
  - `GET /{id}/dub-json` — скачать готовый dub JSON

### Хелперы `exports.py`
- `_resolve_json_path(video, source, db)` — возвращает путь к raw или verified JSON
- `_load_words(path)` / `_save_words(path, words)` — чтение/запись JSON
- `_track_proof_edit(video, db)` — инкремент `proof_edit_count`, установка `proof_status = "in_progress"`
- `_check_approved_guard(video, force)` — 409 если файл approved и `force=False`

## Сервисы (бизнес-логика)

### `sonix.py` — Sonix API клиент
Загрузка аудио в Sonix API, ожидание транскрипции, получение word-level JSON.

### `transcription.py` — фоновая задача
Извлечение MP3 из MP4 через FFmpeg → отправка в Sonix → сохранение JSON и метаданных в БД.

### `transcript_validator.py` — валидация
- Проверка формата JSON (массив объектов с обязательными полями)
- Очистка пустых слов
- Проверка drift таймстемпов (слова не дальше 5с от предыдущего)
- Мёрж дубликатов (одинаковые start/end)

### `gemini_verifier.py` — AI-верификация
- Отправка видео + RAW JSON в Google Gemini API
- Стратегия: Flash модель → Pro fallback при ошибках
- Retry с exponential backoff
- Для длинных видео (>7 мин): автоматическая сегментация → верификация по частям → мёрж
- Resume: уже верифицированные сегменты пропускаются

### `video_splitter.py` — сегментация
- Разбиение видео по паузам > 3с через FFmpeg `silencedetect`
- Целевая длительность сегмента: ~10 минут
- Сохранение маппинга сегментов (start/end/offset)
- Склеивание verified JSON обратно в единый файл

### `anomaly_detector.py` — детекция аномалий
Запускается on-the-fly (без хранения в БД), возвращает список аномалий:

| Тип | Severity | Условие |
|-----|----------|---------|
| `zero_duration` | 🔴 error | `end - start <= 0` |
| `high_cps` | 🔴 error | Characters per second > 80 |
| `multi_word` | 🟡 attention | Пробел внутри `word` |
| `duplicate_start` | 🟡 attention | Совпадает `start` с предыдущим словом |
| `word_corrected` | 🟡 attention | Существенное отличие от RAW (не просто окончание) |

### `vtt_generator.py` — VTT экспорт
- Группировка слов в cue (≤75 символов)
- Автоперенос строк (≤40 символов)
- Мёрж коротких cue (<0.8с)
- Сплит длинных cue

### `minutes_generator.py` — Minutes(SRT) экспорт
- Группировка по спикерам
- Метки `[HH:MM:SS]` каждые 30 секунд

### Дубляж-пайплайн (Dub Export)

#### Архитектура: Index-Based Anchoring

Ключевой принцип: LLM **не получает текст напрямую** и **не возвращает текст**. Вместо этого:

1. **Input**: Слова пронумерованы: `[0]Для [1]меня [2]ребята, [3]японские ...`
2. **Output**: AI возвращает только индексы: `{"start_word": 0, "end_word": 6, "emotion": "excited", ...}`
3. **Reconstruction**: Текст восстанавливается из оригинальных слов по индексам → 100% word fidelity

Это гарантирует, что LLM не изменит пунктуацию, регистр, морфологию слов.

#### `dub_segmenter.py` — AI-сегментация (production)
- Модель: `gemini-3-pro-preview`
- Отправляет **видео** + пронумерованный список слов в Gemini
- `response_mime_type: "application/json"` — constrained JSON output
- Pydantic-схема `PhraseMarkup`: `start_word`, `end_word`, `emotion`, `on_camera`, `speaker`
- **Post-processing**: автоматический split фраз на границах смены спикера (по оригинальным данным word-level)
- **Speaker attribution**: берётся из оригинальных слов (ground truth), не из AI output
- Константы: `MAX_OUTPUT_TOKENS=65536`, `PROCESSING_TIMEOUT=600`, `FILE_POLL_INTERVAL=5`
- Валидные эмоции (14): `neutral`, `whispers`, `quietly`, `shouts`, `excited`, `sad`, `angry`, `tired`, `nervous`, `sarcastic`, `playfully`, `calm`, `disgusted`, `surprised`
- Паузы >0.4с между словами отмечаются `...` в тексте фразы

## Frontend: `templates/project.html`

Одностраничный SPA на Alpine.js (~2100 строк). Ключевые компоненты:

### Состояние (Alpine `data()`)
- `videos[]`, `playerVideo` — список видео, выбранное для просмотра
- `subtitleWords[]`, `subtitlesOn`, `subtitleSource` — слова, вкл/выкл, источник (raw/ai)
- `waveformPeaks[]`, `waveformWindow`, `waveformCurrentTime` — данные waveform
- `anomalies[]`, `anomalyIndex`, `anomalyFilterError/Attention` — аномалии + фильтры
- `speakerMode`, `speakerSelStart/End`, `speakerNavFilter/Index` — режим спикера
- `popupMode`, `editPopupX/Y`, `editingWordIdx` — popup состояние
- `playbackSpeed` — скорость воспроизведения

### Waveform-редактор
- Canvas-based рендеринг с реальными аудио пиками
- Цвет волны: **кремовый** (`#f5e6c8`), центральная линия `rgba(245,235,210,0.2)`
- Zoom: 1s / 2s / 5s / 10s окно
- Клик → seek к таймкоду
- Клик по маркеру → popup редактирования слова (start, end, word, ◀▶ snap)
- Правый клик → удаление или добавление слова
- **`_guardedFetch(url, options)`** — обёртка fetch, перехватывает 409 от approved guard, показывает confirm, повторяет с `?force=true`
- Цветовая кодировка:
  - Обычный режим: зелёный (норма), красный (🔴 error), жёлтый (🟡 attention)
  - Speaker mode: HSL-цвет по хэшу имени спикера (чередующаяся подсветка по словам)

### Speaker Ribbon
- Canvas-лента над waveform с цветными блоками спикеров
- Sticky labels: имя спикера "приклеивается" к левому краю viewport
- Синхронизация с waveform window (winStart / winEnd)
- Playhead отрисовывается на ribbon
- Вспомогательная функция `_buildSpeakerRuns()` группирует последовательные слова одного спикера в runs

### Speaker Edit Mode
1. Кнопка 🎤 рядом с zoom → включает режим
2. Первый клик → начало диапазона (пунктирная cyan линия)
3. Второй клик → конец диапазона → popup с выбором спикера
4. Popup: список существующих спикеров + поле для нового имени → Apply
5. В режиме спикера: 🔴🟡 кнопки деактивированы, стрелки ◀▶ заменяются на навигацию по фрагментам спикера
6. Select box для выбора спикера → ◀▶ перемещают по его фрагментам
7. ✏️ кнопка → inline rename: `OldName →` [input] ✅ ❌ → вызывает PATCH /speakers/rename

### Функция `_speakerHue(speakerName)`
Генерирует стабильный HSL hue по имени спикера (хэш строки → значение 0-360).

## Конфигурация (`.env`)

```
SONIX_API_KEY=...          # Ключ Sonix API
GEMINI_API_KEY=...         # Ключ Google Gemini API
DATABASE_URL=sqlite:///./subs.db
FFMPEG_PATH=./ffmpeg.exe
```

## Proofing Workflow (корректура)

### Процесс
1. Видео транскрибируется (Sonix) → `proof_status = "not_started"`
2. Пользователь правит слова, спикеров → `proof_status = "in_progress"`, `proof_edit_count++`
3. Пользователь нажимает **Approve** → `POST /{id}/approve-proof` → `proof_status = "approved"`
4. После approve: любая попытка CRUD → **409 Conflict** на бэкенде
5. Фронтенд ловит 409 → `confirm('This file is approved. Edit anyway?')` → при OK повторяет с `?force=true`
6. При forced edit: `proof_status` сбрасывается на `"in_progress"`

### AI-верификация: правила из промпта
Промпт: `prompts/verify_wordline.txt`. Основные правила:
- Вход и выход имеют одинаковое количество строк (NUMBER|word)
- Фантомные/галлюцинированные слова → `DELETETHISWORD`
- Если слышно лишнее слово между N и N+1 → приписать к строке N через пробел
- Не вставлять новые строки, не менять нумерацию
- Сценарий — авторитет для имён, аббревиатур, терминов
- Исправлять грамматику, окончания, падежи по контексту

## Офлайн-режим

`templates/base.html` загружает CDN-скрипты с `onerror` fallback на `/static/`:
- Tailwind CSS → `static/tailwind.js`
- Alpine.js → `static/alpine.min.js`
- HTMX → `static/htmx.min.js` + `static/htmx-json-enc.js`
- Шрифт Inter — CDN only, деградирует до системного sans-serif
- Favicon — inline SVG (🎞️ субтитры), работает офлайн

`app/main.py` монтирует `StaticFiles(directory="static")` на `/static/`.

## Фоновые задачи

Используется `FastAPI BackgroundTasks`. Длительные операции (транскрипция, верификация, дубляж) запускаются в фоне, статус опрашивается фронтом:
- `POST /api/videos/{id}/process` → `background_tasks.add_task(process_video_task, ...)`
- `POST /api/videos/{id}/verify` → `background_tasks.add_task(_run_verify_task, ...)`
- `POST /api/exports/{id}/enrich-dub` → `background_tasks.add_task(_run_enrich_task, ...)`

## Тесты

```bash
pytest tests/ -v           # Все 180 тестов
pytest tests/ -x -q        # Быстрый прогон, стоп на первой ошибке
```

Используют `TestClient` (FastAPI), in-memory SQLite, моки для внешних API.

Тестовые файлы:
- `test_projects.py` — CRUD проектов, scan inbox
- `test_videos.py` — видео endpoints, stream, waveform, reset
- `test_sonix_and_exports.py` — Sonix API мок, download/upload, word CRUD
- `test_gemini_verifier.py` — AI-верификация мок
- `test_video_splitter.py` — сегментация видео
- `test_vtt_generator.py` — VTT генерация
- `test_anomaly_detector.py` — детекция аномалий
- `test_dub_generator.py` — dub export endpoint, VALID_EMOTIONS

## Правила для агента

1. **НЕ** запускать API-эндпоинты приложения (verify, reset, transcribe, process)
2. **НЕ** открывать браузер для UI-действий
3. **НЕ** использовать `python -c "..."` — всегда через tmp-скрипты
4. **МОЖНО**: редактировать код, запускать pytest, анализировать файлы, SELECT из БД
5. Слова идентифицируются по `start` timestamp, **НЕ** по индексу массива
6. При изменении Word CRUD: обновлять `proof_edit_count` и `proof_status` через `_track_proof_edit()`
7. JSON-файлы транскриптов **НЕ** хранятся в БД — только пути к ним
8. Промпты: `prompts/verify_wordline.txt` (верификация), `prompts/enrich_dub.txt` (дубляж)
9. FFmpeg бинарники лежат в корне проекта (рядом с `app/`)
10. Dub segmenter использует `gemini-3-pro-preview` с `response_mime_type: "application/json"`
11. Текст фраз восстанавливается из оригинальных слов по индексам — **никогда** из AI output
12. Speaker берётся из оригинальных слов (ground truth), post-processing split на границах спикеров
13. Файл дубляжа: `{project_folder}/output/{video}_dub.json`
14. **Approved guard**: Word CRUD + Speaker endpoints возвращают 409 если `proof_status == "approved"` и нет `?force=true`
15. Фронтенд использует `_guardedFetch()` для автоматического confirm при 409
16. `static/` — локальные копии CDN-ассетов для офлайн работы (Tailwind, Alpine.js, HTMX)
17. Favicon — inline SVG в `base.html`, работает офлайн
