"""Public clinic guidance, separate from private schedule and visitor facts."""
import re

from .public_chat_topics import PUBLIC_TOPIC_INTROS, spoken_topic_opening

MENU_BACK_GUIDE = 'Чтобы вернуться, нажми стрелочку.'
SUPPORT_SECTION_TEXT = 'Клиника и полезные фразы.'
SUPPORT_MENU_ITEMS = (('clinic', 'О клинике'), ('tell', 'Как сказать, что нужно'), ('ask', 'Как задать вопрос'))
SUPPORT_MENU_TEXT = (SUPPORT_SECTION_TEXT + ' Один — о клинике. Два — как сказать, что нужно. '
                     'Три — как задать вопрос. ' + MENU_BACK_GUIDE)
CLINIC_INTRO = 'В клинике есть необычное зеркало. Оно повторяет движения.'
CLINIC_INTRO_NEUTRAL = 'В клинике есть бассейн и сенсорная комната.'
TELL_INTRO = 'Взрослому можно сказать «Мне нужна пауза». Я слушаю.'
ASK_INTRO = 'Можно спросить «Что будет дальше?» Я слушаю.'
# An explicit request to talk from outside the chooser needs no example.
DIRECT_TELL_INTRO = 'Я слушаю. Что хочешь мне рассказать?'
DIRECT_ASK_INTRO = 'Что хочешь у меня спросить?'
STORY_PAUSE_GUIDE = 'Шесть — продолжить. Чтобы закончить, нажми стрелочку.'
# Only fixed public speech can enter the native intro stream.
_CHAT_YOUNG = 'Поговорим про котёнка?'
_CHAT_MIDDLE = 'Поговорим про зверей или про машины?'
_CHAT_OLDER = 'Поболтаем про космос или про океан?'
_CHAT_GENERAL = 'Поговорим о животных или о путешествиях?'
_CHAT_RESUME = 'Я слушаю. Можем продолжить.'
_CHAT_TOPIC = 'Что хочешь об этом узнать?'
_CHAT_CLARIFY_TOPIC = 'Расскажешь, что это такое?'
_CHAT_PRIVATE_TOPIC = 'Личное можно не рассказывать. О чём ещё поговорим?'
FREE_CHAT_INTROS = frozenset({_CHAT_YOUNG, _CHAT_MIDDLE, _CHAT_OLDER, _CHAT_GENERAL, _CHAT_RESUME,
                              _CHAT_TOPIC, _CHAT_CLARIFY_TOPIC, _CHAT_PRIVATE_TOPIC, *PUBLIC_TOPIC_INTROS})


def opening_cue(intro, request=None):
    """Only the fixed public invitation; declared topics use voice_controls.opening_subject."""
    return intro if intro in {_CHAT_YOUNG, _CHAT_MIDDLE, _CHAT_OLDER, _CHAT_GENERAL} else None


def free_chat_intro(state, request=None):
    if re.search(r'\b(?:о|об|про)\s+\w', request or '', re.I):
        from .voice_controls import opening_subject, restricted_opening_subject
        label = opening_subject(request)
        if not label:
            return _CHAT_PRIVATE_TOPIC if restricted_opening_subject(request) else _CHAT_CLARIFY_TOPIC
        return spoken_topic_opening(label) or _CHAT_TOPIC
    memory = state.dialogue_memory
    if (memory.named_interest or memory.story_context_notes
            or any(isinstance(t, dict) and 'intent' in t for t in memory.bounded_turns)):
        return _CHAT_RESUME
    age = state.age_years
    if age is None or age > 7:
        return _CHAT_GENERAL
    if age <= 3:
        return _CHAT_YOUNG
    return _CHAT_MIDDLE if age <= 5 else _CHAT_OLDER


def free_chat_hint(state):
    intro = free_chat_intro(state)
    if intro == _CHAT_RESUME:
        return 'Можно не спешить.'
    if intro == _CHAT_YOUNG:
        return 'Можно и помолчать.'
    return 'Можно и про другое. Я слушаю.'


DEFAULT_DIALOGUE_INTRO = 'Я с радостью поговорю с тобой! Чтобы вернуться в меню, нажми стрелочку.'
DEFAULT_DIALOGUE_RETURN = 'Вернулись к разговору. Чтобы вернуться в меню, нажми стрелочку.'
HELP_TURN_GUIDANCE = (
    'Ты в разделе помощи. Откликнись на то, что собеседник сам рассказал. '
    'Не предполагай заранее боль, страх или беду. Не проси имя, адрес или диагноз. '
    'Если непонятно, задай один конкретный вопрос. Не обещай, что кто-то придёт '
    'или что ты кого-то вызвал. Выйти можно стрелочкой.'
)
CONCERN_GUIDE = ('Я слушаю. Если нужна помощь, позови взрослого рядом. '
    'Чтобы вернуться в меню, нажми стрелочку. Или скажи: «Давай о другом».')
PAIN_CLARIFY = 'Тебе сейчас больно или это было раньше?'
FEAR_CLARIFY = 'Ты про то, что было раньше, или тебе сейчас страшно?'
PROCEDURE_PAIN_QUESTION = (
    'У всех бывает по-разному: кто-то чувствует короткий щипок, а кто-то почти ничего. '
    'Я не врач и не хочу угадывать — лучше спросить медсестру или взрослого рядом.'
)
PROCEDURE_PAIN_CLARIFY = (
    'Ты спрашиваешь про укол или тебе сейчас было больно? '
    'Я не обещаю, что совсем не почувствуется, но я рядом и могу послушать, или можно спросить взрослого.'
)


def clinic_intro(constraints=()):
    if {'avoid_parent_assumptions', 'avoid_body_assumptions', 'adult_neutral'}.intersection(constraints):
        return CLINIC_INTRO_NEUTRAL
    return CLINIC_INTRO

PUBLIC_CLINIC_CONTEXT = '''
APPROVED_PUBLIC_CLINIC_DATA (утверждённый публичный каталог, не медицинская карточка):
- В клинике есть бассейн, спортивный зал и сенсорная комната.
- У стойки регистрации встречают посетителей и помогают взрослым с документами.
- Есть кабинет врача и процедурная. При некоторых процедурах нужно спокойно лежать; взрослый помогает.
- Проводятся занятия с нейропсихологом или логопедом.
- Есть туалет и раковина, место ожидания для родителей после занятий и план здания.
- Интерактивное зеркало повторяет движения. Только если зеркало действительно рядом, ему можно помахать.
Отвечай на текущий вопрос по одному факту, не перечисляй всё сразу. Не утверждай, что ребёнок
уже был здесь. Положение зеркала, номера, этажи и маршруты неизвестны: не придумывай их,
не говори «смотри», «вот здесь» или «я покажу». Личный кабинет/врач/расписание берутся только
из существующего typed источника; эти публичные факты не дают доступа к карточке.
Рассказ и вопрос могут сменять друг друга в одном разговоре, без анкеты и нового знакомства.
При усталости не обещай несуществующее упражнение. Можно предложить доступную спокойную
игру с огоньками именно как игру; её запуск требует обычного подтверждённого запроса/согласия.
'''


def direct_conversation_intent(value):
    """Called only with unquoted full command text; safety still owns admission."""
    if not value:
        return None
    if re.fullmatch(r'(?:(?:я )?хочу|можно(?: я)?)(?: тебе| мишке)?(?: кое[- ]что| что[- ]то)? рассказать|'
                    r'можно я(?: тебе| мишке)?(?: кое[- ]что| что[- ]то)? расскажу|'
                    r'(?:я )?хочу рассказать(?: тебе| мишке)?|рассказать мишке', value):
        return 'open_tell_mishka'
    if re.fullmatch(r'(?:(?:я )?хочу|можно)(?: тебя| мишку)?(?: кое[- ]что| что[- ]то)? спросить|'
                    r'можно я(?: тебя| мишку)?(?: кое[- ]что| что[- ]то)? спрошу|'
                    r'спросить мишку', value):
        return 'open_ask_mishka'
    if re.match(r'^(?:у вас|почему|зачем|когда|где|что|как|сколько|есть ли|можно ли|кто|какой|какая|какие|куда)\b', value):
        return 'ask_mishka_now'
    return None
