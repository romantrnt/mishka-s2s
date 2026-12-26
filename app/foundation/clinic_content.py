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
# Selecting six is an invitation to talk, not an instruction to answer
# a random question. A short acknowledgement leaves the floor with the
# listener; the existing owned playback/capture path supplies the transition.
# The same small banks vary wording, not topic. An explicit child-selected
# topic is still handled by declared_topic_intro below.
CHAT_YOUNG = (
    'Привет! Я слушаю.',
    'Привет! Давай поболтаем.',
    'Привет! Рассказывай, я слушаю.',
    'Привет! Я тебя слушаю.',
    'Привет! Можно не спешить.',
    'Я тебя слушаю.',
    'Давай поболтаем. Я слушаю.',
    'Я тут. Можно не спешить.',
)
CHAT_OPEN = (
    'Привет! Давай поболтаем. Я слушаю.',
    'Привет! Я тебя слушаю.',
    'Привет! Расскажи, что захочешь.',
    'Привет! Давай поговорим.',
    'Привет! Можно не торопиться.',
    'Давай поболтаем. Я слушаю.',
    'Я тебя слушаю. Рассказывай.',
    'Я тут. Можно не торопиться.',
)
CHAT_REENTER = (
    'Я здесь. Слушаю тебя.', 'Я тут. Можно не торопиться.',
    'Я на связи. Слушаю.', 'Давай поболтаем. Я слушаю.',
    'Я тебя слушаю. Рассказывай.',
)
CHAT_RESUME = (
    'Я слушаю. Можем продолжить.', 'Я снова с тобой. Слушаю.',
    'Вернулись к разговору.', 'Давай продолжим. Я здесь.',
    'Можем продолжить разговор.',
)
_CHAT_INVITATIONS = frozenset((*CHAT_YOUNG, *CHAT_OPEN, *CHAT_REENTER))
_CHAT_TOPIC = 'Что хочешь об этом узнать?'
_CHAT_CLARIFY_TOPIC = 'Расскажешь, что это такое?'
_CHAT_PRIVATE_TOPIC = 'Личное можно не рассказывать. О чём ещё поговорим?'
FREE_CHAT_INTROS = frozenset({*_CHAT_INVITATIONS, *CHAT_RESUME,
                              _CHAT_TOPIC, _CHAT_CLARIFY_TOPIC, _CHAT_PRIVATE_TOPIC, *PUBLIC_TOPIC_INTROS})


def opening_cue(intro, request=None):
    """A delivered question can be a referent. A neutral welcome is not a topic.

    The exact spoken welcome is separately recorded by the owned PCM terminal.
    Do not put an acknowledgement into a subject slot or infer an answer to it.
    """
    return intro if intro in _CHAT_INVITATIONS and "?" in intro else None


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
        if lines in (CHAT_YOUNG, CHAT_OPEN):
            # The genuine welcome/onboarding may already have greeted this
            # visit. Do not start a second greeting just because six is new.
            greeted = memory.greeting_exchanged
            lines = tuple(line for line in lines if line.startswith("Привет!") != greeted) or lines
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
