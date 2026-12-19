"""Canonical audio handoff with real ingress/word rules and synthetic ports."""
import asyncio

import pytest

from app.foundation import word_game as rules
from app.foundation.s2s import EnergyVADAdapter, STTResult
from test_word_game_rules import start
from test_game_audio_reminder_race import SILENCE


@pytest.mark.asyncio
@pytest.mark.parametrize('split_upload', [False, True])
@pytest.mark.parametrize('history, suggestion, reply, lemma', [
    (('кот', 'тигр'), 'Абрикос', 'Самолёт', 'самолет'),
    (('кот', 'тигр', 'река', 'акула', 'арбуз', 'зубр'), 'Аист', 'Теплотрассы', 'теплотрасса'),
])
async def test_early_reply_after_category_rotation_preserves_all_pcm_and_commits_exactly_one_word_turn(
        split_upload, history, suggestion, reply, lemma):
    h, render = await start()
    sid = h.state.session_id
    previous = rules.WordState(history, 'р')
    context = h.app._bounded_dialogue_context(sid, game_id='word_game')
    context._word_state = previous
    started, release = asyncio.Event(), asyncio.Event()
    captured, calls = [], []

    class Playback:
        active_token = 0
        async def play(self, audio):
            calls.append(audio)
            if len(calls) == 1:
                started.set()
                await release.wait()
        async def stop(self):
            pass

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            captured.append(audio)
            return STTResult(reply, .99, 1.)

    h.app.bounded_s2s.playback = Playback()
    h.app.s2s_audio.vad = EnergyVADAdapter()
    h.app.s2s_audio.recognizer = Recognizer()
    old = asyncio.create_task(h.send('SpeechReceived', text='рыба'))
    try:
        await asyncio.wait_for(started.wait(), 2)
        async with asyncio.timeout(2):
            while context._word_state.pending is None:
                await asyncio.sleep(0)
        assert suggestion in render.texts[0] and not old.done()
        speech = (.23,) * (512 * 12)
        h.seq += 1
        if split_upload:
            onset = await asyncio.wait_for(h.app.receive_audio_async(sid, speech, h.seq), 3)
            assert not onset['barge_in'] and onset['reason'] == 'collecting'
            h.seq += 1
            result = await asyncio.wait_for(h.app.receive_audio_async(sid, SILENCE, h.seq), 3)
        else:
            result = await asyncio.wait_for(h.app.receive_audio_async(sid, speech + SILENCE, h.seq), 3)
            assert not result['barge_in']
        assert old.done() or old.cancelling(), result['reason']
        await asyncio.gather(old, return_exceptions=True)
        assert result['reason'] == 'word_game_turn_finished'
        assert len(captured) == 1 and captured[0].samples == speech + SILENCE
        current = h.app.conversation_contexts[sid]
        assert current.turns == h.state.game_engine_state.round == 1
        assert current._word_state.used.count(lemma) == 1
        assert current._word_state.used.count(suggestion.lower()) == 1
        assert current._word_state.pending is None
        assert sum(e['event'] == 'barge_in' for e in h.app.bounded_s2s.metrics.events) == 0
    finally:
        release.set()
        await asyncio.gather(old, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
async def test_owned_word_prompt_can_yield_to_one_answer_and_late_completion_is_stale():
    from test_immersive_game_runtime import GameRuntime
    h = GameRuntime('6-7')
    try:
        await h.start(5)
        old = dict(h.app._active_audio[h.state.session_id])
        await h.send('AudioStarted', {**old, 'response_id': old['content_id']})
        assert h.state.audio_status == 'playing' and h.state.game_audio_stage == 'prompt'
        class Recognizer:
            async def transcribe(self, audio, cancelled):
                return STTResult('Тигр', .99, 1.)
        h.app.s2s_audio.vad = EnergyVADAdapter()
        h.app.s2s_audio.recognizer = Recognizer()
        h.sequence += 1
        reply = await h.app.receive_audio_async(h.state.session_id, (.23,) * 6144 + SILENCE, h.sequence)
        assert reply['reason'] == 'word_game_turn_finished' and not reply['barge_in']
        assert h.state.game_engine_state.round == 1
        context = h.app.conversation_contexts[h.state.session_id]
        assert context._word_state.used[:2] == ('кот', 'тигр') and context.turns == 1
        before = (h.state.mode, h.state.state_version, h.state.game_engine_state)
        await h.send('AudioCompleted', {**old, 'response_id': old['content_id']})
        assert before == (h.state.mode, h.state.state_version, h.state.game_engine_state)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_bear_dialogue_vad_onset_does_not_barge_in_during_thinking_but_interrupts_playback():
    from app.foundation.domain import Event
    from test_lighting_scenario_wire import Harness

    h = Harness()
    sid = h.sid
    h.state.mode = 'bear_dialogue'
    llm_entered, llm_release = asyncio.Event(), asyncio.Event()
    playback_entered, playback_release = asyncio.Event(), asyncio.Event()
    played_chunks = []

    class ThinkingModel:
        async def stream(self, messages, request_id, cancelled):
            llm_entered.set()
            await llm_release.wait()
            yield '<say>У кота четыре мягкие лапы.</say>'

    class ControlledPlayback:
        active_token = 0
        async def play(self, audio):
            played_chunks.append(audio)
            playback_entered.set()
            await playback_release.wait()
        async def stop(self):
            pass

    h.app.bounded_s2s.llm = ThinkingModel()
    h.app.bounded_s2s.playback = ControlledPlayback()
    h.app.s2s_audio.vad = EnergyVADAdapter()
    h.app.s2s_audio.recognizer = type('R', (), {
        'transcribe': staticmethod(lambda audio, cancelled: asyncio.sleep(0, result=STTResult('', 0.0, 1.0, True)))
    })()

    h.sequence += 1
    turn_task = asyncio.create_task(h.app.receive_async(
        Event('SpeechReceived', sid, h.sequence, h.clock, 'audit', {}, str(h.sequence), h.clock),
        'Расскажи про котов',
    ))
    try:
        await asyncio.wait_for(llm_entered.wait(), 2)
        assert h.app.bounded_s2s.is_active(sid)
        assert not h.app.bounded_s2s.is_speaking(sid)

        # Noise onset while LLM is still thinking must NOT trigger barge_in or cancel the turn.
        h.sequence += 1
        speech = (.23,) * (512 * 12)
        thinking_onset = await asyncio.wait_for(h.app.receive_audio_async(sid, speech, h.sequence), 2)
        assert not thinking_onset['barge_in']
        assert sum(e['event'] == 'barge_in' for e in h.app.bounded_s2s.metrics.events) == 0

        # Finish silent noise chunk (empty STT) and let LLM produce playback.
        h.sequence += 1
        await asyncio.wait_for(h.app.receive_audio_async(sid, SILENCE, h.sequence), 2)
        llm_release.set()
        await asyncio.wait_for(playback_entered.wait(), 2)
        assert h.app.bounded_s2s.is_speaking(sid)

        # Speech onset once playback HAS started MUST trigger barge_in and restore listening lighting.
        h.sequence += 1
        playback_onset = await asyncio.wait_for(h.app.receive_audio_async(sid, speech, h.sequence), 2)
        assert playback_onset['barge_in']
        assert sum(e['event'] == 'barge_in' for e in h.app.bounded_s2s.metrics.events) == 1
        assert h.app.runtime_status.get('dialogue_lighting_phase') == 'listening'
    finally:
        llm_release.set()
        playback_release.set()
        await asyncio.gather(turn_task, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('word, confidence, hold', [
    ('Кот', .99, False), ('Лиса', .99, False), ('Тигр', .05, False), ('Тигр', .99, True),
])
async def test_unqualified_early_word_cannot_claim_the_question(word, confidence, hold):
    from test_immersive_game_runtime import GameRuntime
    h = GameRuntime('6-7')
    try:
        await h.start(5)
        sid = h.state.session_id
        old = dict(h.app._active_audio[sid])
        await h.send('AudioStarted', {**old, 'response_id': old['content_id']})
        if hold:
            await h.send('ButtonPressed', {'button_id': 7})
            assert h.state.game_engine_state.seven_exit_phase == 'pending'

        class Recognizer:
            async def transcribe(self, audio, cancelled):
                return STTResult(word, confidence, 1.)

        h.app.s2s_audio.vad = EnergyVADAdapter()
        h.app.s2s_audio.recognizer = Recognizer()
        h.sequence += 1
        await h.app.receive_audio_async(sid, (.23,) * 6144 + SILENCE, h.sequence)
        assert h.state.game_engine_state.round == 0
        assert h.state.playback_lease == old['playback_lease']
    finally:
        await h.close()
