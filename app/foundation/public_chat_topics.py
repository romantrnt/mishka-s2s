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
# Each family has three independently authored, short discussion questions.
# Group membership only selects copy for the already admitted label; it does
# not extend PUBLIC_NOUNS, title aliases, or the speech/navigation classifier.
# Keep category grammar neutral (including noun gender and number), with no
# claims about the visitor, no recall of earlier input, and no new facts.
_ANIMAL_TOPICS = frozenset((*ANIMALS, 'капибара', 'звери', 'животные', *"""
    зверёк зубр птенец китёнок лисята лисёнок медуза осьминог попугайчик
    совёнок мышонок зайчонок ласточка грач журавль жирафёнок крокодильчик
    выдра бобр улитка гусеница светлячок жучок жук червяк белочка ежонок
    щеночек тигрёнок пингвинёнок слонёнок
""".split()))
_FRESH_FOOD = frozenset("""
    абрикос апельсин арбуз банан вишня груша дыня капуста картофель малина
    морковь огурец персик помидор яблоко ягода брокколи виноград горох
    клубника кукуруза лимон орех свёкла тыква фасоль ананас
""".split())
_NATURE_TOPICS = frozenset("""
    лес море река ручей озеро водопад гора остров пещера вулкан пустыня
    океан песок камешек лед лёд лужа гриб капля
""".split())
_WEATHER_TOPICS = frozenset("""
    радуга снег снежинка дождь ветер облако облачко туча гроза солнце небо
""".split())
_PLANT_TOPICS = frozenset("""
    ель ёлка листик дерево куст одуванчик подсолнух трава цветок
""".split())
_SPACE_TOPICS = frozenset("""
    космос планета звезда звёздочка комета спутник галактика телескоп
""".split())
_VEHICLES = frozenset("""
    автобус автомобиль велосипед лодка поезд самолёт корабль парус кораблик
    подлодка лодочка пароход вертолёт машинка грузовик самосвал экскаватор
    трактор паровоз трамвай метро троллейбус самокат санки сани коньки лыжи
    машины машинки
""".split())
_TRAVEL_TOPICS = frozenset('аэропорт поездка мост дорога путешествие'.split())
_FANTASY_TOPICS = frozenset("""
    дракон дракончик единорог фея принцесса волшебник волшебство приключение
    сокровище сказочник супергерой сказки истории новая сказка
""".split())
_MUSIC_TOPICS = frozenset('музыка песня песенка гитара флейта пианино скрипка барабан нота'.split())
_ART_TOPICS = frozenset("""
    рисунок картинка рисование краска кисточка мелок пластилин лепка оригами
    карандаш альбом
""".split())
_PLAY_TOPICS = frozenset("""
    игрушка игрушки кубик мозаика конструктор головоломка пазл мяч мячик
    кукла карусель качели горка шар шарик пузырь робот юла
""".split())
_ACTIVITY_TOPICS = frozenset("""
    игры игры и сказки игра в слова прятки футбол хоккей плавание танец
    цирк фокус загадка считалка скороговорка
""".split())
_STORY_MEDIA = frozenset('мультфильм мультик книжка стихотворение'.split())


def _topic_questions(label: str) -> tuple[str, str, str]:
    if label == 'моггать':
        # Do not invite comparisons or judgements about someone's appearance.
        return ('Что значит это слово?', 'Как объяснить это слово?', 'Что хочешь об этом узнать?')
    if label == 'сикс-севен':
        return ('Что значит эта шутка?', 'Как её объяснить?', 'Что в ней смешного?')
    if label in _CARTOONS:
        return ('Кто там главный герой?', 'Что происходит в мультфильме?', 'Что там интересно?')
    if label in _GAMES:
        return ('Какие там бывают задания?', 'Что интересно в игре?', 'Как там всё устроено?')
    if label in {'динозавр', 'динозаврик'}:
        return ('Когда жили динозавры?', 'Как выглядели динозавры?', 'Чем они питались?')
    if label == 'рыба':
        return ('Какие бывают рыбы?', 'Как выглядит рыба?', 'Что интересного знаешь о рыбах?')
    if label in _ANIMAL_TOPICS:
        return ('Где живут такие животные?', 'Чем питаются такие животные?', 'Как они выглядят?')
    if label in _FRESH_FOOD:
        return ('Как это растёт?', 'Как можно описать вкус?', 'Какого цвета это бывает?')
    if label in FOOD or label == 'эскимо':
        return ('Как это готовят?', 'Как можно описать вкус?', 'Как это выглядит?')
    if label in _WEATHER_TOPICS:
        return ('Когда такое бывает?', 'Как это появляется?', 'Как это выглядит?')
    if label in _PLANT_TOPICS:
        return ('Как это растёт?', 'Где можно такое увидеть?', 'Как это выглядит?')
    if label in _NATURE_TOPICS:
        return ('Где можно такое увидеть?', 'Что бывает рядом?', 'Как это выглядит?')
    if label in _SPACE_TOPICS:
        return ('Что можно увидеть в космосе?', 'Как это выглядит?', 'Что интересно про космос?')
    if label in {'ракета', 'космонавт'}:
        return ('Как летают в космос?', 'Что можно увидеть в космосе?', 'Что нужно для полёта?')
    if label in {'машины', 'машинки'}:
        return ('Как они ездят?', 'Как они устроены?', 'Где можно их увидеть?')
    if label in _VEHICLES:
        return ('Как это движется?', 'Для чего это нужно?', 'Где такое можно увидеть?')
    if label in _TRAVEL_TOPICS:
        return ('Куда можно отправиться?', 'Что можно увидеть по дороге?', 'Что интересного бывает в пути?')
    if label in _FANTASY_TOPICS:
        return ('Какие бывают герои сказок?', 'Какие бывают волшебные истории?', 'Что случается в сказках?')
    if label == 'дружба':
        return ('Как люди дружат?', 'Что можно делать вместе?', 'Какие бывают добрые поступки?')
    if label in _MUSIC_TOPICS:
        return ('Как это звучит?', 'Как получается звук?', 'Какие бывают мелодии?')
    if label in {'пластилин', 'лепка'}:
        return ('Что можно слепить?', 'Как это делают?', 'Какие бывают фигурки?')
    if label == 'оригами':
        return ('Что можно сложить из бумаги?', 'Как складывают фигурки?', 'Какие бывают фигурки?')
    if label in _ART_TOPICS:
        return ('Как это делают?', 'Что можно нарисовать?', 'Что можно придумать?')
    if label in _STORY_MEDIA:
        return ('Какие бывают истории?', 'Кто там может быть героем?', 'Что можно придумать?')
    if label == 'цирк':
        return ('Что можно увидеть в цирке?', 'Кто выступает в цирке?', 'Что там интересно?')
    if label == 'игра в слова':
        return ('Какие слова бывают?', 'Что в этом интересно?', 'Какие бывают правила?')
    if label in {'игры и сказки', 'новая сказка'}:
        return ('Какие бывают герои?', 'Что в этом интересно?', 'Какие бывают истории?')
    if label in _ACTIVITY_TOPICS:
        return ('Как это делают?', 'Что в этом интересно?', 'Какие бывают правила?')
    if label in {'карусель', 'качели', 'горка'}:
        return ('Как это устроено?', 'Где такое можно увидеть?', 'Что в этом интересно?')
    if label in _PLAY_TOPICS or label in _PLAY:
        return ('Как с этим играют?', 'Как это устроено?', 'Что можно придумать?')
    # All other labels are admitted concrete everyday objects. No free text
    # can reach this branch; it is evaluated only over the finite registry.
    return ('Для чего это нужно?', 'Как это выглядит?', 'Где такое можно увидеть?')


def _topic_pool(label, original):
    if label == 'блин':
        # A bare singular «блин!» is also an exclamation, classified as
        # an attention request. The food discussion uses the reviewed noun
        # in plural and never offers another activity. Preserve old exact
        # copy only for the already-dispatched receipt/echo-repair set.
        return ('Блины. Что хочешь узнать?', 'Блины. Как их готовят?',
                'Блины. Как можно описать вкус?', 'Блины. Как они выглядят?')
    prefix = original.split('!', 1)[0].split('.', 1)[0]
    # The longest English title would otherwise exceed the same eight-word
    # budget as the general chat invitations. Keep legacy copy callable for
    # exact echo repair, but don't pick that long line as a new introduction.
    if len(original.split()) > 8:
        original = f'{prefix}. Что тебе интересно?'
    return (original, *(f'{prefix}. {question}' for question in _topic_questions(label)))


_TOPIC_OPENINGS = {label: _topic_pool(label, line) for label, line in _OPENING_LINES.items()}
# Exact old public copy remains valid for already-dispatched receipts and
# deterministic echo recovery. New native intros use this same closed set.
PUBLIC_TOPIC_INTROS = frozenset((*_OPENING_LINES.values(),
                                *(line for pool in _TOPIC_OPENINGS.values() for line in pool)))


def topic_opening_variants(verified_label):
    """Four authored choices for an exact admitted canonical label, or none."""
    return _TOPIC_OPENINGS.get(verified_label, ())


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
