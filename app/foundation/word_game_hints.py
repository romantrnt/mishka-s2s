"""Small authored clues; examples never become a child's played word."""
from __future__ import annotations

import re
from .word_game import CHAIN_WORDS, available_reply, next_letter, noun, spelling


def local_hint_request(text: str) -> bool:
    text = ' '.join(str(text).casefold().split()).strip(' .!?…')
    return re.fullmatch(
        r'(?:мишка[,!:]?\s+)?(?:помоги(?: мне)?|подскажи(?: мне)?|дай(?: мне)? подсказку|'
        r'нужна подсказка|(?:я )?не знаю(?: слово|,? что (?:сказать|назвать))?)(?:,? пожалуйста)?', text) is not None


def hint_level(value) -> int:
    return min(2, max(0, value)) if type(value) is int else 0


def example_for(state, band: str) -> str | None:
    # A partly emitted proposal can be continued without committing it as heard.
    current = state.pending or state
    used = set(state.used) | set(current.used)
    for word in CHAIN_WORDS:
        key = spelling(word)
        if key == 'рак' or key in used or (current.required and not key.startswith(current.required)):
            continue
        lemma, error = noun(word, band)
        if (error is None and spelling(lemma) == key
                and available_reply(next_letter(lemma), used | {key}, band)):
            return lemma
    return None


def hint_for(state, band: str, level: int = 0, *, reason: str | None = None) -> tuple[str, int]:
    level = hint_level(level)
    required = (state.pending or state).required
    if level:
        example = example_for(state, band)
        if example is None:
            text = 'Не нашёл примера; чтобы выйти, удерживай стрелочку.'
        elif required:
            text = (f'На {required.upper()}, например, {example}; чтобы выйти, удерживай стрелочку.' if level == 2
                    else f'Например, {example}, а теперь твоё слово на {required.upper()}.')
        else:
            text = (f'Например, {example}; чтобы выйти, удерживай стрелочку.' if level == 2
                    else f'Например, {example}, а теперь твоя очередь.')
    elif reason == 'repeat':
        text = (f'Это уже было, назови слово на букву {required.upper()}.' if required
                else 'Это уже было, вспомни другое знакомое слово.')
    elif required:
        letter = required.upper()
        text = f'Вспомни слово на букву {letter}.'
    elif reason == 'uncertain':
        text = 'Не понял слово. Назови его ещё раз.'
    else:
        text = 'Вспомни любое знакомое слово.'
    return text, min(2, level + 1)
