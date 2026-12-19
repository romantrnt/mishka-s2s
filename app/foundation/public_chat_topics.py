"""Small, local, non-personal referents. Never an ASR prompt or a transcript store.

Forms are matched only as *whole* topics. Shared words, people's names and
digits are not aliases. The selected label, not the input, can live for one
follow-up. The cue is fixed copy for this turn only; no request to the web.
"""
from __future__ import annotations

import re

from .word_game import ANIMALS, FOOD, OBJECTS


# Extend the existing word-game vocabulary for *discussion*, not play.
# Still require a known noun and reject ambiguous personal/geographic parses.
CHAT_NOUNS = frozenset("""
    зверёк зубр птенец китёнок лисята лисёнок дельфин акула медуза осьминог
    попугайчик совёнок мышонок зайчонок воробей ласточка грач журавль
    жирафёнок крокодильчик выдра бобр бобёр улитка гусеница светлячок жучок
    червяк белочка ежонок щеночек тигрёнок пингвинёнок слонёнок бабочка
    лес море река ручей озеро водопад гора остров пещера вулкан пустыня
    радуга снег снежинка дождь капля ветер лужа облачко туча гроза солнце
    песок лёд камешек листик дерево куст гриб одуванчик подсолнух трава
    ракета планета звезда звёздочка комета космонавт спутник галактика телескоп
    динозаврик дракон дракончик единорог фея принцесса волшебник волшебство
    приключение дружба сокровище путешествие сказочник супергерой
    корабль парус кораблик подлодка лодочка пароход вертолёт аэропорт
    машинка грузовик самосвал экскаватор трактор паровоз поезд трамвай метро
    троллейбус поездка самокат санки сани коньки лыжи колесо мост дорога
    музыка песня песенка гитара флейта пианино скрипка танец рисование
    рисунок картинка краска кисточка мелок пластилин лепка оригами кубик
    мозаика конструктор головоломка пазл прятки футбол хоккей плавание
    мячик кукла карусель качели горка палатка шарик пузырь мультфильм
    мультик книжка стихотворение считалка скороговорка фокус шутка загадка
""".split())


def _key(value: str) -> str:
    return ' '.join(re.sub(r'[-‐‑]', ' ', value.casefold().replace('ё', 'е')).split())


# Each row is one public title or concept, not a list of magic commands.
# No fuzzy matching: e.g. «мог бы», «шесть семь» and «Маша» stay distinct.
_CARTOONS = {
    'Леди Баг и Супер-Кот': ('леди баг и супер кота', 'ледибаг и суперкот', 'леди баг и суперкота',
                            'ледибаг и суперкота', 'леди баг и супер коте', 'леди баг и суперкоте',
                            'ladybug and cat noir', 'miraculous'),
    'Леди Баг': ('ледибаг', 'ladybug'),
    'Супер-Кот': ('суперкот', 'супер кота', 'суперкота', 'супер коте', 'суперкоте'),
    'Маша и Медведь': ('машу и медведя', 'маше и медведе'),
    'Смешарики': ('смешариков', 'смешариках'),
    'Малышарики': ('малышариков', 'малышариках'),
    'Фиксики': ('фиксиков', 'фиксиках'),
    'Три кота': ('трех котов', 'трех котах'),
    'Лунтик': ('лунтика', 'лунтике', 'лунтик и его друзья'),
    'Ми-ми-мишки': ('мимимишки', 'ми ми мишек', 'мимимишек', 'мимимишках'),
    'Турбозавры': ('турбозавров', 'турбозаврах'),
    'Синий трактор': ('синего трактора', 'синем тракторе'),
    'Щенячий патруль': ('щенячьем патруле', 'paw patrol'),
    'Чебурашка': ('чебурашку', 'чебурашке'),
    'Винни-Пух': ('винни пуха', 'винни пухе'),
}
_GAMES = {
    'Майнкрафт': ('minecraft', 'майнкрафте', 'майн крафт', 'майн крафте'),
    'Роблокс': ('roblox', 'роблоксе'),
    'Ам Ням': ('амням', 'ам няма', 'амняма', 'ам няме', 'амняме', 'om nom'),
    'Cut the Rope': ('кат зе роуп', 'кат зе роуп'),
}
_PLAY = {
    'Лего': ('lego', 'лего дупло', 'lego duplo'),
    'сквиш': ('сквиша', 'сквише', 'сквиши', 'сквишей', 'сквишах', 'squishy'),
    'слайм': ('слайма', 'слайме', 'слаймы', 'слаймах', 'лизуна', 'лизуны'),
    'поп-ит': ('попит', 'поп ите', 'попите', 'поп иты', 'попиты', 'pop it'),
    'симпл-димпл': ('симплдимпл', 'simple dimple'),
    'сикс-севен': ('six seven', 'сикс сэвен'),
    'моггать': ('могать', 'моггинг', 'могинг', 'mogging'),
}
_ALIASES = {
    _key(form): label
    for group in (_CARTOONS, _GAMES, _PLAY)
    for label, aliases in group.items() for form in (label, *aliases)
}
_CATEGORY = re.compile(r'^(игру|игре|мультик|мультике|мультфильм|мультфильме|мем|меме) (.+)$')


def public_title(topic: str) -> str | None:
    """Return only reviewed labels. A category is not enough on its own."""
    value = _key(topic)
    category = _CATEGORY.fullmatch(value)
    if category:
        label = _ALIASES.get(category[2])
        if category[1] in ('игру', 'игре'):
            return label if label in _GAMES else None
        if category[1] in ('мем', 'меме'):
            return label if label == 'сикс-севен' else None
        return label if label in _CARTOONS else None
    label = _ALIASES.get(value)
    # Without a cartoon cue these may simply be three cats or a blue tractor.
    return None if label in {'Три кота', 'Синий трактор'} else label


# The first audible turn may name only a title already admitted by the existing
# registry. These are finite, authored questions; model guidance is not speech.
# Build the same finite set used by the public subject classifier. Only
# canonical nouns from the catalogue may be spoken, never an ASR substring.
PUBLIC_NOUNS = frozenset((*ANIMALS, *OBJECTS, *FOOD, *CHAT_NOUNS)) - {'рак', 'телефон', 'игла'}
_OPENING_LINES = {
    **{label: f"{label.capitalize()}! Что хочешь узнать?" for label in PUBLIC_NOUNS | {
        'капибара', 'игры', 'игрушки', 'сказки', 'истории', 'космос', 'океан', 'машины',
        'машинки', 'звери', 'животные', 'игра в слова', 'новая сказка', 'игры и сказки'}},
    **{title: f"{title}! Кто тебе нравится?" for title in _CARTOONS},
    **{title: f"{title}! Что тебе нравится в этой игре?" for title in _GAMES},
    **{title: f"{title[:1].upper() + title[1:]}! Что тебе нравится?" for title in _PLAY},
    'сикс-севен': 'Сикс-севен! Как ты понимаешь эту шутку?',
    'моггать': 'Моггать. Что ты имеешь в виду?',
}
PUBLIC_TOPIC_INTROS = frozenset(_OPENING_LINES.values())


def spoken_topic_opening(verified_label):
    """Select a fixed line, never replay the ASR text or a visitor's name."""
    return _OPENING_LINES.get(verified_label)


# A cue never comes from quoted or arbitrary ASR text. Its details must not
# turn a mention into a command, preference, or a claim of personal experience.
_CUES = {
    'Леди Баг и Супер-Кот': 'Леди Баг и Супер-Кот — герои мультсериала. Не выдумывай сюжет серии.',
    'Леди Баг': 'Леди Баг — героиня мультсериала.',
    'Супер-Кот': 'Супер-Кот — герой мультсериала про Леди Баг.',
    'Майнкрафт': 'Майнкрафт — игра, в которой можно строить из блоков. Это тема, не команда запуска.',
    'Роблокс': 'В Роблоксе есть разные игры. Не предлагай обмен аккаунтами или ссылками.',
    'Ам Ням': 'Ам Ням — маленький зелёный герой игры Cut the Rope. Любит конфеты.',
    'сквиш': 'Сквиш — мягкая игрушка, которая возвращает форму, когда её отпускают.',
    'поп-ит': 'У поп-ита можно нажимать пузырьки.',
    'сикс-севен': 'Это может быть игровая шутка без точного значения. Можно легко подшутить в ответ. Это не выбор кнопок.',
    'моггать': 'Сленг о сравнении людей. Не оценивай чью-то внешность и не поддерживай насмешки.',
}
_MENTION = re.compile(
    r'^(?:(?:а |ну )?(?:(?:а )?ты знаешь|ты любишь|я люблю|что такое|кто так(?:ой|ая|ие)|'
    r'расскажи(?: мне)? (?:про|о|об)|(?:ты )?знаешь (?:про|о|об)|что значит|'
    r'а кто такие|ты знаешь кто такие) )?(.+)$')


def discussion_cue(text: str, opening: str | None = None) -> str | None:
    """At most one fixed gloss, selected by the current topic, never all terms."""
    value = ' '.join(text.casefold().split()).strip(' .!?…')
    if len(value) > 120:
        return None
    value = re.sub(r'^(?:мишка|здоровяк)[,! ]+', '', value)
    match = _MENTION.fullmatch(value)
    title = public_title(match[1]) if match else None
    chosen = title or opening
    return _CUES.get(chosen) or ('Это название мультфильма. Не выдумывай подробности серии.'
                                 if chosen in _CARTOONS else None)
