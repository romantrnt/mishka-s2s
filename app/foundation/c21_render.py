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


def _adjective_ending(plain: str) -> bool:
    """Accept only dictionary forms. A homographic adverb keeps its г."""
    if len(plain) < 5 or not plain.endswith(("ого", "его")):
        return False
    from .spoken_numbers import _known_tags
    tags = _known_tags(plain)
    return (any(tag.POS in {"ADJF", "PRTF"} and tag.case in {"gent", "accs"}
                for tag in tags)
            and all(tag.POS in {"ADJF", "PRTF", "NOUN"} for tag in tags))


# The legacy split makes a drone in isolation. Simply joining it reduces
# the first vowel to "а" on this voice. Keep both vowels full with a short
# rising contour. Only match an exact, already marked opening interjection
# (also before a connected sentence), not a name, quotation mid-story or
# arbitrary spelling. This is private to the acoustic copy.
_SURPRISE = re.compile(r'^([\s«„“"(\[]*)([Оо])-г\+о[!?.,…]+(?=$|[\s»“”")\]])')


def _solo_contour(text: str) -> str:
    text = _SURPRISE.sub(r"\1+\2г+о?", text, count=1)
    # On isolated short vowel-ending confirmations/acknowledgements, C21's
    # exclamation contour adds a rising/question-like glide or stretched drone
    # ("Точно!" -> "Точно?", "Отлично!"/"Хорошо!" -> 1.76 s stretch). Keep
    # joyful praise ("Молодец!", "Получилось!", "Здорово!", "Правильно!",
    # "Привет!") and multi-sentence turns untouched.
    # Treat a complete quoted one-word confirmation as isolated too;
    # never change quoted dialogue embedded in a longer story or question.
    pairs = {"«": "»", "“": "”", "„": "“", chr(34): chr(34), chr(39): chr(39)}
    quoted = len(text) > 2 and pairs.get(text[0]) == text[-1]
    core = text[1:-1] if quoted else text
    if re.fullmatch(
        r"(?:Аг\+?а|Д\+?а|Ой|Алл\+?о|Ур\+?а|"
        r"Т\+?очно|В\+?ерно|Отл\+?ично|Хорош\+?о|Кон\+?е[чш]но|Л\+?адно|Пон\+?ятно)!",
        core,
        re.I,
    ):
        return text[:-2] + "." + text[-1] if quoted else text[:-1] + "."
    return text


def c21_spelling(text: str) -> str:
    """A final C21-only spelling and opening intonation pass.

    Work on an already stressed copy. Never add bytes, rewrite source text
    or change a reused audio clip.
    """
    text = _solo_contour(text)
    def word(match):
        token = match[0]
        plain = token.lower().replace("+", "")
        if plain == "сегодня" or plain.startswith("сегодняшн"):
            first = token.lower().index("г")
            token = token[:first] + ("В" if token[first].isupper() else "в") + token[first+1:]
            if plain != "сегодняшнего":
                return token
        elif plain not in _GENITIVE and not _adjective_ending(plain):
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


def soften_lead_in(pcm):
    """Dampen the fixed, airy C21 pickup, never shorten or shift a job.

    Only inspect the first already-buffered 350 ms. This continuation has
    the same narrow-band onset before both consonants and vowels. Require
    the measured rising envelope, negative correlation at 0.25 ms, a dip
    before 110 ms and a much louder onset. A generic breath is not enough.
    """
    import numpy as np

    if len(pcm) < 70 * _BIN:
        return False
    x = np.asarray(pcm[:70 * _BIN], dtype=np.float32)
    bins = x.reshape(-1, _BIN)
    if (np.max(np.abs(bins[26:])) < .30 or np.max(np.abs(bins[:20])) > .23
            or np.mean(bins[21] ** 2) > .00065):
        return False
    # Envelope at generator gain (before the 4.5 dB playback reduction).
    power = (bins[2:12].reshape(5, -1) ** 2).mean(axis=1)
    target = (-35, -34.5, -32.25, -33.5, -29.5)
    if not np.all(np.abs(10 * np.log10(power + 1e-15) - target) <= 3.25):
        return False
    a, b = x[288:2976], x[300:2988]
    energy = float(np.sqrt((a @ a) * (b @ b)))
    if not energy or not -.72 < float(a @ b) / energy < -.45:
        return False
    # The envelope and aggregate correlation can still match with a short
    # consonant superimposed on the pickup. Inspect each 5 ms window in the
    # portion we would attenuate. Unless it remains locally narrow-band,
    # preserve the original: an uncertain pickup is not authority to denoise
    # a real stop, fricative or breath. No filter on the rest of the speech.
    window = np.hanning(_BIN)
    spectra = np.abs(np.fft.rfft(bins[:21] * window, axis=1)) ** 2
    spectra[:, 1:-1] *= 2
    carrier = int(np.argmax(spectra.sum(axis=0)))
    outside = np.abs(np.arange(spectra.shape[1]) - carrier) > 2
    residual_power = spectra[:, outside].sum(axis=1) / (_BIN * (window @ window))
    if np.any(residual_power > 1e-7):  # -70 dBFS in any local window
        return False

    # Reduce the noise by 18 dB. Reach unity before any plosive or vowel.
    # Keep every sample position and frame boundary; the stream handles declicking.
    import array
    front = x[:21 * _BIN].copy()
    front[:18 * _BIN] *= .125
    front[18 * _BIN:] *= np.linspace(.125, 1., 3 * _BIN, dtype=np.float32)
    pcm[:len(front)] = array.array("f", front.tobytes())
    return True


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
    def last_cluster(indices):
        first = int(indices[-1])
        end = first + 1
        for i in reversed(indices[:-1]):
            if first - i > 4:
                break
            first = int(i)
        return first, end

    first, end = last_cluster(active)
    # A second, barely audible decoder residue can hide the preceding
    # bump. Skip just one detached cluster of at most 50 ms below -55 dBFS.
    # Keep the original length, spectrum, silence and guard requirements
    # for the bump itself. Never skip a syllable or a long release.
    if end - first <= 10 and np.max(power[first:end]) < 10 ** -5.5:
        earlier = active[active < first]
        if not len(earlier):
            return False
        first, end = last_cluster(earlier)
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
