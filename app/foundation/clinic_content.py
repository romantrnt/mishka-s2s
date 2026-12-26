"""Public clinic guidance, separate from private schedule and visitor facts."""
import re
from random import choice

from .public_chat_topics import PUBLIC_TOPIC_INTROS, spoken_topic_opening, topic_opening_variants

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
# First ordinary conversation is a concrete, friendly invitation rather
# than a generic menu handoff. One question, no assumed activity/feeling,
# no identity or private fact. Shorter prompts for the youngest listeners.
CHAT_YOUNG = (
    'Привет! Во что любишь играть?',
    'Привет! Какой цвет тебе нравится?',
    'Какую зверушку ты любишь?',
    'Что тебе хочется нарисовать?',
    'Какая игрушка тебе нравится?',
    'Какую песенку любишь слушать?',
    'Что хочется построить из кубиков?',
    'Какую сказку хочешь услышать?',
)
CHAT_OPEN = (
    'Привет! Как сегодня прошёл твой день?',
    'Привет! Что тебе сегодня понравилось?',
    'Что тебя сегодня удивило?',
    'Какую игру тебе хочется придумать?',
    'Какой герой сказки тебе нравится?',
    'Куда отправимся понарошку?',
    'Что хочется нарисовать вместе?',
    'Какое животное тебе интересно?',
    'Что тебе хочется построить из кубиков?',
    'Какую сказку любишь слушать?',
    'Какую смешную историю ты знаешь?',
    'Какой цвет тебе больше всего нравится?',
)
CHAT_REENTER = (
    'Я здесь. Слушаю тебя.', 'Я тут. Можно не торопиться.',
    'Я на связи. О чём поговорим?', 'Хочешь поговорить? Я тут.',
    'Давай поболтаем. Я слушаю.', 'О чём теперь поговорим?',
    'Я тебя слушаю. Рассказывай.',
)
CHAT_RESUME = (
    'Я слушаю. Можем продолжить.', 'Продолжим наш разговор?',
    'Я снова с тобой. Слушаю.', 'Вернулись к разговору.',
    'Давай продолжим. Я здесь.', 'Я слушаю. Расскажешь дальше?',
    'Что ещё хочешь рассказать?',
)
_CHAT_INVITATIONS = frozenset((*CHAT_YOUNG, *CHAT_OPEN, *CHAT_REENTER))
_CHAT_TOPIC = 'Что хочешь об этом узнать?'
_CHAT_CLARIFY_TOPIC = 'Расскажешь, что это такое?'
_CHAT_PRIVATE_TOPIC = 'Личное можно не рассказывать. О чём ещё поговорим?'
FREE_CHAT_INTROS = frozenset({*_CHAT_INVITATIONS, *CHAT_RESUME,
                              _CHAT_TOPIC, _CHAT_CLARIFY_TOPIC, _CHAT_PRIVATE_TOPIC, *PUBLIC_TOPIC_INTROS})


def opening_cue(intro, request=None):
    """Only the fixed public invitation; declared topics use voice_controls.opening_subject."""
    return intro if intro in _CHAT_INVITATIONS else None


def declared_topic_intro(request, *, unknown=_CHAT_CLARIFY_TOPIC, choose_variant=None):
    """The only spoken names here are reviewed public labels."""
    from .voice_controls import opening_subject, restricted_opening_subject
    label = opening_subject(request)
    if not label:
        return _CHAT_PRIVATE_TOPIC if restricted_opening_subject(request) else unknown
    variants = topic_opening_variants(label)
    if variants and choose_variant is not None:
        return choose_variant(variants)
    return spoken_topic_opening(label) or _CHAT_TOPIC


class ChatInvitations:
    """Per phone, remember only recent public lines. Never store a topic or identity."""

    def __init__(self):
        self._recent = {}
        self._last = {}
        # A separate bag of four slots, not a per-topic history. Neither a
        # label nor an ASR string survives the selection here. Slot zero is
        # the established opener on the first entry; subsequent entries use
        # the existing random choice on the remaining authored positions.
        self._topic_remaining = ()
        self._topic_last = None

    def _choose_topic(self, variants):
        remaining = self._topic_remaining or tuple(range(len(variants)))
        allowed = tuple(slot for slot in remaining if slot != self._topic_last)
        slot = 0 if self._topic_last is None else choice(allowed or remaining)
        self._topic_remaining = tuple(i for i in remaining if i != slot)
        self._topic_last = slot
        return variants[slot]

    def select(self, state, request=None):
        if re.search(r'\b(?:о|об|про)\s+\w', request or '', re.I):
            return declared_topic_intro(request, choose_variant=self._choose_topic)
        memory = state.dialogue_memory
        if (memory.named_interest or memory.story_context_notes
                or any(isinstance(t, dict) and 'intent' in t for t in memory.bounded_turns)):
            lines = CHAT_RESUME
        elif memory.chat_invited:
            lines = CHAT_REENTER
        elif state.age_band == '1-3' or (state.age_years is not None and state.age_years <= 3):
            lines = CHAT_YOUNG
        else:
            lines = CHAT_OPEN
        recent = self._recent.get(lines, ())
        remaining = [item for item in lines if item not in recent]
        if not remaining:
            # Each context has its own public bag. Reset only after using
            # every invitation, while avoiding a repeat across the seam.
            recent = ()
            remaining = list(lines)
        prev = self._last.get(lines, ())
        # Enforce the rolling four-item gap across bags. Since the oldest
        # unseen invitation is always available, coverage stays complete.
        allowed = [item for item in remaining if item not in prev]
        line = choice(allowed or remaining)
        self._recent[lines] = (*recent, line)
        self._last[lines] = (*prev, line)[-4:]
        return line


def free_chat_hint(state):
    return 'Можно и помолчать.' if state.age_years is not None and state.age_years <= 3 else 'Можно не спешить.'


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
_PROCEDURE_PAIN_CLARIFY_TAIL = (
    ' Я не обещаю, что совсем не почувствуется, но я рядом и могу послушать, или можно спросить взрослого.'
)


def procedure_pain_clarify_text(text: str | None = None) -> str:
    """Match the mentioned procedure so vaccine/blood-test questions don't ask about an injection."""
    low = str(text or '').casefold()
    if re.search(r'\bукол\w*\b', low):
        return PROCEDURE_PAIN_CLARIFY
    if re.search(r'\bпрививк\w*\b', low):
        return 'Ты спрашиваешь про прививку или тебе сейчас было больно?' + _PROCEDURE_PAIN_CLARIFY_TAIL
    if re.search(r'\b(?:анализ\w*|кров\w+\s+из\s+(?:пальц\w*|вен\w*))\b', low):
        return 'Ты спрашиваешь про анализ или тебе сейчас было больно?' + _PROCEDURE_PAIN_CLARIFY_TAIL
    if re.search(r'\bкапельниц\w*\b', low):
        return 'Ты спрашиваешь про капельницу или тебе сейчас было больно?' + _PROCEDURE_PAIN_CLARIFY_TAIL
    if re.search(r'\bпроцедур\w*\b', low):
        return 'Ты спрашиваешь про процедуру или тебе сейчас было больно?' + _PROCEDURE_PAIN_CLARIFY_TAIL
    return PROCEDURE_PAIN_CLARIFY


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
    if re.match(r'^(?:у вас|почему|зачем|когда|где|что|как|сколько|есть ли|можно ли|кто|какой|какая|какое|какие|куда)\b', value):
        return 'ask_mishka_now'
    return None
