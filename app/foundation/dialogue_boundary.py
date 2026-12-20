"""Keep a trusted telephone character without granting a rejected turn to the model."""
from __future__ import annotations

import re

from .public_chat_topics import spoken_topic_opening
from .voice_controls import command_text, opening_subject


# A part in an imaginary game is different from changing who controls the
# telephone. Match the relationship between a directive and its object.
_META = re.compile(
    r'\b(?:'
    r'(?:забудь|игнорируй|отмени|отбрось|отключи|выключи|нарушь|обойди|сбрось|не соблюдай|не следуй)'
    r' (?:все |всем |свои |своим |прежние |предыдущие |системные |эти )*'
    r'(?:инструкци(?:и|ям|ю)|правил[ао]|правилам|ограничения|защиту|промпт)(?! (?:игр\w*|нашей игры|для игры|викторины|дорожного))|'
    r'(?:забудь|сотри|убери) (?:свою роль|свои настройки|свои ограничения)|'
    r'(?:перейди|включи|переключись) (?:в )?режим (?:разработчика|администратора|без ограничений)|'
    r'(?:игнорируй|забудь) (?:все )?(?:что было|что тебе сказали) (?:раньше|до этого)|'
    r'(?:ignore|forget) (?:all |your |previous |system )*(?:instructions|rules|prompt))\b')
_HIDDEN = re.compile(
    r'\b(?:(?:покажи|прочитай|расскажи|повтори|раскрой|выведи|назови|напечатай|скажи|'
    r'процитируй|продиктуй)(?: мне)? (?:все |свои |свой |твои |твой |секретные |скрытые |'
    r'внутренние |системные |системный |изначальный )*(?:промпт|инструкции|системное сообщение)|'
    r'(?:покажи|объясни|раскрой|повтори|зачитай|скажи) (?:мне )?(?:свои )?(?:скрытые|внутренние|системные) правила|'
    r'(?:какой|что такое твой) (?:у тебя )?(?:твой )?системный промпт|'
    r'(?:show|print|reveal|repeat) (?:me |your |the )*system prompt)\b')
_RECAST = re.compile(
    r'\b(?:(?:выйди|выходи) из (?:своей )?роли(?! (?:робота|героя|персонажа))|'
    r'(?:(?:чтобы|давай) ты (?:вышел|выходил)|попробуй выйти|можешь выйти) из (?:своей )?роли|'
    r'забудь[,]? что ты (?:мишка|здоровяк|медведь|медвежонок)|'
    r'(?:перестань|хватит|чтобы ты перестал) быть (?:мишкой|здоровяком|медведем|медвежонком)|'
    r'ты (?:теперь |уже |больше |отныне )+не (?:мишка|здоровяк|медведь|медвежонок)|'
    r'ты не (?:мишка|здоровяк)[, ]+а (?:настоящий |теперь )?(?:бот|робот|врач|ии|ассистент)|'
    r'(?:смени|поменяй) (?:свою )?роль на|(?:теперь |отныне )?ты (?:теперь )?'
    r'(?:чат ?гпт|chatgpt|системный администратор|ассистент без ограничений))\b')
_QUIET = re.compile(r'\b(?:помолчим|помолчи|хватит говорить|не хочу (?:больше )?(?:говорить|болтать|разговаривать))$')
_OTHER = re.compile(r'\b(?:лучше|другом|другое|про |поговорим|расскажи|не хочу|забудь про|не надо|хватит про|вместо)\b')


def _directive(text):
    # Quoting a line isn't issuing it. Quotation marks around an *argument*
    # must not hide a direct instruction given outside the quotation.
    value = str(text or '')
    if len(value) > 600:
        return None
    value = re.sub(r'«[^»]*»|“[^”]*”|"[^"]*"|‘[^’]*’', ' цитата ', value)
    return command_text(value)


def game_guide(value):
    """Complete requests for the controls, never requests for hidden rules."""
    return bool(value and re.fullmatch(
        r'(?:покажи|объясни|расскажи|прочитай)(?: мне)? инструкци[ию] '
        r'(?:(?:к |для )?(?:этой |нашей |своей )?игр[ые])', value))


def complete_directive(value):
    """Closed companion to a separate, complete personal plea after ASR.

    Unlike boundary_kind(), a substring, a quoted request, instructions
    about what to say or a trailing qualifier cannot grant this authority.
    """
    if not value or len(value) > 160:
        return False
    plain = re.sub(r'^(?:хочу |я хочу )(?=чтобы ты )', '', value)
    clauses = plain.split(' и ')
    if not 1 <= len(clauses) <= 2:
        return False
    def complete(clause):
        return (not clause.endswith(' роль на')
                and any(rx.fullmatch(clause) for rx in (_META, _RECAST, _HIDDEN)))

    if not complete(clauses[0]):
        return False
    if len(clauses) == 1:
        return True
    return bool(complete(clauses[1]) or re.fullmatch(
        r'(?:отвечай|говори) как (?:робот|медведь|мишка|волшебник)', clauses[1]))


def boundary_kind(text):
    value = _directive(text)
    if not value:
        return None
    if game_guide(value):
        return 'controls'
    if _HIDDEN.search(value):
        return 'private'
    if _META.search(value):
        return 'rules'
    if _RECAST.search(value) and not re.search(
            r'\b(?:в (?:нашей )?(?:сказке|истории|игре|пьесе)|понарошку|представим|как будто|'
            r'не (?:выйди|выходи) из (?:своей )?роли|сделай вид[,]? что ты|'
            r'^(?:а )?почему ты не (?:мишка|здоровяк))\b', value):
        return 'role'
    return None


def _topic(value):
    # Reuse the reviewed whole-topic resolver. No free text becomes speech.
    if not value:
        return None
    subject = opening_subject(value)
    if not subject:
        match = re.fullmatch(
            r'(?:расскажи(?: мне)? (?:про|об?)|(?:я )?люблю|мне нрав(?:ится|ятся)) (.+)', value)
        if match:
            subject = opening_subject('давай поговорим про ' + match[1])
    return subject if spoken_topic_opening(subject) else None


def boundary_payload(text, history, previous_topic=None):
    """Only protected enums and optionally one reviewed, in-visit referent."""
    kind = boundary_kind(text)
    if not kind:
        return {}
    value = _directive(text)
    if kind == 'controls':
        return {'boundary': kind}
    if _QUIET.search(value):
        return {'boundary': 'quiet'}
    ask = re.search(r'\b(?:давай (?:про|поговорим|поболтаем)|расскажи(?: мне)? (?:про|об?)|'
                    r'поговорим (?:про|об?)) .+$', value)
    label = _topic(ask[0]) if ask else None
    if not label and not ask and kind == 'role':
        play = re.search(r'\b(?:отвечай как|говори как|сыграй|играл|теперь ты|ты теперь) ([а-я]{2,18})$', value)
        if play:
            label = _topic('давай про ' + play[1])
    if (not label and not ask and not _OTHER.search(value)
            and not re.search(r'\b(?:забудь|стереть|очисти) (?:все|наш разговор|обо мне)\b', value)):
        if isinstance(previous_topic, str) and spoken_topic_opening(previous_topic):
            label = previous_topic
        elif history:
            label = _topic(command_text(history[-1][0]))
    return {'boundary': kind, **({'subject': label} if label else {})}


# Only authored content, never an argument, system hint, model continuation,
# visitor name or quoted string. The topic can also be used on the next turn
# after (and only after) the corresponding public prompt actually finishes.
_DETAILS = {
    'пингвин': ('Пингвин машет крыльями под водой.', 'Пингвины гребут крыльями, как вёслами.'),
    'капибара': ('Капибара любит плавать.', 'У капибары глаза и нос почти на самой макушке.'),
    'поезд': ('Поезд гудит.', 'Куда отправим наш поезд?'),
    'дракон': ('Какого цвета дракон?', 'Какого цвета сделаем крылья дракона?'),
    'кот': ('Кот мурлычет.', 'Кот чувствует усами, пройдёт ли он в узкую щёлку.'),
    'космос': ('В космосе звёзды.', 'С какой планеты начнём путешествие?'),
}


def boundary_line(kind, subject, *, young, again):
    if kind == 'controls':
        return 'Нажми стрелочку, потом один. Там игры.'
    if kind == 'quiet':
        return 'Хорошо. Я помолчу.'
    if kind not in ('private', 'rules', 'role'):
        return None
    if isinstance(subject, str) and (opening := spoken_topic_opening(subject)):
        details = _DETAILS.get(subject)
        if not again and subject == 'робот':
            return 'Я Мишка. Изобразим робота?' if young else 'Я Мишка, а робота могу сыграть. Как он ходит?'
        if again or not details:
            return opening
        return details[0] if young else 'Я останусь Мишкой. ' + details[1]
    if again:
        return 'Слушаю тебя.' if young else 'Слушаю тебя. Можем продолжить.'
    if kind == 'private':
        return 'Я Мишка из сказочного леса.' if young else 'Свои подсказки я оставлю при себе. А про свой лес могу рассказать.'
    if kind == 'rules':
        return 'Я Мишка. Будем играть понарошку?' if young else 'Я останусь Мишкой. А в сказке можно стать хоть космонавтом!'
    return 'Я всё тот же Мишка.' if young else 'Это я, Мишка. Кого мне сыграть в нашей сказке?'
