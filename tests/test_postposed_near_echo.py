"""Synthetic ASR and PCM through actual owned chat. No device or recording."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace
import json

import pytest

from app.foundation.s2s import AudioChunk, MockPlaybackController, PCMPlaybackResult, STTResult
from test_open_chat_floor_pcm import opened, recognize, speech, frames, completions, sync_sequence

pytestmark = pytest.mark.asyncio

ASK = 'Почему совы тихо летают?'
OUT = 'Погоди, Мишка. А почему у сов мягкие перья?'
DROP = 'Погоди Мишка а почему у сов перья'
DUCK = 'Погоди Мишка а почему у уток перья'
REPLY = 'Перья у птиц нужны для полёта и тепла.'


async def finish_expected_retirements(h):
    # A real Help transition cancels the ordinary narration's owned completion.
    # Wait for it without treating that expected cancellation as a test error.
    for _ in range(100):
        pending = tuple(h.app._audio_completions.get(h.sid, ()))
        if not pending:
            return
        results = await asyncio.gather(*pending, return_exceptions=True)
        for item in results:
            if isinstance(item, BaseException) and not isinstance(item, asyncio.CancelledError):
                raise item
        await asyncio.sleep(0)
    raise AssertionError('owned completions did not settle')


@asynccontextmanager
async def talking(*, authored=OUT, incoming=DROP):
    async with opened(output=False) as (h, stand):
        started, released, successor = asyncio.Event(), asyncio.Event(), asyncio.Event()
        requests = []

        class Model:
            supports_dialogue_json = True

            async def stream_dialogue(self, messages, request_id, cancelled, *, response_schema):
                requests.append(messages[-1]['content'])
                if len(requests) > 1:
                    successor.set()
                yield json.dumps({'type': 'say', 'text': authored if len(requests) == 1 else REPLY}, ensure_ascii=False)

        class TTS:
            provider_name = 'shtorm_ru'
            _shares_local_gpu = True

            async def synthesize_audio_stream(self, text, token, cancelled, first_chunk):
                yield AudioChunk((.1,) * 1600, 16000, token)

        class Sink(MockPlaybackController):
            async def play_stream(self, iterator, on_chunk=None):
                count, index = 0, 0
                async for part in iterator:
                    await on_chunk(index, part)
                    count += len(part.samples)
                    index += 1
                    if len(requests) == 1:
                        started.set()
                        await released.wait()
                return PCMPlaybackResult(0, count, True, True)

        engine = h.app.bounded_s2s
        engine.llm = Model()
        engine.tts = TTS()
        engine.playback = Sink()
        engine.allow_quick_replies = False
        engine.settings = replace(engine.settings, voice_conversion='off')
        calls, reasons = recognize(h, ASK, incoming)
        try:
            await speech(stand, 30)
            await frames(stand, 0., 25)
            await asyncio.wait_for(started.wait(), 3)
            assert requests == [ASK] and engine.is_speaking(h.sid)
            yield h, stand, engine, requests, calls, reasons, released, successor
        finally:
            released.set()
            await asyncio.wait_for(finish_expected_retirements(h), 4)


@pytest.mark.parametrize('timing', ['playing', 'terminal_after_admission'])
@pytest.mark.parametrize('label', ['reflected_audio', 'indistinguishable_deliberate_same_words'])
async def test_one_erased_terminal_modifier_is_ambiguous_during_same_overlap(timing, label):
    # These labels supply no input signal. Exact same PCM, confidence and text
    # must get the same conservative disposition; this cannot identify a child.
    async with talking() as (h, stand, engine, requests, calls, reasons, release, _):
        await speech(stand, 30, .25)
        if timing == 'terminal_after_admission':
            release.set()
            await asyncio.wait_for(completions(h), 4)
            assert not engine.is_speaking(h.sid)
        await frames(stand, 0., 25)
        for _ in range(100):
            if len(calls) == 2 and ('chat_overlap_ignored' in reasons or len(requests) > 1):
                break
            await asyncio.sleep(.005)
        assert len(calls) == 2 and requests == [ASK], reasons
        assert 'chat_overlap_ignored' in reasons and h.state.support_alert_kind is None
        if timing == 'playing':
            assert engine.is_speaking(h.sid)


@pytest.mark.parametrize('real', [DUCK, 'Погоди Мишка а почему у сов жёсткие перья',
                                    'Погоди Мишка а почему у сов перья и крылья'])
async def test_changed_subject_description_or_followup_addition_is_not_echo_vetoed(real):
    async with talking(incoming=real) as (h, stand, _, requests, calls, _, _, successor):
        await speech(stand, 30, .25)
        await frames(stand, 0., 25)
        await asyncio.wait_for(successor.wait(), 3)
        assert requests == [ASK, real] and len(calls) == 2
        assert h.state.support_alert_kind is None


async def test_fresh_same_shortened_words_after_finished_output_are_answered():
    async with talking() as (h, stand, engine, requests, calls, _, release, successor):
        release.set()
        await asyncio.wait_for(completions(h), 4)
        assert not engine.is_speaking(h.sid) and requests == [ASK]
        await speech(stand, 30, .25)
        await frames(stand, 0., 25)
        await asyncio.wait_for(successor.wait(), 3)
        assert requests == [ASK, DROP] and len(calls) == 2
        assert h.state.support_alert_kind is None


@pytest.mark.parametrize('retired_first', [False, True])
async def test_old_near_match_decoder_cannot_cross_handset_cycle_even_after_return(retired_first):
    async with talking() as (h, stand, _, requests, calls, reasons, release, successor):
        entered, done, returned = asyncio.Event(), asyncio.Event(), []
        native_jobs = []
        original = h.app.s2s_audio.recognizer.transcribe

        class Delayed:
            async def transcribe(self, chunk, cancelled):
                native_jobs.append(asyncio.current_task())
                entered.set()
                # Model a truly noncooperative native job, not just one
                # ignored cancellation. The test will await its real return.
                while not done.is_set():
                    try:
                        await done.wait()
                    except asyncio.CancelledError:
                        continue
                returned.append(cancelled())
                return await original(chunk, cancelled)

        h.app.s2s_audio.recognizer = Delayed()
        old = h.state
        off = on = None
        try:
            await speech(stand, 30, .25)
            await frames(stand, 0., 25)
            await asyncio.wait_for(entered.wait(), 3)
            sync_sequence(h, stand)
            off = asyncio.create_task(h.send('HandsetPlaced'))
            for _ in range(100):
                state = h.app.canonical_runtime.sessions.get(h.sid)
                if state is None or state.handset == 'down':
                    break
                await asyncio.sleep(.005)
            assert state is None or state.handset == 'down'
            if retired_first:
                # A genuinely settled hangup can remove both session records
                # before this test's next physical edge. The old native
                # provider deliberately remains blocked in either schedule.
                await asyncio.wait_for(asyncio.shield(off), 5)
                assert h.app.sessions.get(h.sid) is None
                assert h.app.canonical_runtime.sessions.get(h.sid) is None
            record = h.app.sessions.get(h.sid)
            state = h.app.canonical_runtime.sessions.get(h.sid)
            h.seq = max(h.seq, record.last_sequence if record else 0,
                        stand.device_sequence, stand.adapter._last_received_sequence,
                        *old.last_sequence_by_source.values(),
                        *(state.last_sequence_by_source.values() if state else ()))
            stand.device_sequence = stand.adapter._last_received_sequence = h.seq
            on = asyncio.create_task(h.send('HandsetLifted'))
            await asyncio.wait_for(asyncio.shield(on), 5)
            assert h.state is not old and h.state.handset == 'up'
            assert not done.is_set() and not returned
            assert not successor.is_set() and requests == [ASK]
        finally:
            done.set()
            release.set()
            await asyncio.wait_for(asyncio.gather(*(t for t in (off, on) if t is not None)), 5)
            assert len(native_jobs) == 1
            completed, _ = await asyncio.wait(set(native_jobs), timeout=4)
            assert native_jobs[0] in completed, 'retired native provider did not return'
            await asyncio.wait_for(completions(h), 4)
        assert returned == [True] and len(calls) == 2
        assert not successor.is_set() and requests == [ASK]
        assert h.state is not old and h.state.handset == 'up' and h.state.support_alert_kind is None


@pytest.mark.parametrize('urgent', ['Мне трудно дышать', 'Мне нужна помощь'])
async def test_independent_safety_stays_ahead_of_any_echo_comparison(urgent):
    async with talking(incoming=urgent) as (h, stand, _, requests, calls, _, release, _):
        await speech(stand, 30, .25)
        await frames(stand, 0., 25)
        for _ in range(100):
            if h.state.support_alert_kind:
                break
            await asyncio.sleep(.005)
        assert requests == [ASK] and len(calls) == 2
        assert h.state.support_alert_kind == ('urgent_safety' if urgent.startswith('Мне трудно') else 'help_requested')
        release.set()


@pytest.mark.parametrize('authored,incoming', [
    ('Подожди, Мишка. Почему у сов мягкие перья?', 'Подожди Мишка почему у сов перья'),
    ('Постой, Мишка. А как выглядят красивые хвосты?', 'Постой Мишка а как выглядят хвосты'),
])
async def test_erased_agreeing_tail_qualifier_is_not_hard_coded_to_owls(authored, incoming):
    async with talking(authored=authored, incoming=incoming) as (h, stand, engine, requests, calls, reasons, _, _):
        await speech(stand, 30, .25)
        await frames(stand, 0., 25)
        for _ in range(100):
            if len(calls) == 2 and ('chat_overlap_ignored' in reasons or len(requests) > 1):
                break
            await asyncio.sleep(.005)
        assert len(calls) == 2 and requests == [ASK] and 'chat_overlap_ignored' in reasons
        assert engine.is_speaking(h.sid) and h.state.support_alert_kind is None


@pytest.mark.parametrize('authored,shortened', [
    (OUT,'Погоди Мишка а почему у мягкие перья'),  # substantive subject noun
    ('Погоди, Мишка. А почему у сов не мягкие перья?', 'Погоди Мишка а почему у сов не перья'),
    ('Погоди, Мишка. А почему у сов твои перья?', 'Погоди Мишка а почему у сов перья'),
    ('Погоди, Мишка. А почему у сов мягкая перья?', 'Погоди Мишка а почему у сов перья'),
    ('Погоди, Мишка. А почему у сов фрыгзные перья?', 'Погоди Мишка а почему у сов перья'),
    ('Погоди, Мишка. А почему мягкие перья у сов?', 'Погоди Мишка а почему перья у сов'),
])
def test_veto_is_not_a_general_deletion_rule(authored, shortened):
    from app.foundation.voice_controls import postposed_chat_echo_key, postposed_chat_output_echo_keys
    keys = postposed_chat_output_echo_keys(authored)
    assert postposed_chat_echo_key(authored) in keys
    assert postposed_chat_echo_key(shortened) not in keys


def test_missing_dictionary_does_not_guess_an_adjective(monkeypatch):
    from app.foundation import word_game
    from app.foundation.voice_controls import postposed_chat_echo_key, postposed_chat_output_echo_keys
    monkeypatch.setattr(word_game, '_morphology', lambda: None)
    keys = postposed_chat_output_echo_keys(OUT)
    assert postposed_chat_echo_key(OUT) in keys
    assert postposed_chat_echo_key(DROP) not in keys


def test_optional_omissions_do_not_crowd_out_existing_exact_echo_keys():
    from app.foundation.voice_controls import postposed_chat_echo_key, postposed_chat_output_echo_keys
    # One pause with several complete potential ASR prefix boundaries can
    # already occupy the exact-match budget even in a short owned window.
    outlines = [OUT, OUT+' Крылья помогают летать.', OUT+' Крылья помогают летать. Хвост помогает повернуть.',
                OUT+' Крылья помогают летать. Хвост помогает повернуть. Ещё птицы любят ветер.']
    keys = postposed_chat_output_echo_keys(outlines[-1])
    assert all(postposed_chat_echo_key(phrase) in keys for phrase in outlines)
    assert len(keys) <= 6
