# MISHKA

[Русский](README.md) · [English](README.en.md) · [简体中文](README.zh-CN.md)

<img src="docs/images/showcase/cover.webp" width="1280" alt="Мишка: модель телефона с горящими кнопками. Наше Здоровье × ARCHIDIGITAL">

**Голосовой телефон для детской клиники.** Мишка разговаривает с детьми по-русски, предлагает игры и сказки. У взрослых есть отдельная операторская панель. Выставочный прототип показали на MedTravelExpo 2026.

<table><tr>
<td width="33%"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/"><img src="docs/images/showcase/phone.webp" width="480" alt="Телефон"></a></td>
<td width="33%"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html"><img src="docs/images/showcase/operator.webp" width="480" alt="Оператор"></a></td>
<td width="33%"><a href="https://romantrnt.github.io/mishka-s2s/docs/phone/"><img src="docs/images/showcase/model.webp" width="480" alt="3D-модель"></a></td>
</tr><tr>
<td align="center"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/">Телефон</a></td>
<td align="center"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html">Оператор</a></td>
<td align="center"><a href="https://romantrnt.github.io/mishka-s2s/docs/phone/">3D-модель</a></td>
</tr></table>

[Документация](docs/product-guide.md) · [Архитектура](docs/architecture.md)

## Что умеет телефон

- Разговор и раздел «Расскажи или спроси» с голосовым управлением и возвратом в меню.
- Пять голосовых/световых игр с поднятой трубкой и отдельные тихие игры с лежащей.
- Записанные дикторские сказки из проверенного каталога.
- Пять готовых авторских сюжетов на визит и индивидуальная сказка по теме ребёнка.
- «Мой день»: доступные сведения, дата и погода; отсутствующие данные не придумываются.
- Гостевой визит или персонализация по готовому JSON-профилю внешнего клиента Макса.

Назначения кнопок, пауза, выход и восстановление после ошибки описаны в
[руководстве по телефону](docs/product-guide.md). Кнопки сохраняют обычную
навигацию без микрофона; свободный разговор и игра в слова требуют речи.

## Модель без установки голосовых моделей

Статическое демо использует тот же Three.js-корпус. Можно поднять трубку,
нажать кнопки, переключить свет и изменить ракурс. Интерфейс демо — русский;
звук, ASR и LLM к нему не подключены. Из корня репозитория:

```bash
python3 -m http.server 4173 --bind 127.0.0.1
```

Откройте [локальную модель](http://127.0.0.1:4173/docs/phone/).

## Запуск

Для подготовленной установки:

```bash
cd ~/mishka
./start.sh
```

Нужны Python 3.12, собственное окружение `.venv`, совместимые с GPU
`torch==2.8.0` / `torchaudio==2.8.0`, зависимости из [requirements.txt](requirements.txt),
локальные модели и настроенный приватный `.env`. Для нового checkout:

```bash
python3.12 -m venv .venv
# Сначала установите подходящую для GPU пару torch/torchaudio.
.venv/bin/python -m pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
```

До запуска заполните токен оператора, пути моделей и параметры реальных устройств.
[Шаблон](.env.example) не заменяет профиль работающего стенда. Текущий голосовой
контур использует Shtorm VoxCPM2-RU, рецепт C21 `continuation_only`, Whisper
`large-v3-turbo` и Ollama `qwen3:14b`; RVC выключен. Проверка входа, ответа модели
и контекстных действий обязательна. Настройка окружения, оборудования и
восстановления — в [OPERATIONS](docs/OPERATIONS.md), голос — в
[experimental-voice](docs/experimental-voice.md).

Порт берётся из `.env` (в шаблоне `8000`). `/console` — интерфейс телефона,
`/console/operator` — операторская панель; управление требует авторизации.
`/ready` показывает программную готовность, а не качество звука в трубке.
Launcher проверяет единственного владельца и не меняет ALSA mixer.

## Документация и проверка

[Кнопки и сценарии](docs/product-guide.md) · [Устройство кода](docs/architecture.md) ·
[Голосовые переходы](docs/voice-navigation.md) ·
[Настройки оператора](docs/operator-runtime-settings.md) ·
[Внешний JSON-профиль](docs/MAX_JSON_RUNTIME_RU.md) ·
[Каталог записей](docs/recorded-audio.md) · [Веб-телефон](docs/remote-phone-ui.md)

Тесты выбираются по изменяемому сценарию:

```bash
.venv/bin/python -m pytest -q tests/test_personal_story_terminal_fence.py
.venv/bin/python scripts/validate_audio_catalog.py
```

Локальная Mermaid-схема хранится в [docs/architecture.mmd](docs/architecture.mmd).
GitDiagram — отдельный внешний способ построить обзор публичного репозитория;
ссылка сама по себе не подтверждает, что сервис уже построил актуальную схему.

Секреты, веса, UID и данные посетителей в Git не входят. Сырые записи голоса
не сохраняются (`NO_VOICE_RECORDING=true`); отдельно включаемый приватный
текстовый журнал описан в [session-journal](docs/session-journal.md).

Нативный программный прогон отличается от проверки телефона в руках ребёнка.
Детское ASR, слышимость, RFID и оптика требуют отдельной физической приёмки.
Остаточное распознавание собственной речи на акустическом тракте ещё возможно;
`AEC.ready` подтверждает согласованность временной шкалы, не устранение эха.
MISHKA не ставит диагнозы и не отправляет сообщения взрослым: локальная помощь
предлагает обратиться к взрослому рядом.
