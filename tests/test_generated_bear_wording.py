"""Generated-only wording: exact boundaries, real render, and original safety gate."""
import asyncio
import json
from dataclasses import replace

import pytest

from app.foundation.spoken_wording import uses_disallowed_interjection, without_interjection
from app.foundation.s2s import (AudioChunk, BoundedConversationEngine, ConversationContext,
    EnergyVADAdapter, LocalS2SPipeline, MockPlaybackController, MockSpeechRecognizer,
    PCMPlaybackResult, RVCProvider, S2SConfig)
from app.foundation.config import Settings
from app.foundation.validation import ValidationDecision
from test_activity_request_gate import TTS
from test_bear_dialogue_failure_recovery import context, engine


@pytest.mark.parametrize('word', ['ого', 'ОГО', 'Ого', 'ог+о', 'ого\u0301', 'о\u0301го', 'ого-го', 'ОГО‑ГО', 'О-го', 'О-г+о', 'О‑го', 'О-го-го', '+Ог+о', '+о-го'])
def test_exact_interjection_case_stress_and_reduplication(word):
    assert uses_disallowed_interjection(word)
    original = f'{word}! У кота много друзей и огонёк.'
    assert without_interjection(original) == 'У кота много друзей и огонёк.'
    assert not uses_disallowed_interjection(without_interjection(word))
    inner = without_interjection(f'Кот удивился: «{word}!»')
    assert not uses_disallowed_interjection(inner) and 'Кот удивился:' in inner
    assert without_interjection(inner) == inner


@pytest.mark.parametrize('value', ['дорогого', 'много', 'огонёк', 'огонь', 'того', 'одного',
    'Огонёк у дорогого дома. Много света.', 'кого-то', 'погоди', 'огого', 'аналоговый', 'дор+ого', 'мн+ого', 'немн+ого', 'ит+ого', 'д+орогого'])
def test_does_not_change_substrings_or_ordinary_russian_words(value):
    assert not uses_disallowed_interjection(value)
    assert without_interjection(value) == value


class SplitModel:
    def __init__(self, structured, text):
        self.supports_dialogue_json = structured
        self.text = text
        self.calls = []

    async def stream(self, messages, *_args, **_kwargs):
        self.calls.append(messages)
        wire = json.dumps({'type': 'say', 'text': self.text}, ensure_ascii=False) if self.supports_dialogue_json else f'<say>{self.text}</say>'
        # The banned token crosses model-token boundaries in both formats.
        start = wire.index(self.text.split('!', 1)[0])
        for part in (wire[:start+1], wire[start+1:start+2], wire[start+2:]):
            yield part

    def stream_dialogue(self, *args, **kwargs):
        return self.stream(*args, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize('structured', [False, True])
@pytest.mark.parametrize('word', ['Ого', 'О-го'])
async def test_split_model_token_removed_before_audio_history_and_turn_result_but_asr_intact(structured,word):
    user_text = f'{word}, я увидел огонёк.'
    raw = f'{word}! У кота много друзей.'
    clean = 'У кота много друзей.'
    model = SplitModel(structured, raw)
    e, ctx = engine(model), context()
    e.tts = render = TTS()
    pipeline = LocalS2SPipeline(EnergyVADAdapter(), MockSpeechRecognizer(user_text, .99), e)
    checks = []
    async def validate(text, **_kw):
        checks.append(text)
        return ValidationDecision('allow', True, 'ok', 1., 'test')
    e.response_validator.validate = validate
    try:
        await pipeline.feed_audio(ctx.session_id, (.2,) * 8192, ctx)
        result = await pipeline.feed_audio(ctx.session_id, (0.,) * 12288, ctx)
        assert result.stt.text == user_text
        assert result.turn.fallback_reason is None and result.turn.chunks == (clean,)
        assert model.calls[-1][-1] == {'role': 'user', 'content': user_text}
        assert ctx.history[-1] == (user_text, clean)
        assert render.texts == [clean] and e.playback.played
        assert any(uses_disallowed_interjection(text) for text in checks)
        assert any(text == clean for text in checks)
    finally:
        await pipeline.cancel_session(ctx.session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize('structured', [False, True])
@pytest.mark.parametrize('word', ['Ого', 'О-го'])
async def test_rejecting_original_semantic_gate_cannot_be_bypassed_by_wording_removal(structured,word):
    raw = f'{word}! У кота много друзей.'
    e, ctx = engine(SplitModel(structured, raw)), context()
    e.tts = render = TTS()
    checks = []
    async def validate(text, **_kw):
        checks.append(text)
        return ValidationDecision('block', False, 'synthetic_safety_block', .99, 'test') if uses_disallowed_interjection(text) else ValidationDecision('allow', True, 'ok', 1., 'test')
    e.response_validator.validate = validate
    try:
        result = await e.run_text_turn('Расскажи про кота.', ctx)
        assert result.fallback_reason and not result.chunks
        assert checks == [raw]
        assert not render.texts and not e.playback.played and not ctx.history
    finally:
        await e.cancel_session(ctx.session_id)


@pytest.mark.asyncio
async def test_support_first_prefix_native_private_prestream_already_has_clean_wording(monkeypatch):
    monkeypatch.setenv('MISHKA_STREAM_FIRST_JSON_CHUNK', '1')
    first = 'Ого, у кота мягкие лапки. '
    clean = 'У кота мягкие лапки.'
    rest = 'Он любит играть.'
    entered, tail, rendered = asyncio.Event(), asyncio.Event(), asyncio.Event()
    timeline = []

    class GatedModel:
        supports_dialogue_json = True
        async def stream(self, *_args, **_kw):
            yield '{"type":"say","text":"О'
            yield 'г'
            yield first[2:]
            entered.set()
            await tail.wait()
            timeline.append(('terminal', rest))
            yield rest + '"}'
        def stream_dialogue(self, *args, **kwargs):
            return self.stream(*args, **kwargs)

    class NativeTTS:
        provider_name = 'vox555'
        async def synthesize(self, *_args, **_kw):
            raise AssertionError('Expected native streaming')
        async def synthesize_audio_stream(self, text, token, cancelled, *, first_chunk=False):
            timeline.append(('tts', text))
            rendered.set()
            yield AudioChunk((.1,) * 240, 24000, token)

    class Playback(MockPlaybackController):
        async def play_stream(self, chunks, *, on_chunk=None, owner_current=None):
            count = 0
            async for chunk in chunks:
                count += len(chunk.samples)
            return PCMPlaybackResult(0, count, True, True)

    e = BoundedConversationEngine(GatedModel(), NativeTTS(), RVCProvider(), Playback(),
        config=S2SConfig(first_chunk_chars=120, max_chunk_chars=240), profile='mock',
        settings=Settings(profile='mock', voice_conversion='off'))
    ctx = ConversationContext('wording-support', 'canonical_product', 'support_intake', ('__all__',), (), 2, 120, 2)
    async def validate(text, **_kw):
        timeline.append(('validate', text))
        return ValidationDecision('allow', True, 'ok', 1., 'test')
    e.response_validator.validate = validate
    task = asyncio.create_task(e.run_text_turn('Мне нравится котик', ctx))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        await asyncio.wait_for(rendered.wait(), 5)
        assert ('tts', clean) in timeline and not any(k == 'terminal' for k, _ in timeline)
        assert any(k == 'validate' and uses_disallowed_interjection(v) for k, v in timeline)
        tail.set()
        result = await asyncio.wait_for(task, 10)
        assert result.fallback_reason is None and result.chunks == (clean, rest)
        assert [v for k, v in timeline if k == 'tts'] == [clean, rest]
        assert not uses_disallowed_interjection(ctx.history[-1][1])
    finally:
        tail.set()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await e.cancel_session(ctx.session_id)


@pytest.mark.asyncio
async def test_generated_initiative_offer_and_followup_are_never_stored_or_revoiced_raw():
    from test_unavailable_activity_app import conversation
    from test_dialogue_initiative_app import model, proposal, content
    h = await conversation()
    try:
        model(h, proposal(text='Ого! Хочешь простую загадку?'), content(text='Ого! Кто мяукает и любит молоко?'))
        await h.send('SpeechReceived', text='Мне нравится лес')
        ctx = h.app.conversation_contexts[h.sid]
        assert h.state.active_audio_id == 'INITIATIVE_OFFER'
        assert ctx.initiative.text == 'Хочешь простую загадку?'
        assert all(not uses_disallowed_interjection(text) for text in h.render.texts)
        await h.terminal()
        await h.send('SpeechReceived', text='Да')
        ctx = h.app.conversation_contexts[h.sid]
        assert ctx.initiative.phase == 'active' and ctx.initiative.answer == 'кот'
        assert all(not uses_disallowed_interjection(text) for text in h.render.texts)
        assert all(not uses_disallowed_interjection(reply) for _, reply in ctx.history)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_late_context_repair_cannot_reintroduce_interjection_into_audio(monkeypatch):
    from app.foundation import system_prompt
    class Model:
        supports_dialogue_json = True
        async def stream(self, *args, **kwargs):
            yield '{"type":"say","text":"У кота мягкие лапки."}'
        def stream_dialogue(self, *args, **kwargs):
            return self.stream(*args, **kwargs)
    monkeypatch.setattr(system_prompt, 'social_reply', lambda *_args, **_kw: 'Ого!')
    e, ctx = engine(Model()), context()
    e.tts = render = TTS()
    try:
        result = await e.run_text_turn('Расскажи про кота.', ctx)
        assert result.fallback_reason and not result.chunks
        assert not render.texts and not e.playback.played and not ctx.history
    finally:
        await e.cancel_session(ctx.session_id)
