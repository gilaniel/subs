# API Reference

Базовый URL: `http://localhost:8000`

---

## Projects

### `GET /api/projects`
Список всех проектов.

**Response** `200`:
```json
[
  {
    "id": 1,
    "name": "My Project",
    "folder_path": "C:/videos/project1",
    "created_at": "2026-02-06T15:00:00Z",
    "updated_at": null,
    "video_count": 3
  }
]
```

---

### `POST /api/projects`
Создать проект.

**Body**:
```json
{
  "name": "My Project",
  "folder_path": "C:/videos/project1"
}
```

**Response** `201`: объект `ProjectResponse`

**Errors**: `400` — папка не существует или дубликат

---

### `GET /api/projects/{project_id}`
Получить проект по ID.

**Response** `200`: объект `ProjectResponse`

---

### `PUT /api/projects/{project_id}`
Обновить проект (имя и/или путь).

**Body**:
```json
{
  "name": "New Name",
  "folder_path": "C:/new/path"
}
```

---

### `DELETE /api/projects/{project_id}`
Удалить проект и все связанные данные.

**Response** `204`

---

### `POST /api/projects/{project_id}/scan`
Сканировать папку `inbox/` на новые `.mp4` файлы.

**Response** `200`:
```json
{
  "message": "Found 2 new video(s)",
  "new_videos": 2,
  "total_videos": 5
}
```

---

## Videos

### `GET /api/videos/project/{project_id}`
Список видео проекта.

**Query params**: `status` (optional) — `new`, `processing`, `done`, `error`

**Response** `200`:
```json
[
  {
    "id": 1,
    "project_id": 1,
    "filename": "video.mp4",
    "relative_path": "inbox/video.mp4",
    "status": "done",
    "language": "ru",
    "discovered_at": "2026-02-06T15:00:00Z",
    "processed_at": "2026-02-06T16:00:00Z",
    "error_message": null,
    "has_transcription": true,
    "scenario_path": null,
    "verify_status": "done",
    "verify_error": null,
    "proof_status": "not_started",
    "proof_edit_count": 0
  }
]
```

---

### `GET /api/videos/{video_id}`
Получить видео по ID.

---

### `GET /api/videos/{video_id}/status`
Проверить статус обработки.

**Response** `200`:
```json
{
  "status": "processing",
  "progress": null,
  "error_message": null
}
```

---

### `POST /api/videos/{video_id}/process`
Запустить транскрипцию.

**Body**:
```json
{
  "language": "ru"
}
```

`language`: `"ru"`, `"en"` или `"fr"`

**Response** `200`:
```json
{
  "status": "processing",
  "progress": 0
}
```

**Errors**: `400` — уже в обработке

---

### `PATCH /api/videos/{video_id}/language`
Обновить язык видео.

**Body**:
```json
{
  "language": "en"
}
```

**Response** `200`:
```json
{
  "message": "Language updated",
  "language": "en"
}
```

---

### `POST /api/videos/{video_id}/reset`
Сбросить статус видео на `new` для повторной обработки.

Очищает `error_message`, `processed_at`, `sonix_media_id`.

**Response** `200`:
```json
{
  "message": "Video reset to new",
  "id": 1
}
```

---

### `GET /api/videos/{video_id}/stream`
Стриминг видеофайла с поддержкой Range-запросов (seeking).

**Headers запроса** (опционально):
- `Range: bytes=0-` или `Range: bytes=1000-2000`

**Response без Range** `200`: полный файл, `Content-Type: video/mp4`

**Response с Range** `206 Partial Content`:

| Header | Пример |
|---|---|
| `Content-Range` | `bytes 0-999/50000` |
| `Accept-Ranges` | `bytes` |
| `Content-Length` | `1000` |
| `Content-Type` | `video/mp4` |

**Errors**: `404` — видео или файл не найден

---

### `GET /api/videos/{video_id}/waveform`
Генерация данных waveform (пики аудио) для визуализации. Использует FFmpeg, результат кешируется в `output/`.

**Response** `200`:
```json
{
  "peaks": [[-0.1, 0.15], [-0.05, 0.2], ...],
  "duration": 123.456,
  "count": 12345
}
```

| Поле | Тип | Описание |
|---|---|---|
| `peaks` | array | Массив `[min, max]` пар (нормализованы -1..1) |
| `duration` | float | Длительность аудио в секундах |
| `count` | int | Количество пиков |

**Errors**: `404` — видео/файл не найден, `500` — ошибка FFmpeg

---

### `PATCH /api/videos/{video_id}/scenario`
Привязать или очистить файл сценария (`.txt`) к видео.

**Body**:
```json
{
  "scenario_path": "C:/scripts/scenario.txt"
}
```

Для очистки передать `null`:
```json
{
  "scenario_path": null
}
```

**Response** `200`:
```json
{
  "message": "scenario updated",
  "scenario_path": "C:/scripts/scenario.txt"
}
```

**Errors**:
- `400` — файл не найден или не `.txt`
- `404` — видео не найдено

---

### `POST /api/videos/{video_id}/verify`
Запустить AI-верификацию субтитров через Gemini.

Отправляет видеофайл и RAW JSON транскрипт в Gemini API для выверки слов. Работает как фоновая задача.

**Для длинных видео** (> 7 минут) автоматически разбивает на сегменты по паузам > 3 секунд, верифицирует каждый сегмент и склеивает обратно. Поддерживает resume — уже верифицированные сегменты пропускаются.

**Ограничения**:
- Размер видео: ≤ 2 GB
- Формат сценария: `.txt` (если привязан)

**Response** `200`:
```json
{
  "message": "Verification started",
  "video_id": 1
}
```

**Errors**:
- `400` — нет транскрипции, файл слишком большой, уже в процессе верификации, GEMINI_API_KEY не настроен
- `404` — видео не найдено
- `500` — ошибка FFmpeg при определении длительности

---

### `GET /api/videos/{video_id}/verify-status`
Получить текущий статус AI-верификации.

**Response** `200`:
```json
{
  "verify_status": "verifying 3/19|uploading|1707900000|1.50|4139.3|600.0",
  "verify_error": null,
  "proof_status": "not_started",
  "proof_edit_count": 0
}
```

| Значение `verify_status` | Описание |
|---|---|
| `idle` | Верификация не запущена |
| `uploading` | Загрузка видео в Gemini |
| `waiting` | Ожидание обработки файла |
| `splitting` | Разбиение на сегменты |
| `verifying N/M\|step\|...` | Верификация сегмента N из M |
| `merging` | Склеивание результатов |
| `done` | Верификация завершена |
| `error` | Ошибка (см. `verify_error`) |

---

## Exports

### `GET /api/exports/{video_id}/raw-json`
Скачать RAW JSON транскрипт (word-level).

**Response**: файл `.json`

---

### `GET /api/exports/{video_id}/verified-json`
Скачать AI-верифицированный JSON транскрипт.

**Response**: файл `.json`

**Errors**:
- `400` — верификация не завершена
- `404` — видео не найдено, файл не найден

---

### Word CRUD

Редактирование отдельных слов в транскрипте. Слова идентифицируются по `start` timestamp (tolerance ±0.005s).

Query param `source`: `"raw"` (по умолчанию) или `"ai"` (verified JSON).

#### `PATCH /api/exports/{video_id}/words/{word_start}`
Редактировать слово.

**Body**:
```json
{
  "start": 1.5,
  "end": 2.0,
  "word": "исправленное"
}
```

Все поля опциональны — передайте только те, что хотите изменить.

**Response** `200`:
```json
{
  "ok": true,
  "word": {"word": "исправленное", "start": 1.5, "end": 2.0, "speaker": "S1", "type": "word"},
  "total": 5730,
  "proof_status": "in_progress",
  "proof_edit_count": 1
}
```

> При `source=ai` автоматически обновляется `proof_status` → `in_progress` и инкрементируется `proof_edit_count`.

---

#### `POST /api/exports/{video_id}/words`
Добавить новое слово.

**Body**:
```json
{
  "start": 5.0,
  "end": 5.5,
  "word": "новое",
  "speaker": "Speaker1"
}
```

`speaker` — опционально (по умолчанию `"S1"`).

**Response** `200`:
```json
{
  "ok": true,
  "word": {"word": "новое", "start": 5.0, "end": 5.5, "speaker": "Speaker1", "type": "word"},
  "total": 5731,
  "proof_status": "in_progress",
  "proof_edit_count": 2
}
```

---

#### `DELETE /api/exports/{video_id}/words/{word_start}`
Удалить слово по start timestamp.

**Response** `200`:
```json
{
  "ok": true,
  "removed": {"word": "удалённое", "start": 5.0, "end": 5.5, "speaker": "S1", "type": "word"},
  "total": 5729,
  "proof_status": "in_progress",
  "proof_edit_count": 3
}
```

**Errors** (общие для Word CRUD):
- `404` — видео или слово не найдено
- `400` — отсутствуют обязательные поля (для POST)

---

### Speaker Management

#### `PATCH /api/exports/{video_id}/speakers`
Bulk-назначение спикера всем словам в указанном временном диапазоне.

**Body**:
```json
{
  "start": 19.27,
  "end": 25.5,
  "speaker": "Ведущий",
  "source": "ai"
}
```

`source` — опционально (`"raw"` по умолчанию, `"ai"` для verified).

**Response** `200`:
```json
{
  "ok": true,
  "updated_count": 12,
  "proof_status": "in_progress",
  "proof_edit_count": 3
}
```

**Errors**: `404` — видео не найдено, `400` — отсутствуют `start`/`end`/`speaker`

---

#### `PATCH /api/exports/{video_id}/speakers/rename`
Глобальное переименование спикера во всех словах.

**Body**:
```json
{
  "old_name": "Speaker4",
  "new_name": "Ведущий",
  "source": "ai"
}
```

**Response** `200`:
```json
{
  "ok": true,
  "renamed_count": 687,
  "proof_status": "in_progress",
  "proof_edit_count": 4
}
```

**Errors**: `404` — видео не найдено, `400` — отсутствуют `old_name`/`new_name`

---

### `GET /api/exports/{video_id}/vtt`
Экспорт VTT субтитров (вертикальный формат). Генерирует файл из verified JSON.

Формат: WebVTT с группировкой слов в cue (≤75 символов), автоматическим переносом строк (≤40 символов на строку), мёржем коротких cue (<0.8с), сплитом длинных.

**Response**: файл `.vtt` (`text/vtt`)

**Errors**:
- `404` — видео или verified JSON не найден

---

### `GET /api/exports/{video_id}/minutes`
Экспорт Minutes(SRT) — текст сгруппированный по спикерам с метками времени `[HH:MM:SS]` каждые 30 секунд.

Формат:
```
Speaker1: Текст текст текст [00:00:30] текст текст...

Speaker2: [00:01:00] Ответ ответ...
```

**Response**: файл `.txt` (`text/plain; charset=utf-8`)

**Errors**:
- `400` — нет транскрипции
- `404` — видео или JSON не найден

---

### `POST /api/videos/{video_id}/reverify-range`
Переверификация конкретных временных диапазонов сегментированного видео.

Находит все сегменты, пересекающиеся с указанными диапазонами, сбрасывает их и запускает верификацию заново. Уже верифицированные сегменты пропускаются.

**Body**:
```json
{
  "ranges": ["25:00-25:30", "41:00-42:15"]
}
```

Формат времени: `MM:SS`, `HH:MM:SS` или секунды (`1500-1530`).

**Response** `200`:
```json
{
  "message": "Re-verification started",
  "video_id": 12,
  "reset_segments": [7, 8],
  "total_segments": 29
}
```

**Errors**:
- `400` — видео не завершило верификацию, нет сегментов, невалидный формат диапазонов, нет пересечения

---

### `POST /api/videos/{video_id}/approve-proof`
Подтвердить завершение ручной корректуры.

Устанавливает `proof_status` → `approved`.

**Response** `200`:
```json
{
  "message": "Proof approved",
  "proof_status": "approved",
  "proof_edit_count": 5
}
```

**Errors**: `404` — видео не найдено

---

### `GET /api/exports/{video_id}/json`
Экспорт Dubbing JSON. *(в разработке)*

---

## Формат транскрипта

Массив объектов word-level:

| Поле | Тип | Описание |
|---|---|---|
| `word` | string | Слово или знак препинания |
| `start` | float | Начало (секунды), `>= 0` |
| `end` | float | Конец (секунды), `>= start` |
| `speaker` | string | ID спикера |
| `type` | string | `"word"` или `"punctuation"` |

---

## Сервисы (внутренние)

| Сервис | Описание |
|--------|----------|
| `video_splitter.py` | Разбиение длинных видео на сегменты по паузам > 3с, склеивание результатов |
| `transcript_validator.py` | Валидация JSON, очистка пустых слов, проверка drift таймстемпов, мёрж дубликатов |
| `gemini_verifier.py` | AI-верификация через Gemini (Flash + Pro fallback), retry, timeout, сегментированная верификация |
| `vtt_generator.py` | Генерация VTT субтитров: группировка слов, мёрж/сплит cue, перенос строк |
| `minutes_generator.py` | Генерация Minutes(SRT): группировка по спикерам, метки `[HH:MM:SS]` каждые 30с |
| `sonix.py` | Транскрипция через Sonix API |
| `transcription.py` | Фоновая задача обработки (FFmpeg + Sonix) |
