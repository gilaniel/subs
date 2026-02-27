# Subtitle Automation Dashboard

Локальный веб-инструмент для автоматизации транскрипции видео и генерации субтитров.

## Обзор

Dashboard позволяет управлять проектами по субтитрированию видео: автоматическая транскрипция через Sonix API, AI-верификация субтитров через Google Gemini (с автоматическим разбиением длинных видео на сегменты), ручная корректура с отслеживанием статуса, интерактивное редактирование слов в waveform-редакторе с визуализацией границ слов и Speaker Ribbon (цветная лента спикеров), скачивание и загрузка транскриптов, экспорт в VTT, AI-дубляж.

## Архитектура

```
SUBS_PROJECT/
├── app/                        # Серверное приложение
│   ├── main.py                 # FastAPI entry point
│   ├── config.py               # Настройки (Pydantic Settings)
│   ├── database.py             # SQLAlchemy engine + сессии
│   ├── models/                 # ORM-модели
│   │   ├── project.py          # Project
│   │   ├── video_file.py       # VideoFile + VideoStatus
│   │   └── transcription.py    # TranscriptionResult
│   ├── routers/                # API endpoints
│   │   ├── projects.py         # CRUD проектов + сканирование inbox
│   │   ├── videos.py           # Видео, обработка, верификация, waveform
│   │   └── exports.py          # Транскрипты, Word CRUD, спикеры, экспорт
│   ├── schemas/                # Pydantic Request/Response модели
│   │   └── __init__.py
│   └── services/               # Бизнес-логика
│       ├── sonix.py            # Sonix API клиент
│       ├── transcription.py    # Фоновая задача обработки
│       ├── transcript_validator.py  # Валидация JSON, drift-проверка, мёрж дубликатов
│       ├── gemini_verifier.py  # AI-верификация через Gemini (Flash + Pro)
│       ├── video_splitter.py   # Разбиение длинных видео на сегменты
│       ├── anomaly_detector.py # Детекция аномалий (CPS, duration, corrections)
│       ├── vtt_generator.py    # Генерация VTT субтитров (вертикальный формат)
│       ├── minutes_generator.py # Генерация Minutes(SRT) по спикерам
│       └── dub_segmenter.py    # AI-сегментация фраз через Gemini 3 Pro
├── prompts/                    # Промпты для AI
│   ├── verify_wordline.txt     # Шаблон промпта верификации
│   ├── verify_subtitles.txt    # Промпт проверки субтитров
│   └── enrich_dub.txt          # Промпт дубляж-сегментации
├── templates/                  # Jinja2 HTML-шаблоны
│   ├── base.html               # Базовый layout (Tailwind CSS Dark Mode)
│   ├── index.html              # Главная: список проектов
│   └── project.html            # Страница проекта: видео + waveform-редактор
├── static/                     # CSS, JS
├── tests/                      # Pytest тесты (180 тестов)
├── docs/                       # Документация
│   └── API.md                  # Полное описание REST API
├── .env                        # Секреты (не в git!)
├── .env.example                # Шаблон конфигурации
├── requirements.txt            # Python зависимости
└── AGENTS.md                   # Инструкции для AI-агентов
```

## Технологии

| Компонент | Технология |
|---|---|
| Backend | FastAPI + Uvicorn |
| Database | SQLite + SQLAlchemy ORM |
| Frontend | Jinja2 + Alpine.js + Tailwind CSS |
| Транскрипция | Sonix API |
| AI-верификация | Google Gemini (gemini-2.5-flash / gemini-2.5-pro fallback) |
| AI-дубляж | Google Gemini 3 Pro (index-based segmentation + emotion + on_camera) |
| Видео-сплиттер | FFmpeg (сегментация по паузам > 3с) |
| Аудио | FFmpeg (извлечение MP3 из MP4) |
| Аномалии | anomaly_detector — CPS, zero-duration, multi-word, corrections |
| Тесты | Pytest |

## Установка

### 1. Клонировать репозиторий

```bash
git clone <repo-url>
cd SUBS_PROJECT
```

### 2. Создать виртуальное окружение

```bash
python -m venv venv
venv\Scripts\activate   # Windows
# или: source venv/bin/activate   # Linux/Mac
```

### 3. Установить зависимости

```bash
pip install -r requirements.txt
```

### 4. Настроить .env

```bash
copy .env.example .env
# Заполнить API ключи в .env
```

### 5. Скачать FFmpeg

Скачать `ffmpeg.exe`, `ffplay.exe`, `ffprobe.exe` и поместить в корень проекта.  
Скачать: https://www.gyan.dev/ffmpeg/builds/

### 6. Запустить

```bash
uvicorn app.main:app --reload
```

Открыть http://localhost:8000

## Workflow использования

1. **Создать проект** → указать папку с подпапкой `inbox/`
2. **Добавить видео** → положить `.mp4` файлы в `inbox/`
3. **Сканировать** → кнопка "Scan Inbox"
4. **Обработать** → кнопка через меню SOURCE → "Process"
5. **Скачать транскрипт** → SOURCE → "Download"
6. **AI-верификация** → SOURCE → "AI Proof" (опционально привязать сценарий)
   - Длинные видео автоматически разбиваются на сегменты и верифицируются по частям
   - Поддержка resume: уже верифицированные сегменты пропускаются при повторном запуске
7. **Ручная корректура** → редактировать слова в режиме AI Proof → статус автоматически переходит в "Proofing"
   - Счётчик правок отображается в SOURCE dropdown
   - Кнопка "✓ Approve" для подтверждения завершения корректуры
8. **Редактирование в waveform** → включить субтитры (Words/Words AI) → кликать по жёлтым маркерам
   - **Левый клик** на маркер → редактирование слова (start, end, текст)
   - **Правый клик** на маркер → удаление слова
   - **Правый клик** на пустое место → добавление слова с автозаполнением таймкода и спикера
   - **Текст слов** отображается на waveform при зуме 1s / 2s / 5s
    - **Границы слов** визуально выделены чередующейся заливкой
    - **Аномалии** 🔴🟡 подсвечены на waveform с навигацией по ◀▶
9. **Speaker Edit Mode** 🎤 → назначение спикеров диапазонам
    - **Speaker Ribbon** — цветная canvas-лента над waveform с именами спикеров и sticky labels
    - Два клика для выделения временного диапазона
    - Popup с выбором спикера или вводом нового имени
    - Навигация по фрагментам спикера (select + стрелки)
    - Цветовая кодировка спикеров на waveform (чередующаяся по словам)
10. **Скорость воспроизведения** → 0.75x / 1x / 1.25x / 1.5x / 2x
11. **Исправить и загрузить** → Править JSON → SOURCE → "Upload"
12. **Экспорт** → EXPORT → VTT(Vertical) или Minutes(SRT) (доступен после AI-верификации)
13. **Дубляж-экспорт** → EXPORT → "Dub JSON" → запускает AI-сегментацию:
    - Видео разбивается на сегменты по паузам
    - Gemini 3 Pro получает **видео + пронумерованный список слов** `[0]word [1]word ...`
    - AI возвращает JSON с индексами фраз + эмоция + on_camera + спикер
    - Текст восстанавливается из оригинальных слов по индексам (100% fidelity)
    - Post-processing: автоматический split фраз на границах смены спикера
    - Результат: `{video}_dub.json` с phrase-level данными для ElevenLabs

## Формат транскрипта (JSON)

```json
[
  {"word": "Привет", "start": 0.5, "end": 1.0, "speaker": "Speaker 1", "type": "word"},
  {"word": ",", "start": 1.0, "end": 1.0, "speaker": "Speaker 1", "type": "punctuation"},
  ...
]
```

Каждый элемент содержит:
- `word` (str) — слово или знак препинания
- `start` (float) — начало в секундах
- `end` (float) — конец в секундах, `end >= start`
- `speaker` (str) — идентификатор спикера
- `type` (str) — `"word"` или `"punctuation"`

## Формат Dub JSON (фразы для дубляжа)

```json
[
  {
    "id": 1,
    "start": "00:00:00.170",
    "end": "00:00:02.480",
    "duration_sec": 2.31,
    "speaker_id": "Stas",
    "lang": "ru",
    "emotion": "excited",
    "emotion_overrides": [],
    "is_on_camera": true,
    "text": "Для меня ребята, японские высокие технологии"
  }
]
```

Валидные эмоции (ElevenLabs v3, 14 штук): `neutral`, `whispers`, `quietly`, `shouts`, `excited`, `sad`, `angry`, `tired`, `nervous`, `sarcastic`, `playfully`, `calm`, `disgusted`, `surprised`

## Тесты

```bash
pytest tests/ -v
```

Текущее покрытие: **180 тестов** (projects, videos, sonix & exports, validator, gemini verifier, video splitter, VTT generator, anomaly detector, dub export & emotions).

## API

Полная документация API: [docs/API.md](docs/API.md)

Автогенерированная Swagger-документация: http://localhost:8000/docs
