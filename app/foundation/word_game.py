"""Authored word-game rules. Child words live only in the owned RAM context."""
from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from itertools import zip_longest
import re
import random


# Public vocabulary for Mishka's own turns, not a dictionary of allowed child nouns.
ANIMALS = tuple("акула аист антилопа бобёр барсук белка верблюд волк воробей гусь голубь горилла дельфин дятел енот ехидна ёж жираф жаба заяц зебра индюк кабан кот кит конь корова коза лиса лев лось лягушка медведь мышь морж носорог обезьяна олень осёл панда петух попугай рысь рак рыба собака слон сова тигр тюлень утка улитка филин хомяк цапля черепаха шмель щука эму ягуар ящерица".split())
ANIMALS += tuple("бабочка бегемот бурундук гепард горностай динозавр кенгуру коала котёнок котик кошка кошечка крокодил кролик кузнечик курица лошадь муравей оса паук пингвин пони поросёнок пчела свинья собачка сорока страус стрекоза суслик тарантул тритон утёнок хамелеон цыплёнок чайка щенок ястреб".split())
FOOD = tuple("абрикос апельсин арбуз банан булка вишня груша дыня йогурт каша капуста картофель малина молоко морковь огурец персик помидор рис суп сыр хлеб яблоко ягода".split())
FOOD += tuple("блин брокколи варенье виноград горох гречка изюм клубника конфета кукуруза лапша лимон макароны масло мёд мороженое овсянка орех печенье пирог рыба свёкла сметана сосиска творог тыква фасоль яйцо ананас".split())
OBJECTS = tuple("автобус барабан велосипед дом дверь ель ёлка жук замок игрушка игла карандаш лампа лодка мяч небо окно облако поезд робот самолёт телефон фонарь цветок цирк чашка шар шапка щётка экран эскимо юла якорь".split())
OBJECTS += tuple("альбом автомобиль насос нитка ножницы носок нота радуга ракета ручка рюкзак юбка".split())
CHAIN_WORDS = (*ANIMALS, *FOOD, *OBJECTS)
WORDS = tuple(word for group in zip_longest(ANIMALS, FOOD, OBJECTS) for word in group if word)
# Familiar Mishka replies for the youngest age band. The full public
# noun bank remains valid for children; this only ranks Mishka's own words.
YOUNG_PUBLIC_WORDS = frozenset("акула белка волк гусь заяц коза корова кот кит лиса лев медведь мышь олень панда рысь рыба собака слон сова тигр утка хомяк ёж бабочка бегемот динозавр кошка курица лошадь пингвин паук поросёнок пчела щенок апельсин арбуз банан вишня груша дыня каша молоко огурец персик рис суп сыр хлеб яблоко ягода блин клубника конфета лимон масло мёд мороженое орех печенье пирог тыква автобус барабан велосипед дом дверь ёлка жук замок игрушка карандаш лампа лодка мяч небо окно облако поезд робот самолёт телефон фонарь цветок чашка шар шапка щётка юла нитка носок радуга ракета ручка рюкзак юбка".split())
MAX_SEEN_WORDS = 24
_FILLER = frozenset("я моё мое это называю назову выбираю скажу пусть будет тогда например".split())
OPENING_WORD = "кот"
# Both first prompts explicitly identify Mishka’s word and the child’s turn.
# Put the rule reminder before the cue so a child can answer immediately.
OPENING_CUE = f"Моё слово — {OPENING_WORD}. Теперь твоё слово на букву Т."
INTRO_WORD_RULES = "Играем в слова на последнюю букву. Не повторяем слова."
INTRO_CHAIN_RULES = "Называем обычные слова на последнюю букву, без имён и повторов. В конце пропускаем мягкий знак, твёрдый знак и ы."
INTRO_WORDS = f"{INTRO_WORD_RULES} {OPENING_CUE}"
INTRO_CHAIN = f"{INTRO_CHAIN_RULES} {OPENING_CUE}"
CONTINUE_WORDS = "Продолжаем: назови слово на последнюю букву моего слова."


# Only authored, familiar concrete nouns, each with several familiar continuations.
# The RAM-only bag contains Mishka's opening nouns, never the child's words.
OPENERS = ("кот", "лиса", "слон", "дом", "шар", "сыр", "стол", "сок", "кит", "банан", "мяч", "нос")


def choose_opening(seed, recent=()):
    recent = tuple(word for word in recent if word in OPENERS)
    remaining = [word for word in OPENERS if word not in recent]
    if not remaining:
        remaining = [word for word in OPENERS if word != recent[-1]]
        recent = ()
    word = random.Random(seed).choice(remaining)
    return word, (*recent, word)


def opening_cue(word):
    return f"Моё слово — {word}. Теперь твоё слово на букву {next_letter(word).upper()}."


def opening_parts(band, word=OPENING_WORD):
    """Authored rule and final turn cue, with space for a known exit rule."""
    return (INTRO_CHAIN_RULES if band in {"5-7", "6-7"} else INTRO_WORD_RULES, opening_cue(word))


def introduction(band, *, opening=True, word=OPENING_WORD):
    if not opening:
        return CONTINUE_WORDS
    return " ".join(opening_parts(band, word))


def spelling(word):
    return word.casefold().replace("ё", "е")


def next_letter(word):
    return next((letter for letter in reversed(spelling(word)) if letter not in "ьъы"), "")


@lru_cache(maxsize=1)
def _morphology():
    try:
        import pymorphy3
        return pymorphy3.MorphAnalyzer()
    except (ImportError, OSError):
        return None


def noun(text, band):
    """No guessed ASR corrections, names, negated alternatives or unknown words."""
    morph = _morphology()
    if morph is None:
        return None, "unavailable"
    if len(text) > 160 or re.search(r"[^А-Яа-яЁё\s,:.!?…—-]", text):
        return None, "uncertain"
    tokens = re.findall(r"[а-яё]+", text.casefold())
    if not tokens or len(tokens) > 8 or any(token in {"не", "нет", "или"} for token in tokens):
        return None, "uncertain"
    answer = " ".join(tokens)
    answer = re.sub(r"^(?:(?:ну|а|ладно|хорошо|ээ+|эм+|мм+) )+", "", answer)
    answer = re.sub(r"^(?:мишка )(?:(?:ну|а|ладно|хорошо|ээ+|эм+|мм+) )*", "", answer)
    answer = re.sub(r"^(?:(?:я )?(?:хочу (?:назвать|сказать)|говорю|скажу|называю|назову|выбираю)|давай|может быть|может) ", "", answer)
    answer = re.sub(r"^(?:(?:это )?(?:слово )?на (?:букву )?[а-яё] )+", "", answer)
    tokens = answer.split()
    tokens = [token for token in tokens if token not in _FILLER and not re.fullmatch(r"ээ+|эм+|мм+", token)]
    # A leading «слово» introduces an answer; a lone or final one is a real noun.
    if len(tokens) > 1 and tokens[0] == "слово":
        tokens = tokens[1:]
    if len(tokens) != 1:
        return None, "uncertain"
    original = morph.parse(tokens[0])
    parses = [parse for parse in original if parse.is_known and parse.tag.POS == "NOUN"
              and not any(tag in parse.tag for tag in ("Name", "Surn", "Patr", "Geox", "Orgn", "Abbr"))]
    lemmas = {}
    for parse in parses:
        key = spelling(parse.normal_form)
        if key not in lemmas or parse.normal_form == tokens[0]:
            lemmas[key] = parse.normal_form
    familiar = {key: value for key, value in lemmas.items() if key in {spelling(word) for word in WORDS}}
    initial = {}
    for parse in parses:
        key = spelling(parse.normal_form)
        if key == spelling(tokens[0]) and (key not in initial or parse.normal_form == tokens[0]):
            initial[key] = parse.normal_form
    # Keep personal given names / patronymics ('Роза', 'Лилия', 'Маша') rejected
    # unless explicitly in WORDS, while allowing ordinary common nouns ('орёл',
    # 'лист', 'сковорода', 'мороз', 'панама', 'мак') that only have secondary
    # Surn/Geox/Orgn dictionary homographs.
    initial_personal = any(parse.is_known and spelling(parse.normal_form) == spelling(tokens[0])
                           and any(tag in parse.tag for tag in ("Name", "Patr"))
                           for parse in original)
    if len(familiar) == 1:
        # A public common-noun definition resolves dictionary name/lemma homographs.
        lemmas = familiar
    elif len(initial) == 1 and not initial_personal:
        # A spoken initial form outranks unrelated declined entries and secondary
        # Surn/Geox/Orgn homographs: ложка/ложок, орёл/Орёл, лист/Лист.
        lemmas = initial
    elif any(parse.is_known and any(tag in parse.tag for tag in ("Name", "Surn", "Patr", "Geox", "Orgn"))
             and (spelling(parse.normal_form) in lemmas or spelling(parse.normal_form) == spelling(tokens[0]))
             for parse in original):
        return None, "uncertain"
    if len(lemmas) != 1:
        return None, "uncertain"
    return next(iter(lemmas.values())), None


@dataclass(frozen=True)
class WordState:
    used: tuple[str, ...] = field(default=(), repr=False)
    required: str = ""
    pending: WordState | None = field(default=None, repr=False)


def opening_state(word=OPENING_WORD):
    return WordState((spelling(word),), next_letter(word))


def available_reply(letter, used, band):
    """Can an offered child example be followed by an authored noun?"""
    return any(spelling(candidate).startswith(letter) and spelling(candidate) not in used
               and noun(candidate, band)[1] is None for candidate in WORDS)


@dataclass(frozen=True)
class WordTurn:
    text: str
    state: WordState
    accepted: bool = False
    hint_level: int = 0


def play(text, state, band, *, final=False, return_to_dialogue=False, hint_level=0):
    from .word_game_hints import hint_for, hint_level as bounded_level, local_hint_request
    hint_level = bounded_level(hint_level)
    def assist(reason=None):
        hint, level = hint_for(state, band, hint_level, reason=reason)
        return WordTurn(hint, state, hint_level=level)
    if local_hint_request(text):
        return assist()
    word, error = noun(text, band)
    if error == "unavailable":
        return WordTurn("Не могу проверить слово, для выхода удерживай стрелочку.", state, hint_level=hint_level)
    if error:
        return assist('uncertain')
    key = spelling(word)
    if state.pending is not None:
        # PCM delivery cannot prove the word was heard. Accept a continuation
        # from the proposed word, or a correction under the previous rule.
        pending = state.pending
        state = (pending if key not in pending.used and key.startswith(pending.required)
                 else WordState(state.used, state.required))
    if key in state.used:
        return assist('repeat')
    if state.required and not key.startswith(state.required):
        return assist('letter')
    used = (*state.used, key)
    if final:
        ending = "Спасибо, мы вернулись к разговору." if return_to_dialogue else "Спасибо за игру, теперь можно выбрать другое занятие."
        return WordTurn(ending, WordState(used, state.required), True)
    letter = next_letter(word)
    groups = (ANIMALS, FOOD, OBJECTS)
    # Existing chain pairs rotate categories; rejected answers/hints cannot advance them.
    offset = len(state.used) // 2 % len(groups)
    groups = groups[offset:] + groups[:offset]
    # Vary Mishka's replies between rounds while retaining the category
    # rotation. A retry/replay asks the same question; it never consumes RNG.
    opening = state.used[0] if state.used else ""
    salt = OPENERS.index(opening) if opening in OPENERS else 0
    rng = random.Random(37 * salt + len(state.used))
    def legal_answers():
        for group in groups:
            candidates = [candidate for candidate in group if spelling(candidate) not in used
                          and spelling(candidate).startswith(letter)]
            if salt:
                rng.shuffle(candidates)
                if band == '1-3':
                    # Familiar concrete nouns are the first choice; rarer
                    # dictionary nouns are fallback, not an earlier difficulty.
                    candidates.sort(key=lambda word: (word not in YOUNG_PUBLIC_WORDS,
                                                      next_letter(word) not in 'абвгджзиклмнопрстухчшя'))
            for candidate in candidates:
                if noun(candidate, band)[1] is None:
                    yield candidate
    answer = next(legal_answers(), None)
    if answer is None:
        # An authored vocabulary must not invent an answer to an uncovered letter.
        return WordTurn("Не нашёл подходящее слово, попробуй другое.", state, hint_level=hint_level)
    required = next_letter(answer)
    name = "Речной рак" if answer == "рак" else answer.capitalize()
    # The first successful move and ordinary fast exchanges state the new
    # word and the next letter without a repetitive approval ritual.
    # A periodic success can still earn warm praise. Rejected/uncertain
    # answers never enter this branch or advance the cadence.
    completed_turn = (len(used) + 1) // 2
    speak_praise = completed_turn % 3 == 0
    cue = f"Тебе на букву {required.upper()}." if band == "1-3" else f"Твоё слово на букву {required.upper()}."
    # The structured 1–3 speech contract permits only one sentence.
    response = f"{name}, тебе на букву {required.upper()}." if band == "1-3" else f"{name}. {cue}"
    if speak_praise:
        praises = ("Верно!", "Отлично!", "Хорошее слово!", "Получилось!", "Точно!")
        praise = praises[(salt + completed_turn // 3 - 1) % len(praises)]
        # Keep the optional praise and chain cue inside the youngest band's
        # 8-word limit; keep the clue a coherent acoustic unit at every age.
        if band == "1-3":
            response = f"{praise.rstrip('!')}, {name}, тебе на букву {required.upper()}."
        else:
            response = f"{praise} {name}, твоё слово на букву {required.upper()}."
    return WordTurn(response, WordState((*used, spelling(answer)), required), True)


class AuthoredWordTurn:
    """Feed rule output through the existing speech validators and owned PCM queue."""
    def __init__(self, text, structured):
        self.text, self.structured = text, structured

    async def stream(self, messages, request_id, cancelled):
        if cancelled():
            import asyncio
            raise asyncio.CancelledError
        if self.structured:
            import json
            yield json.dumps({"type": "say", "text": self.text}, ensure_ascii=False)
        else:
            yield f"<say>{self.text}</say>"
