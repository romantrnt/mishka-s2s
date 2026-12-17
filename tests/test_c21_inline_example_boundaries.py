"""Real Shtorm IPC text and voice queues with a synthetic provider peer."""
import asyncio
import json

import pytest

from app.foundation import russian_stress as rs
from app.foundation.config import Settings
from app.foundation.spoken_numbers import sentence_matches
from app.foundation.s2s import (
    BoundedConversationEngine, ConversationContext, RVCProvider, S2SConfig,
    SentenceChunker, prepare_provider_tts_text,
)
from app.foundation.validation import ValidationDecision
from app.foundation.voice_pipeline import normalize_text, prepare_shtorm_text
from test_json_first_chunk_streaming import _FakeProvider
from test_russian_stress_streaming_ipc import Sink, endpoint


EXAMPLES = [
    ("Давай возьмём муку напр. для пирога.", "мук+у"),
    ("Тут есть мука напр. для яблочного пирога.", "мук+а"),
    ("Белки есть напр. в яйцах.", "Белк+и"),
    ("Белки прячутся напр. в дупле.", "Б+елки"),
    ("Рядом замок напр. с башней.", "з+амок"),
    ("На двери висит замок напр. с длинным ключом.", "зам+ок"),
    ("На полу лежат кружки напр. для чая.", "кр+ужки"),
    ("Здесь есть кружки напр. по рисованию.", "кружк+и"),
    ("На столе атлас напр. с картами.", "+атлас"),
    ("Мы ещё ждём напр. у двери.", "ещё ждём"),
]


async def _worker_lanes(endpoint, monkeypatch, text, *, blocked=False):
    provider, observed = endpoint
    assert provider.provider_name == "shtorm_ru" and provider._shares_local_gpu
    payload = json.dumps({"type": "say", "text": text}, ensure_ascii=False)
    # Model tokens arrive before, at, and inside a same-line preposition.
    if "напр. " in payload:
        i = payload.index("напр. ") + len("напр. ")
        tokens = [payload[:i], payload[i:i + 1], payload[i + 1:]]
    else:
        tokens = [payload]
    result = []
    for pre in (False, True):
        monkeypatch.setenv("MISHKA_STREAM_FIRST_JSON_CHUNK", "1")
        monkeypatch.setenv("MISHKA_PARALLEL_GPU_PRE_STREAM", "1" if pre else "0")
        start = len(observed())
        played = []

        class CountSink(Sink):
            async def play_stream(self, chunks, *, on_chunk=None, owner_current=None):
                async def observe(index, audio):
                    played.append(len(audio.samples))
                    if on_chunk:
                        value = on_chunk(index, audio)
                        if asyncio.iscoroutine(value):
                            await value
                return await super().play_stream(chunks, on_chunk=observe, owner_current=owner_current)

        engine = BoundedConversationEngine(
            _FakeProvider(tokens), provider, RVCProvider(), CountSink(),
            config=S2SConfig(first_chunk_chars=128, max_chunk_chars=160),
            profile="mock", settings=Settings(profile="mock", voice_conversion="off"),
        )
        gates = []

        async def gate(candidate, **kwargs):
            if pre:
                for _ in range(160):
                    if len(observed()) > start:
                        break
                    await asyncio.sleep(.005)
            assert not played
            gates.append((candidate, len(observed()) - start))
            return ValidationDecision("block" if blocked else "allow", not blocked,
                                      "test", 1.0, "test")

        monkeypatch.setattr(engine.response_validator, "validate", gate)
        context = ConversationContext("qa", "canonical_product", "bear_dialogue",
                                      ("__all__",), (), 7, 120, 2)
        turn = await engine.run_text_turn("Давай поговорим.", context)
        result.append((turn, observed()[start:], gates, played))
    return result


@pytest.mark.asyncio
@pytest.mark.parametrize("text,stress", EXAMPLES, ids=[f"example-{i}" for i in range(len(EXAMPLES))])
async def test_inline_example_keeps_relative_stress_and_words_at_owned_worker(endpoint, monkeypatch, text, stress):
    provider, observed = endpoint
    try:
        pcm = await provider.synthesize(text, 72, lambda: False)
        assert pcm.samples and observed()[0][0] == "synthesize"
        direct = observed()[0][1]
        assert stress in direct and "например " in direct
        lanes = await _worker_lanes(endpoint, monkeypatch, text)
        for pre, (turn, wire, gates, played) in enumerate(lanes):
            assert not turn.fallback_reason and played
            assert gates == [(text, pre)]  # No normalized/synthetic text into validation.
            assert wire == [["synthesize_stream", direct]]
    finally:
        await provider.close()


@pytest.mark.asyncio
async def test_inline_example_does_not_write_private_pcm_on_semantic_block(endpoint, monkeypatch):
    provider, _ = endpoint
    text = EXAMPLES[0][0]
    try:
        for pre, (turn, wire, gates, played) in enumerate(
                await _worker_lanes(endpoint, monkeypatch, text, blocked=True)):
            assert turn.fallback_reason and not played
            assert gates == [(text, pre)]
            # Optional preconnection may render bounded private frames; no play.
            assert len(wire) == pre
    finally:
        await provider.close()


@pytest.mark.parametrize("pattern,terminal", [
    ("Напр. Дома темно.", "Напр."),
    ("Напр. утром темно.", "Напр."),
    ("Напр. для-пирога.", "Напр."),
    ("Напр. набережная пуста.", "Напр."),
    ("Напр. на\nполке.", "Напр."),
    ("Напр. в.", "Напр."),
    ("Напр. в", "Напр."),
    ("Напр. в — далеко.", "Напр."),
    ("Напр. в: далеко.", "Напр."),
    ("Напр.\nдля пирога.", "Напр."),
    ("Напр.\r\nдля пирога.", "Напр."),
    ("Напр... Для пирога.", "Напр..."),
    ("Мы дома. На улице светло.", "Мы дома."),
    ("На ул. Лесной сегодня играют дети.", "На ул."),  # Unchanged address residual.
    ("Напр.", "Напр."),  # At EOF, not in streaming lookahead.
])
def test_unproven_example_or_actual_terminal_is_not_joined(pattern, terminal):
    boundaries = sentence_matches(pattern, final=True)
    assert boundaries and boundaries[0][0] == terminal


@pytest.mark.parametrize("tail", ["", " ", " д", " дл", " для", " для ", "\tв", " с"])
def test_example_never_speaks_trailing_partial_preposition_as_a_new_sentence(tail):
    raw = "Мы взяли муку напр." + tail
    chunker = SentenceChunker(min_sentences=1, max_sentences=1)
    assert not chunker.feed(raw)
    assert not sentence_matches(raw)


@pytest.mark.parametrize("preposition", ["для", "в", "по", "с", "у"])
def test_later_complete_phrase_is_one_exact_input(preposition):
    prefix = "Мы увидели это напр. "
    suffix = preposition + " дупла."
    chunker = SentenceChunker(min_sentences=1, max_sentences=1)
    assert chunker.feed(prefix) == []
    assert chunker.feed(suffix[:1]) == []
    assert chunker.feed(suffix[1:]) == [prefix + suffix]
    assert not chunker.flush()


@pytest.mark.parametrize("text,marks", [
    ("Поля, привет! По́ля глянула на поля́.", ("П+оля", "пол+я")),
    ("Мы моем руки в моем доме.", ("м+оем руки", "моём доме")),
    ("Он берёт красный берет.", ("берёт", "бер+ет")),
    ("Сегодня я протер глаза и жду твоего друга.", ("протёр", "глаз+а", "твоего")),
    ("У нас ещё будет 2 игрушки.", ("ещё", "две игрушки")),
    ("Приём 17 декабря 2026 г. в 14:05.", ("года", "четырнадцать ноль пять")),
    ("На двери замок, а дальше виден замок с башней.", ("зам+ок", "з+амок")),
])
def test_speech_only_normalization_controls_are_unchanged_and_idempotent(monkeypatch, text, marks):
    monkeypatch.setattr(rs, "_get_ruaccent", lambda: None)
    once = prepare_shtorm_text(text)
    assert all(mark in once for mark in marks)
    assert once == prepare_shtorm_text(once)
    assert "+ё" not in once and "\u0301" not in once
    vox = prepare_provider_tts_text("vox555", text)
    assert "+" not in vox and normalize_text(text) in vox
    assert prepare_provider_tts_text("silero", text) == text
