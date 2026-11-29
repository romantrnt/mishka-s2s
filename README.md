# MISHKA

Детский телефон и веб-панель: разговор, игры, записи сказок, авторские истории,
свет, кнопки и RFID. Основной код — `app/foundation`, сценарий —
`app/scenarios/canonical_graph.py`. Канонический рабочий каталог сервера —
`/home/server/mishka` (WSL Ubuntu-24.04, пользователь `server`); его Git SHA
должен совпадать с GitHub `main`.

## Запуск

```bash
cd ~/mishka
./start.sh
```

Launcher читает локальный `.env` с правами `600` до запуска Python,
подключает CUDA-библиотеки из `.venv` и PulseAudio WSLg. Явные переменные
процесса имеют приоритет. Порт задаётся в `.env`; для гаражного `18024` нужен
`MISHKA_ALLOW_NONCANONICAL_PORT=1`. Второй экземпляр не запускается.
Launcher не меняет ALSA mixer и не добавляет усиление микрофона.

Полный рабочий `.env`, модели, авторизационные данные и runtime не публикуются.
Серверу нужны собственные `.venv`, `models/vox555`, `runtime` и приватная
интеграция Max в `vendor/max-client`. Профиль должен ссылаться на файлы этого
checkout, системные ресурсы или реальные внешние сервисы, без старых копий Мишки.
Подробности установки, профиля оборудования и восстановления —
[docs/OPERATIONS.md](docs/OPERATIONS.md).

## Установка

Нужен Python 3.12. Установите совместимые с GPU `torch==2.8.0` и
`torchaudio==2.8.0` (на текущем сервере CUDA 12.8), затем:

```bash
python3.12 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
```

Шаблон требует настройки токена, устройств и локальных моделей до запуска.
Рабочий голос — VoxCPM2 `555`, RVC выключен; ASR — Whisper `large-v3-turbo`,
LLM — `qwen3:14b`. У Vox отдельное окружение и проверяемый манифест:
[docs/experimental-voice.md](docs/experimental-voice.md). Нельзя подменять
модель или включать fallback ради зелёной готовности.

## Проверка и разработка

- `/ready` проверяет готовность программного контура; `/stand/health` — состояние
  компонентов. Это не проверка слышимости из трубки.
- `/console` — веб-телефон, `/console/operator` — панель диагностики. Доступ к
  управлению требует операторского токена; гостевой ребёнок — отдельный сценарий.
- `.venv/bin/python -m pytest -q tests/<нужный_сценарий>.py` — тесты.
  `tests/console_*_regression.js` выполняются через Node.
- `scripts/validate_audio_catalog.py` проверяет каталог записей;
  `scripts/qa_voice_parity.py` измеряет WAV без подмены рабочего голоса.

Сначала прочитайте [AGENTS.md](AGENTS.md). Не включайте в Git секреты,
UID, персональные данные, аудио посетителей и скачанные веса.
Технические логи — INFO/standard, `NO_VOICE_RECORDING=true`,
`DIALOGUE_JOURNAL_ENABLED=false`. Обязательная проверка безопасности и
контекстных действий остаётся включённой.
