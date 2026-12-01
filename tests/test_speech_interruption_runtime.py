"""Canonical audio handoff with real ingress/word rules and synthetic ports."""
import asyncio

import pytest

from app.foundation import word_game as rules
from app.foundation.s2s import EnergyVADAdapter, STTResult
from test_word_game_rules import start
from test_game_audio_reminder_race import SILENCE


@pytest.mark.asyncio
@pytest.mark.parametrize('split_upload', [False, True])
async def test_early_reply_after_aist_preserves_all_pcm_and_commits_exactly_one_word_turn(split_upload):
    h, render = await start()
    sid = h.state.session_id
    previous = rules.WordState(('кот', 'тигр', 'акула'), 'р')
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
            return STTResult('Теплотрассы', .99, 1.)

    h.app.bounded_s2s.playback = Playback()
    h.app.s2s_audio.vad = EnergyVADAdapter()
    h.app.s2s_audio.recognizer = Recognizer()
    old = asyncio.create_task(h.send('SpeechReceived', text='рыба'))
    try:
        await asyncio.wait_for(started.wait(), 2)
        async with asyncio.timeout(2):
            while context._word_state.pending is None:
                await asyncio.sleep(0)
        assert 'Аист' in render.texts[0] and not old.done()
        speech = (.23,) * (512 * 12)
        h.seq += 1
        if split_upload:
            onset = await asyncio.wait_for(h.app.receive_audio_async(sid, speech, h.seq), 3)
            assert onset['barge_in'] and onset['reason'] == 'collecting'
            h.seq += 1
            result = await asyncio.wait_for(h.app.receive_audio_async(sid, SILENCE, h.seq), 3)
        else:
            result = await asyncio.wait_for(h.app.receive_audio_async(sid, speech + SILENCE, h.seq), 3)
            assert result['barge_in']
        await asyncio.gather(old, return_exceptions=True)
        assert result['reason'] == 'word_game_turn_finished'
        assert len(captured) == 1 and captured[0].samples == speech + SILENCE
        current = h.app.conversation_contexts[sid]
        assert current.turns == h.state.game_engine_state.round == 1
        assert current._word_state.used.count('теплотрасса') == 1
        assert current._word_state.used.count('аист') == 1
        assert current._word_state.pending is None
        assert sum(e['event'] == 'barge_in' for e in h.app.bounded_s2s.metrics.events) == 1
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
                return STTResult('Кот', .99, 1.)
        h.app.s2s_audio.vad = EnergyVADAdapter()
        h.app.s2s_audio.recognizer = Recognizer()
        h.sequence += 1
        reply = await h.app.receive_audio_async(h.state.session_id, (.23,) * 6144 + SILENCE, h.sequence)
        assert reply['reason'] == 'word_game_turn_finished' and reply['barge_in']
        assert h.state.game_engine_state.round == 1
        context = h.app.conversation_contexts[h.state.session_id]
        assert context._word_state.used.count('кот') == 1 and context.turns == 1
        before = (h.state.mode, h.state.state_version, h.state.game_engine_state)
        await h.send('AudioCompleted', {**old, 'response_id': old['content_id']})
        assert before == (h.state.mode, h.state.state_version, h.state.game_engine_state)
    finally:
        await h.close()
