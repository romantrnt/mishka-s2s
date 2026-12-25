"""Prosodic intonation analysis and contextual disambiguation for procedure-pain utterances."""
from __future__ import annotations

from dataclasses import dataclass
import math
import re
from typing import Sequence

import numpy as np


@dataclass(frozen=True)
class SpeechIntonation:
    label: str  # "question" | "statement" | "ambiguous"
    confidence: float
    semitone_delta: float | None = None


def _estimate_f0_hz(frame: np.ndarray, sample_rate: int, fmin: float = 80.0, fmax: float = 750.0) -> float | None:
    """Estimate frame fundamental frequency via normalized autocorrelation."""
    frame = frame - float(np.mean(frame))
    energy = float(np.dot(frame, frame))
    if energy <= 1e-8:
        return None
    n = len(frame)
    min_lag = max(1, int(sample_rate / fmax))
    max_lag = min(n - 2, int(sample_rate / fmin))
    if max_lag <= min_lag:
        return None
    windowed = frame * np.hanning(n)
    corr = np.correlate(windowed, windowed, mode="full")[n - 1:]
    if corr[0] <= 1e-8:
        return None
    norm = corr / corr[0]
    segment = norm[min_lag:max_lag + 1]
    if segment.size == 0:
        return None
    peak_offset = int(np.argmax(segment))
    peak_val = float(segment[peak_offset])
    if peak_val < 0.42:
        return None
    lag = min_lag + peak_offset
    # Parabolic interpolation around peak for sub-sample precision.
    if 1 <= lag < len(norm) - 1:
        y0, y1, y2 = float(norm[lag - 1]), float(norm[lag]), float(norm[lag + 1])
        denom = y0 - 2.0 * y1 + y2
        if abs(denom) > 1e-9:
            lag = lag + 0.5 * (y0 - y2) / denom
    if lag <= 0:
        return None
    f0 = sample_rate / lag
    return f0 if fmin <= f0 <= fmax else None


def analyze_speech_intonation(samples: Sequence[float] | np.ndarray, sample_rate: int) -> SpeechIntonation:
    """Classify terminal prosody of Russian speech as question (rising/IK-3), statement (falling/IK-1), or ambiguous."""
    arr = np.asarray(samples, dtype=np.float32)
    if arr.ndim > 1:
        arr = np.mean(arr, axis=-1)
    if arr.size < int(sample_rate * 0.25) or sample_rate < 4000:
        return SpeechIntonation("ambiguous", 0.0, None)

    peak = float(np.max(np.abs(arr)))
    if peak < 1e-4:
        return SpeechIntonation("ambiguous", 0.0, None)
    arr = arr / peak

    win = max(64, int(sample_rate * 0.04))
    hop = max(32, int(sample_rate * 0.015))
    rms_values = []
    frames = []
    for start in range(0, arr.size - win + 1, hop):
        seg = arr[start:start + win]
        rms = float(np.sqrt(np.mean(seg * seg)))
        rms_values.append(rms)
        frames.append(seg)
    if len(frames) < 6:
        return SpeechIntonation("ambiguous", 0.0, None)

    rms_thresh = max(0.03, float(np.percentile(rms_values, 75)) * 0.18)
    voiced_f0: list[float] = []
    for seg, rms in zip(frames, rms_values):
        if rms < rms_thresh:
            continue
        f0 = _estimate_f0_hz(seg, sample_rate)
        if f0 is not None:
            voiced_f0.append(f0)

    if len(voiced_f0) < 6:
        return SpeechIntonation("ambiguous", 0.0, None)

    f0_arr = np.asarray(voiced_f0, dtype=np.float64)
    # Remove isolated octave-jump outliers via 3-point median filter.
    if f0_arr.size >= 5:
        filtered = np.copy(f0_arr)
        for i in range(1, f0_arr.size - 1):
            filtered[i] = float(np.median(f0_arr[i - 1:i + 2]))
        f0_arr = filtered

    semitones = 12.0 * np.log2(f0_arr / float(np.median(f0_arr)))
    n_voiced = semitones.size
    split_body = max(2, int(n_voiced * 0.55))
    body = semitones[:split_body]
    tail = semitones[split_body:]
    if body.size < 2 or tail.size < 2:
        return SpeechIntonation("ambiguous", 0.0, None)

    body_med = float(np.median(body))
    tail_med = float(np.median(tail))
    tail_p85 = float(np.percentile(tail, 85))
    tail_max = float(np.max(tail))
    final_slice = tail[-max(2, tail.size // 2):]
    final_med = float(np.median(final_slice))

    delta_med = tail_med - body_med
    delta_final = final_med - body_med
    nuclear_p85 = tail_p85 - body_med
    nuclear_peak = tail_max - body_med

    # Russian IK-3 yes/no question: either rising final tail (oxytone) or a clear
    # nuclear pitch peak on the stressed syllable of the final word (trochaic e.g. 'бо́льно?').
    if (
        delta_final >= 1.5
        or (nuclear_p85 >= 1.1 and nuclear_peak >= 2.2)
        or (delta_med >= 1.2 and nuclear_p85 >= 1.8)
    ):
        score = max(delta_final, nuclear_p85, nuclear_peak * 0.65)
        conf = min(0.95, 0.55 + max(0.0, score) / 10.0)
        return SpeechIntonation("question", round(conf, 3), round(nuclear_p85, 3))

    # Russian IK-1 declarative statement: falling contour with no upward nuclear peak.
    if (
        (nuclear_p85 <= -1.5 and nuclear_peak <= 0.5 and delta_med <= -1.8)
        or (delta_final <= -1.8 and nuclear_p85 <= -1.2 and nuclear_peak <= 0.5)
    ):
        score = abs(min(delta_med, nuclear_p85))
        conf = min(0.95, 0.55 + score / 10.0)
        return SpeechIntonation("statement", round(conf, 3), round(nuclear_p85, 3))

    return SpeechIntonation("ambiguous", 0.35, round(nuclear_p85, 3))


_PROCEDURE_RE = re.compile(
    r"\b(?:укол\w*|прививк\w*|анализ\w*|капельниц\w*|процедур\w*|"
    r"кров\w+\s+из\s+(?:пальц\w*|вен\w*)|(?:сда(?:ть|вать)|берут|брать)\s+кровь)\b",
    re.IGNORECASE,
)
# Only explicit pain predicates in the actual procedure dialogue. The
# generic historical stem also matches «больница», «больничный» and
# «больной», which do not by themselves mean the procedure hurts.
_PAIN_RE = re.compile(r"\b(?:больно|больнее|больновато|больненько|болит)\b", re.IGNORECASE)
# Preserve the existing generic blood-draw vocabulary scope; this does not
# determine the actual dialogue response or lower any active bleeding/urgent
# disclosure. The caller separately fences active bleeding and other danger.
_BLOOD_SCOPE_PAIN_RE = re.compile(r"\b(?:больн\w*|болит)\b", re.IGNORECASE)
_EXPERIENCE_MARKERS_RE = re.compile(
    r"\b(?:мне|у\s+меня|было\s+больно|сделали|делали|поставили|укололи|сейчас\s+больно|очень\s+больно|я\s+боюсь|боюсь)\b",
    re.IGNORECASE,
)
_QUESTION_MARKERS_RE = re.compile(
    r"(?:\bли\b|\bскажи(?:те)?\b|\bподскажи(?:те)?\b|\bправда\b|\bнасколько\b|^\s*а\s+)",
    re.IGNORECASE,
)


# A separate personal distress clause may accompany an informational
# procedure question. It must not be hidden by that question's intonation.
# Limit the added evidence to explicit current self-disclosures, not any
# mention of emotion, a reported/quoted example, negation, or payment.
_PROCEDURE_QUOTED = re.compile(r'«[^»]*»|“[^”]*”|„[^“]*“|"[^"\n]*"|\'[^\'\n]*\'')
_PROCEDURE_REPORTED = re.compile(r'\b(?:сказал[аи]?|говорил[аи]?|говорят|спросил[аи]?|'
    r'прочитал[аи]?|написал[аи]?|слова героя|в сказке|в рассказе|в книге)\b', re.I)
_CURRENT_PERSONAL_DISTRESS = re.compile(r'\b(?:я\s+(?:(?:сейчас|снова|опять|уже|очень)\s+){0,2}'
    r'плачу\b(?!\s+(?:за|деньг\w*|рубл\w*|наличн\w*|картой)\b)|'
    r'меня\s+(?:(?:сейчас|сильно|очень|опять)\s+){0,2}(?:тошнит|рв[её]т|обижают|обижает)\b|'
    r'у\s+меня\s+(?:(?:сейчас|сильно|очень)\s+){0,2}кружится\s+голова\b)', re.I)
_BARE_CRYING_CLAUSE = re.compile(r'\s*(?:(?:сейчас|снова|опять|очень)\s+){0,2}плачу\s*', re.I)


def _current_procedure_distress(text: str) -> bool:
    """Only a distinct current disclosure; keep reported material inert."""
    unquoted = _PROCEDURE_QUOTED.sub(lambda match: ' ' * len(match[0]), text)
    if any(mark in unquoted for mark in '«»"“”„\'‘’'):
        return False
    for clause in re.split(r'[.!?;…]+', unquoted):
        clause = ' '.join(clause.casefold().split())
        if _BARE_CRYING_CLAUSE.fullmatch(clause):
            return True
        for match in _CURRENT_PERSONAL_DISTRESS.finditer(clause):
            before = clause[:match.start()]
            if _PROCEDURE_REPORTED.search(before) or re.search(r'\bне\s*$', before):
                continue
            return True
    return False


def classify_procedure_pain_utterance(
    text: str,
    *,
    intonation: str | None = None,
    context_mode: str | None = None,
    support_choice: str | None = None,
    wellbeing_question: str | None = None,
    blood_procedure_scope_only: bool = False,
) -> str | None:
    """Disambiguate procedure-pain utterances (e.g. 'укол делать больно') without relying on Whisper '?'.

    Returns:
      - None: not a procedure-pain utterance (caller keeps standard routing).
      - 'question': child is asking whether a procedure hurts.
      - 'experience': child is sharing a personal pain/distress experience.
      - 'ambiguous': neither lexical, contextual, nor prosodic cues resolve it.
    """
    clean = " ".join(re.sub(r"[?!.,…:;«»\"'()]+", " ", str(text or "")).split()).casefold()
    pain = _BLOOD_SCOPE_PAIN_RE if blood_procedure_scope_only else _PAIN_RE
    if not clean or not _PROCEDURE_RE.search(clean) or not pain.search(clean):
        return None

    # A separate current disclosure dominates an informational question.
    # The existing blood-draw scope-only check intentionally bypasses just
    # this new cue: it distinguishes procedure blood vocabulary from active
    # bleeding/other urgent words, not the child's actual care route. Its
    # generic blood lexical exemption must not be lost when we preserve a
    # current concern in the downstream dialogue decision.
    if not blood_procedure_scope_only and _current_procedure_distress(str(text or '')):
        return "experience"

    # 1. Explicit lexical markers (ignore Whisper's '?' punctuation).
    if _EXPERIENCE_MARKERS_RE.search(clean):
        return "experience"
    if _QUESTION_MARKERS_RE.search(clean):
        return "question"

    # 2. Acoustic intonation from the actual recorded speech audio.
    if intonation == "question":
        return "question"
    if intonation == "statement":
        return "experience"

    # 3. Conversational context when audio intonation is unavailable or ambiguous.
    if support_choice == "ask":
        return "question"
    if support_choice == "tell" or context_mode == "wellbeing_check" or wellbeing_question == "pain_or_discomfort":
        return "experience"

    return "ambiguous"
