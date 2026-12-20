"""Playback-only corrections for the Russian C21 continuation voice.

Keep the model, prompt, speaker, stress, generation settings, digital gain and
text seen by safety, history and the screen independent of this last step.
"""
from __future__ import annotations

import re

# An open-ended -ого/-его replacement would corrupt много, строго, доро́го,
# proper names and interjections. Here the grammatical class is unambiguous.
_GENITIVE = frozenset("""
его него кого никого некого чего ничего нечего
моего твоего своего нашего вашего этого того всего всякого одного другого
самого такого какого которого каждого никакого некоторого любого
чьего ничьего отчего оттого
первого второго третьего четвертого четвёртого пятого шестого седьмого
восьмого девятого десятого одиннадцатого двенадцатого тринадцатого
четырнадцатого пятнадцатого шестнадцатого семнадцатого восемнадцатого
девятнадцатого двадцатого тридцатого сорокового сотого тысячного
""".split())
_WORD = re.compile(r"(?<![\w+])(?:\+?[а-яё])+(?![\w+])", re.IGNORECASE)


def c21_spelling(text: str) -> str:
    """Write [в] only where C21 literally pronounces orthographic г.

    Stress has already been resolved. A one-letter edit also preserves all
    original offsets, accent marks, punctuation and provider size limits.
    """
    def word(match):
        token = match[0]
        plain = token.lower().replace("+", "")
        if plain == "сегодня" or plain.startswith("сегодняшн"):
            first = token.lower().index("г")
            token = token[:first] + ("В" if token[first].isupper() else "в") + token[first+1:]
            if plain != "сегодняшнего":
                return token
        elif plain not in _GENITIVE:
            return token
        index = token.lower().rindex("г")
        return token[:index] + ("В" if token[index].isupper() else "в") + token[index+1:]

    return _WORD.sub(word, text)


RATE = 48_000
# A 160 ms decoder increment leaves 80 or 240 ms after the normal 400/320 ms
# blocks. Reserve 240 ms to see the whole terminal event. Do not delay onset.
GUARD = RATE * 240 // 1000
_BIN = RATE // 200  # 5 ms


def applies(config):
    return (config.get("route") == "shtorm_ru"
            and config.get("conditioning_mode") == "continuation_only"
            and config.get("sample_rate") == RATE)


def clean_terminal(pcm, previous=()):
    """Mute only an isolated, low, terminal bump after a digital noise floor.

    The 48 kHz decoder occasionally appends a 30–80 ms low-pitched thump
    *after* speech and near-digital silence. Inspect at most the last 400 ms.
    Never remove samples, change the leading edge, or classify an interior
    pause. A preceding frame provides evidence only and cannot be modified.
    """
    import numpy as np

    take = min(len(pcm), RATE * 400 // 1000)
    if not take or (not len(previous) and len(pcm) < RATE // 2):
        return False
    extra_context = min(len(previous), RATE * 400 // 1000 - take)
    prefix = np.asarray(previous[len(previous) - extra_context:], dtype=np.float32)
    source = np.asarray(pcm[-take:], dtype=np.float32)
    tail = np.concatenate((prefix, source)) if len(prefix) else source
    extra = len(tail) % _BIN
    if len(tail) < 21 * _BIN:
        return False
    blocks = tail[extra:].reshape(-1, _BIN)
    power = np.mean(blocks * blocks, axis=1)
    active = np.flatnonzero(power > 1e-6)  # −60 dBFS, before the approved gain
    if not len(active):
        return False
    # Join the low-energy parts of the same sound. The last isolated event
    # must be extremely short and begin after >= 100 ms of genuine silence.
    first = int(active[-1])
    end = first + 1
    for i in reversed(active[:-1]):
        if first - i > 4:
            break
        first = int(i)
    if first < 21 or end - first > 18 or len(power) - end > 42:
        return False
    if np.any(power[first-21:first-1] > 1e-7):
        return False
    start = extra + first * _BIN
    finish = extra + end * _BIN
    if start < len(prefix) or len(tail) - start > GUARD - _BIN:
        return False
    fragment = tail[start:finish]
    if end - first <= 2:
        # Only an end-of-buffer discontinuity, never a stop consonant
        # followed by a release or a short audible word.
        if end != len(power) or first < 31 or np.any(power[first-31:first-1] > 1e-7):
            return False
    else:
        spectrum = abs(np.fft.rfft(fragment * np.hanning(len(fragment)))) ** 2
        hz = np.fft.rfftfreq(len(fragment), 1 / RATE)
        peak = hz[np.argmax(spectrum)]
        if (not (80 <= peak <= 155) or spectrum[hz < 250].sum() < .9 * spectrum.sum()
                or np.max(power[first:end]) < .0004):
            return False
    # Both boundaries are on the noise floor. Preserve the sample count
    # so cue, cancellation and playback-receipt timing remain exact.
    begin = len(pcm) - take + start - len(prefix)
    for index in range(max(0, begin - _BIN), len(pcm)):
        pcm[index] = 0.0
    return True
