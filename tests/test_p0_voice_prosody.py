"""Regressions for P0.3: C21 solo confirmation contour, short-opener chunk merging, and homograph stress."""
from __future__ import annotations

import pytest

from app.foundation.c21_render import c21_spelling
from app.foundation.s2s import SentenceChunker
from app.foundation.voice_pipeline import prepare_shtorm_text


@pytest.mark.parametrize(
    "source,expected",
    [
        ("Т+очно!", "Т+очно."),
        ("Точно!", "Точно."),
        ("В+ерно!", "В+ерно."),
        ("Отл+ично!", "Отл+ично."),
        ("Хорош+о!", "Хорош+о."),
        ("Кон+ечно!", "Кон+ечно."),
        ("Кон+ешно!", "Кон+ешно."),
        ("Л+адно!", "Л+адно."),
        ("Пон+ятно!", "Пон+ятно."),
    ],
)
def test_p03_solo_confirmations_avoid_c21_rising_question_or_stretched_exclamation_glide(source, expected):
    assert c21_spelling(source) == expected
    # Strictly idempotent if passed twice.
    assert c21_spelling(c21_spelling(source)) == expected


@pytest.mark.parametrize(
    "raw_text",
    ["Точно!", "Верно!", "Отлично!", "Хорошо!", "Конечно!", "Ладно!", "Понятно!"],
)
def test_p03_prepare_shtorm_then_c21_spelling_flattens_solo_confirmations(raw_text):
    spoken = c21_spelling(prepare_shtorm_text(raw_text))
    assert spoken.endswith("."), f"expected period after prepare_shtorm_text + c21_spelling for {raw_text!r}, got {spoken!r}"


@pytest.mark.parametrize(
    "preserved",
    [
        "Т+очно?",
        "Молод+ец!",
        "Получ+илось!",
        "Зд+орово!",
        "Пр+авильно!",
        "Прив+ет!",
        "Т+очно! Кот, теп+ерь твоё сл+ово на б+укву тэ.",
        "Зд+орово! Что теб+е понр+авилось?",
    ],
)
def test_p03_questions_joyful_praise_and_multi_sentence_turns_preserve_natural_contour(preserved):
    assert c21_spelling(preserved) == preserved


def test_p03_sentence_chunker_merges_short_opening_exclamations_with_next_sentence():
    chunker = SentenceChunker(240, 120, min_sentences=1, max_sentences=1, merge_short_opener=True)
    # Streaming word-game turn: "Точно!" must NOT split away from "Кот, теперь твоё слово на букву Т."
    out = []
    for tok in ("Точно! ", "Кот, теперь ", "твоё слово на букву Т."):
        out.extend(chunker.feed(tok))
    out.extend(chunker.flush())
    assert out == ["Точно! Кот, теперь твоё слово на букву Т."]

    # Streaming dialogue turn: "Здорово!" merges with following question into one natural breath.
    chunker2 = SentenceChunker(240, 120, min_sentences=1, max_sentences=1, merge_short_opener=True)
    out2 = []
    for tok in ("Здорово! ", "Что тебе понравилось? ", "Расскажи подробнее."):
        out2.extend(chunker2.feed(tok))
    out2.extend(chunker2.flush())
    assert out2 == ["Здорово! Что тебе понравилось?", "Расскажи подробнее."]

    # Standalone 1-word turn still flushes cleanly.
    chunker3 = SentenceChunker(240, 120, min_sentences=1, max_sentences=1, merge_short_opener=True)
    out3 = chunker3.feed("Точно!") + chunker3.flush()
    assert out3 == ["Точно!"]

    # Genuine question opener does NOT stall waiting for a second sentence.
    chunker4 = SentenceChunker(240, 120, min_sentences=1, max_sentences=1, merge_short_opener=True)
    assert chunker4.feed("Точно? ") == ["Точно?"]


def test_p03_odd_one_out_beret_homograph_marks_hat_while_verb_stays_beryot():
    assert "бер+ет" in prepare_shtorm_text("Красный: берет.")
    assert "бер+ет" in prepare_shtorm_text("Два: берет.")
    assert "бер+ет" in prepare_shtorm_text("На голове синий берет.")
    assert "берёт" in prepare_shtorm_text("Папа берет трубку.")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "node_id,first,remainder,expected",
    [
        ("bear_dialogue", "Точно! ", "У кота мягкие лапки.", ("Точно! У кота мягкие лапки.",)),
        ("bear_dialogue", "У кота мягкие лапки! ", "Он любит играть.", ("У кота мягкие лапки!", "Он любит играть.")),
        ("bear_dialogue", "Точно? ", "У кота мягкие лапки.", ("Точно?", "У кота мягкие лапки.")),
        ("support_intake", "Точно! ", "У кота мягкие лапки.", ("Точно!", "У кота мягкие лапки.")),
    ],
)
async def test_live_native_dispatch_respects_atomic_bear_gate_and_nonatomic_support_prefix(
    monkeypatch, node_id, first, remainder, expected
):
    """Gate the *model tokens*, then inspect real engine render dispatch, not GPU audio.

    The ordinary bear path must inspect the full bounded reply before any
    speech. Support's non-atomic JSON path is allowed to deliver its already
    closed prefix; do not make that timely prefix wait on the opener merger.
    """
    import asyncio
    from app.foundation.config import Settings
    from app.foundation.s2s import (
        AudioChunk, BoundedConversationEngine, ConversationContext,
        MockPlaybackController, PCMPlaybackResult, RVCProvider, S2SConfig,
    )
    from app.foundation.validation import ValidationDecision

    monkeypatch.setenv("MISHKA_STREAM_FIRST_JSON_CHUNK", "1")
    first_yielded, release_tail, render_started = (asyncio.Event() for _ in range(3))
    timeline = []

    class GatedProvider:
        supports_dialogue_json = True

        async def stream(self, messages, request_id, cancelled, **kwargs):
            timeline.append(("llm_prefix", first))
            yield '{"type":"say","text":"' + first
            # Give the consumer a chance to process the first prefix, before
            # declaring that the model is stalled at this controlled gate.
            for _ in range(10):
                await asyncio.sleep(0)
            first_yielded.set()
            await release_tail.wait()
            assert not cancelled()
            timeline.append(("llm_terminal", remainder))
            yield remainder + '"}'

        def stream_dialogue(self, *args, **kwargs):
            return self.stream(*args, **kwargs)

    class InstrumentedNativeTTS:
        provider_name = "vox555"

        async def synthesize(self, text, token, cancelled):
            raise AssertionError("Native streaming should be used")

        async def synthesize_audio_stream(self, text, token, cancelled, *, first_chunk=False):
            timeline.append(("render_invoked", text))
            render_started.set()
            # Fake 10 ms PCM only: invocation ordering is the assertion, not
            # synthesis latency, acoustic quality or physical audibility.
            yield AudioChunk((0.1,) * 240, 24000, token)

    class InstrumentedPlayback(MockPlaybackController):
        async def play_stream(self, chunk_aiter, *, on_chunk=None, owner_current=None):
            count = 0
            async for chunk in chunk_aiter:
                timeline.append(("synthetic_pcm", len(chunk.samples)))
                count += len(chunk.samples)
            return PCMPlaybackResult(0, count, True, True)

    engine = BoundedConversationEngine(
        GatedProvider(), InstrumentedNativeTTS(), RVCProvider(),
        InstrumentedPlayback(), config=S2SConfig(first_chunk_chars=120, max_chunk_chars=240),
        profile="mock", settings=Settings(profile="mock", voice_conversion="off"),
    )

    async def allow_validation(text, **kwargs):
        return ValidationDecision("allow", True, "ok", 1.0, "test")

    monkeypatch.setattr(engine.response_validator, "validate", allow_validation)
    context = ConversationContext("s1", "canonical_product", node_id, ("__all__",), (), 2, 120, 2)
    turn = asyncio.create_task(engine.run_text_turn("Мне нравится котик", context))
    try:
        # Timeouts are deadlock guards only. The test compares event order,
        # not wall-clock rendering/synthesis performance.
        await asyncio.wait_for(first_yielded.wait(), timeout=5)
        if node_id == "bear_dialogue":
            assert not render_started.is_set(), timeline
        else:
            await asyncio.wait_for(render_started.wait(), timeout=5)
            assert all(kind != "llm_terminal" for kind, _ in timeline), timeline
        release_tail.set()
        result = await asyncio.wait_for(turn, timeout=10)
        assert result.fallback_reason is None
        assert result.chunks == expected
        renders = [value for kind, value in timeline if kind == "render_invoked"]
        assert tuple(renders) == expected
        kinds = [kind for kind, _ in timeline]
        if node_id == "bear_dialogue":
            assert kinds.index("llm_terminal") < kinds.index("render_invoked")
        else:
            assert kinds.index("render_invoked") < kinds.index("llm_terminal")
    finally:
        release_tail.set()
        if not turn.done():
            turn.cancel()
            await asyncio.gather(turn, return_exceptions=True)
