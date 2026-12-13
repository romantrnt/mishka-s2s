[English](README.md) · [**Русский**](README.ru.md) · [简体中文](README.zh-CN.md)

<img align="right" width="96" height="96" src="docs/readme/mascot.png" alt="">

<div align="center">


# Мишка

<img src="docs/images/showcase/partners.png" width="490" alt="Наше Здоровье × ARCHIDIGITAL">

**Голосовой телефон для детской клиники.**

[![Expo: Phone](https://img.shields.io/badge/Expo-Phone-007D79?style=flat-square&logo=githubpages&logoColor=white)](https://romantrnt.github.io/mishka-s2s/docs/expo/) [![Expo: Operator](https://img.shields.io/badge/Expo-Operator-365B82?style=flat-square&logo=githubpages&logoColor=white)](https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html) [![Python: 3.12](https://img.shields.io/badge/Python-3.12-3776AB?style=flat-square&logo=python&logoColor=white)](https://github.com/romantrnt/mishka-s2s/blob/mishka/requirements.txt)

</div>

Ребёнок снимает трубку или запускает телефон с клавиатуры. Мишка знакомится и предлагает поговорить, поиграть или послушать сказку. Семь клавиш с подсветкой позволяют пройти меню без голоса. Взрослый следит за устройством и сессией в отдельной панели.

В браузере открываются экраны Expo без подключения к стенду. Физический прототип показывали на MedTravelExpo 2026.

Три языка README относятся к документации; телефон говорит по-русски. При доступном профиле приветствие и занятия адаптируются. В игре свет показывает активные органы управления.

## Что можно сделать

| Сценарий | Как работает |
| --- | --- |
| Поговорить | Задавать вопросы, выбирать занятие голосом или кнопками. |
| Поиграть | Отвечать в трубку или нажимать клавиши по правилам игры. |
| Послушать | Включить записанную сказку или назвать тему для новой. |
| Начать визит | Открыть гостевой режим или использовать доступный профиль. |
| Следить за устройством | Оператор видит сессию и состояние телефона. Настройки остаются в панели телефона. |

[Кнопки и сценарии](docs/product-guide.md) · [Панель оператора](docs/operator-console.md) · [Журнал](docs/session-journal.md)

## Голос и железо

`Микрофон трубки → Whisper → сценарий и модель диалога → синтез речи → динамик`

Сценарием и действиями управляет приложение на Python. Модель отвечает за диалог, а события трубки, клавиатура и подсветка обрабатываются отдельно. В описанном локальном профиле работают Whisper large-v3-turbo, Ollama и Shtorm VoxCPM2-RU. Веб-панели получают состояние по HTTP и WebSocket.

[Архитектура](docs/architecture.md) · [Голосовой контур](docs/experimental-voice.md) · [Контракт устройства](docs/remote-device-contract.md)

```text
микрофон → Whisper → маршрутизатор сессии → диалог или сценарий
                                                   ↓
динамик ← воспроизведение ← запись или синтезированный ответ
датчик трубки + клавиатура → маршрутизатор → контроллер света
телефон + панель оператора ← HTTP / WebSocket → приложение
```

Записанные подсказки и синтезированные ответы проходят общий путь воспроизведения сессии. Языковая модель не управляет железом.

## Запуск

На подготовленном стенде выполните `./start.sh`. Для новой установки нужны Python 3.12, подходящая сборка PyTorch и драйверы GPU, локальные модели и заполненный `.env`. См. [настройку и восстановление](docs/OPERATIONS.md), [пример окружения](.env.example) и [автозапуск Windows](docs/windows-autostart.md). Панели находятся на `/console` и `/console/operator`.

`mishka` — основная ветка и источник GitHub Pages. [`mishka-expo`](https://github.com/romantrnt/mishka-s2s/tree/mishka-expo) — исходники выставочной версии.

Используйте `/ready` для программного состояния, а звук, трубку, свет и RFID проверяйте на самом устройстве.

## Экраны

<table>
<tr>
<td width="50%"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/"><img width="480" src="docs/images/showcase/phone.webp" alt="Панель телефона"></a></td>
<td width="50%"><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html"><img width="480" src="docs/images/showcase/operator.webp" alt="Панель оператора"></a></td>
</tr>
<tr>
<td><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/"><strong>Панель телефона</strong></a></td>
<td><a href="https://romantrnt.github.io/mishka-s2s/docs/expo/operator.html"><strong>Панель оператора</strong></a></td>
</tr>
</table>
