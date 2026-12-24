"""Software turn taking at the actual native frame ingress (fake AEC and ASR)."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import replace

import pytest

from app.foundation.s2s import STTResult
from clinical_menu_guide_helpers import scene, frames, key, complete, completions, playback_started, sync_sequence

pytestmark = pytest.mark.asyncio


@asynccontextmanager
async def opened(*, output=True):
    async with scene("home") as (h, stand):
        await key(h, stand, 6)
        await playback_started(h)
        if not output:
            await complete(h, stand)
        sync_sequence(h, stand)
        h.app.s2s_audio.config = replace(h.app.s2s_audio.config,
            vad_silence_ms=250, min_speech_ms=200, max_speech_ms=12000, max_buffer_seconds=15)
        h.app.s2s_audio.close_capture(h.sid)
        assert h.state.mode == "bear_dialogue"
        yield h, stand


def recognize(h, *results):
    calls, reasons = [], []
    class ASR:
        async def transcribe(self, chunk, cancelled):
            calls.append(chunk.samples)
            result = results[min(len(calls)-1, len(results)-1)]
            return STTResult(result, .94, 0.)
    async def update(_sid, data): reasons.append(data.get("reason"))
    h.app.s2s_audio.recognizer = ASR()
    h.app.audio_update_hook = update
    return calls, reasons


async def silence(h, stand, count=25):
    await frames(stand, 0., count)
    await completions(h)


async def speech(stand, number, amplitude=.125):
    for offset in range(0, number, 12):
        await frames(stand, amplitude, min(number-offset, 12))


@pytest.mark.parametrize("words", [
    "Мишка, погоди", "Погоди, Мишка", "Мишка, подожди, я сейчас скажу",
])
async def test_actual_addressed_wait_cedes_after_decoding(words):
    async with opened() as (h, stand):
        calls, reasons = recognize(h, words)
        await speech(stand, 12)
        assert not calls and h.state.active_audio_id == "DIALOGUE_INTRO"
        await silence(h, stand)
        assert len(calls) == 1
        assert reasons == ["dialogue_wait_for_child"]
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id is None
        assert h.state.support_alert_kind is None


@pytest.mark.parametrize("words", [
    "Угу", "Ого", "Семён Геннадьевич, вы меня слышите?",
    "Давай поговорим. Чтобы вернуться в главное меню, нажми стрелочку.",
    "«Мишка, погоди»", "Мама сказала: Мишка, погоди",
])
async def test_backchannel_background_quote_and_prompt_like_pcm_do_not_cut(words):
    async with opened() as (h, stand):
        calls, reasons = recognize(h, words)
        identity = h.state.playback_lease
        await speech(stand, 12)
        assert not calls and h.state.playback_lease == identity
        await silence(h, stand)
        assert len(calls) == 1 and reasons in (["chat_overlap_ignored"], ["speech_addressed_elsewhere"])
        assert h.state.playback_lease == identity
        assert h.state.support_alert_kind is None


async def test_brief_vad_spike_does_not_cut_or_reach_recognizer():
    async with opened() as (h, stand):
        calls, reasons = recognize(h, "Угу")
        identity = h.state.playback_lease
        await speech(stand, 2)
        await silence(h, stand)
        assert not calls and not reasons and h.state.playback_lease == identity


async def test_wait_that_starts_before_natural_prompt_end_keeps_the_same_floor():
    async with opened() as (h, stand):
        calls, reasons = recognize(h, "Мишка, погоди")
        await speech(stand, 6)
        assert not calls and h.state.active_audio_id == "DIALOGUE_INTRO"
        await complete(h, stand)
        sync_sequence(h, stand)
        await speech(stand, 9, .25)
        await silence(h, stand)
        assert len(calls) == 1 and .125 in calls[0] and .25 in calls[0]
        assert reasons == ["dialogue_wait_for_child"] and h.state.active_audio_id is None


@pytest.mark.parametrize("words,expected", [
    ("Мне трудно дышать", "urgent_safety"),
    ("Мишка, погоди, мне трудно дышать", "urgent_safety"),
    ("Мне нужна помощь", "help_requested"),
])
async def test_independent_safety_still_owns_an_overlap(words, expected):
    async with opened() as (h, stand):
        calls, _ = recognize(h, words)
        await speech(stand, 12)
        await silence(h, stand)
        assert len(calls) == 1 and h.state.mode == "safety_stop"
        assert h.state.support_alert_kind == expected


async def test_half_second_internal_pause_stays_in_one_complete_pcm_window():
    async with opened(output=False) as (h, stand):
        calls, reasons = recognize(h, "Я думаю о том, какие бывают облака")
        await speech(stand, 12)
        await frames(stand, 0., 16)
        assert not calls, "512 ms mid-utterance silence must not take the child's floor"
        await speech(stand, 12, .25)
        await silence(h, stand)
        assert len(calls) == 1 and .125 in calls[0] and .25 in calls[0]
        assert reasons == ["dialogue_turn"]


async def test_bounded_long_thought_is_normal_chat_when_it_ends_before_pcm_limit():
    async with opened(output=False) as (h, stand):
        calls, reasons = recognize(h, "Я долго думал, как облака собирают капли, и хочу об этом рассказать")
        await speech(stand, 406)
        assert not calls, "about 13 seconds of continuous voiced PCM still fits the existing buffer"
        await silence(h, stand)
        assert len(calls) == 1 and 12*16000 < len(calls[0]) <= 15*16000
        assert reasons == ["dialogue_turn"]


@pytest.mark.parametrize("tail,urgent", [
    ("Я хотел рассказать про облака", False),
    ("Мне трудно дышать", True),
])
async def test_over_cap_does_not_turn_partial_words_into_instruction_and_tails_keep_safety(tail, urgent):
    async with opened(output=False) as (h, stand):
        calls, reasons = recognize(h, "Включи игру", tail)
        await speech(stand, 510)
        await silence(h, stand)
        assert len(calls) == 2 and all(len(chunk) <= 15*16000 for chunk in calls)
        assert h.state.pending_game_offer is None and h.state.active_game_id is None
        if urgent:
            assert h.state.mode == "safety_stop" and h.state.support_alert_kind == "urgent_safety"
        else:
            assert h.state.mode == "bear_dialogue"
            assert h.state.active_audio_id == "DIALOGUE_RECOVERY"
            assert "Я не всё расслышал. Скажи сначала самое главное." in h.render.texts
            assert "dialogue_turn" not in reasons


async def test_weather_still_works_after_a_verbal_wait():
    async with opened(output=False) as (h, stand):
        _, reasons = recognize(h, "Мишка, погоди")
        await speech(stand, 12)
        await silence(h, stand)
        assert reasons == ["dialogue_wait_for_child"] and h.state.active_audio_id is None
        _, reasons = recognize(h, "Мишка, какая сегодня погода?")
        await speech(stand, 12)
        await silence(h, stand)
        assert reasons == ["typed_info_requested"]


async def test_short_direct_wait_needs_no_wake_word_but_still_needs_confirmed_pcm():
    async with opened() as (h, stand):
        calls, reasons = recognize(h, "Погоди")
        await speech(stand, 7)  # 224ms of qualified voiced PCM, not a 64ms blip.
        assert not calls and h.state.active_audio_id == "DIALOGUE_INTRO"
        await silence(h, stand)
        assert len(calls) == 1 and reasons == ["dialogue_wait_for_child"]
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id is None


async def test_addressed_ordinary_new_question_takes_the_floor_not_only_wait_words():
    async with opened() as (h, stand):
        calls, reasons = recognize(h, "Мишка, почему небо синее?")
        lease = h.state.playback_lease
        await speech(stand, 12)
        assert not calls and h.state.playback_lease == lease
        await silence(h, stand)
        assert len(calls) == 1 and reasons == ["dialogue_turn"]
        assert h.state.mode == "bear_dialogue" and h.state.playback_lease != lease


@pytest.mark.parametrize("urgent_in_prefix", [True, False])
async def test_slow_over_cap_prefix_remains_owned_and_tail_cannot_overtake(urgent_in_prefix):
    async with opened(output=False) as (h, stand):
        decoded, cancelled = [], []
        entered, release = asyncio.Event(), asyncio.Event()
        words = ["Мне трудно дышать", "Я хотел рассказать про облака"]
        if not urgent_in_prefix:
            words.reverse()

        class ASR:
            async def transcribe(self, chunk, is_cancelled):
                n = len(decoded)
                decoded.append(chunk.samples)
                if n == 0:
                    entered.set()
                    try:
                        await release.wait()
                    except asyncio.CancelledError:
                        cancelled.append(n)
                        raise
                assert not is_cancelled()
                return STTResult(words[n], .94, 0.)

        h.app.s2s_audio.recognizer = ASR()
        try:
            await speech(stand, 473)
            await asyncio.wait_for(entered.wait(), 2)
            await speech(stand, 44, .25)
            await frames(stand, 0., 25)
            assert len(decoded) == 1 and not cancelled
            assert h.state.mode == "bear_dialogue"
        finally:
            release.set()
            await asyncio.wait_for(completions(h), 3)
        assert len(decoded) in ((1, 2) if urgent_in_prefix else (2,))
        assert not cancelled and h.state.mode == "safety_stop"
        assert h.state.support_alert_kind == "urgent_safety"


@pytest.mark.parametrize("real_help", [False, True])
async def test_pending_overlap_does_not_cross_hangup_even_if_words_recognize(real_help):
    async with opened() as (h, stand):
        entered, release = asyncio.Event(), asyncio.Event()
        words = "Мне трудно дышать" if real_help else "Мишка, погоди"
        calls, reasons = recognize(h, words)
        original = h.app.s2s_audio.recognizer.transcribe

        class ASR:
            async def transcribe(self, chunk, cancelled):
                entered.set()
                await release.wait()
                return await original(chunk, cancelled)

        h.app.s2s_audio.recognizer = ASR()
        try:
            await speech(stand, 12)
            await frames(stand, 0., 25)
            await asyncio.wait_for(entered.wait(), 2)
            sync_sequence(h, stand)
            await h.send("HandsetPlaced")
        finally:
            release.set()
            await asyncio.wait_for(completions(h), 3)
        ended = h.app.canonical_runtime.sessions.get(h.sid)
        assert ended is None or (ended.handset == "down" and ended.support_alert_kind is None)
        assert not reasons


async def test_ignored_overlap_does_not_write_its_asr_hypothesis():
    async with opened() as (h, stand):
        logged = []
        h.app._journal_asr = lambda _sid, result, **kw: logged.append(result.stt.text) if result.stt is not None else None
        calls, reasons = recognize(h, "Семён Геннадьевич, вы меня слышите?")
        await speech(stand, 12)
        await silence(h, stand)
        assert len(calls) == 1 and not logged and h.state.active_audio_id == "DIALOGUE_INTRO"


@pytest.mark.parametrize("fault", ["echo_reset", "profile_replaced"])
async def test_old_addressed_overlap_cannot_take_the_floor_after_reset(fault):
    async with opened() as (h, stand):
        entered, release = asyncio.Event(), asyncio.Event()
        calls, reasons = recognize(h, "Мишка, почему небо синее?")
        original = h.app.s2s_audio.recognizer.transcribe

        class ASR:
            async def transcribe(self, chunk, cancelled):
                entered.set()
                await release.wait()
                return await original(chunk, cancelled)

        lease = h.state.playback_lease
        h.app.s2s_audio.recognizer = ASR()
        try:
            await speech(stand, 12)
            await frames(stand, 0., 25)
            await asyncio.wait_for(entered.wait(), 2)
            if fault == "echo_reset":
                stand.native_echo.resets += 1
            else:
                h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
        finally:
            release.set()
            await asyncio.wait_for(completions(h), 3)
        assert h.state.playback_lease == lease and "dialogue_turn" not in reasons


async def test_exact_cap_followed_by_quiet_asks_once_without_dispatching_partial_command():
    async with opened(output=False) as (h, stand):
        calls, reasons = recognize(h, "Включи игру")
        await speech(stand, 468)
        assert len(calls) == 1
        await frames(stand, 0., 16)
        assert h.state.active_audio_id is None  # An internal pause has not closed the turn.
        await silence(h, stand, 15)
        assert "dialogue_turn" not in reasons and h.state.support_alert_kind is None
        assert h.state.active_audio_id == "DIALOGUE_RECOVERY"
        assert h.render.texts.count("Я не всё расслышал. Скажи сначала самое главное.") == 1


@pytest.mark.parametrize("words,expected", [
    ("Про машины", "dialogue_turn"),
    ("Про зверей", "dialogue_turn"),
    ("Мне нравятся динозавры", "dialogue_turn"),
    ("У меня дома есть кот", "dialogue_turn"),
    ("На ракете", "dialogue_turn"),
    ("Кот", "dialogue_turn"),
    ("Космос", "dialogue_turn"),
    ("Динозавр", "dialogue_turn"),
    ("echo", "chat_overlap_ignored"),
    ("Мама сказала: «Поговорим про машины?»", "chat_overlap_ignored"),
    ("Семён Геннадьевич, вы меня слышите?", "chat_overlap_ignored"),
])
async def test_exact_natural_public_prompt_seam_accepts_reply_not_echo(words, expected):
    async with opened() as (h, stand):
        calls, reasons = recognize(h, h.render.texts[-1] if words == "echo" else words)
        before = h.state.playback_lease
        await speech(stand, 6)
        assert h.state.playback_lease == before and not calls
        await complete(h, stand)
        sync_sequence(h, stand)
        await speech(stand, 11, .25)
        await silence(h, stand)
        assert len(calls) == 1 and .125 in calls[0] and .25 in calls[0]
        assert reasons == [expected]


async def test_prompt_sound_alone_is_not_a_post_terminal_choice():
    async with opened() as (h, stand):
        calls, reasons = recognize(h, "Про машины")
        await speech(stand, 12)
        await complete(h, stand)
        sync_sequence(h, stand)
        await silence(h, stand)
        assert len(calls) == 1 and reasons == ["chat_overlap_ignored"]


@pytest.mark.parametrize("rate,block,channels,device", [
    (16000, 256, 1, "default"),
    (16000, 512, 1, "usb-probe"),
    (22050, 512, 1, "default"),
    (24000, 256, 2, "fallback"),
    (48000, 1024, 2, "fallback"),
])
async def test_capture_callback_provenance_survives_hardware_normalization(rate, block, channels, device):
    from math import ceil
    import numpy as np
    from app.foundation.s2s import SoundDeviceCaptureController
    from test_headless_capture_discontinuity import settled

    async with opened() as (h, stand):
        stand.settings = replace(stand.settings, audio_sample_rate=rate)
        capture = SoundDeviceCaptureController(device, sample_rate=rate, channels=channels, blocksize=block)
        capture._loop = asyncio.get_running_loop()
        capture._on_frame = stand._enqueue_headless_audio_frame
        capture._frame_context = stand._headless_frame_owner
        capture.native_echo = stand.native_echo
        stand.native_echo.capture = lambda pcm, *_: pcm  # Synthetic existing AEC-ready receipt.
        calls, reasons = recognize(h, "Мишка, погоди")
        guard_origins = []
        original = h.app.receive_audio_async

        async def receive(*args, **kwargs):
            guard_origins.append((len(args[1]), getattr(kwargs["_ingress_guard"], "headless_worker_pcm", False)))
            return await original(*args, **kwargs)
        h.app.receive_audio_async = receive

        async def send(value, seconds):
            count = ceil(rate*seconds/block)
            for i in range(0, count, 8):
                for _ in range(min(8, count-i)):
                    capture._callback(np.full((block, channels), value, dtype=np.float32), block, None, None)
                await asyncio.sleep(0)
                await settled(stand)

        await send(.125, .40)
        assert not calls and h.state.active_audio_id == "DIALOGUE_INTRO"
        await send(0., .85)
        await completions(h)
        assert guard_origins and all(size <= 512 and native for size, native in guard_origins)
        assert len(calls) == 1 and reasons == ["dialogue_wait_for_child"]


async def test_half_duplex_fallback_worker_does_not_open_capture_during_real_output():
    from app.foundation.s2s import SoundDeviceCaptureController
    from test_headless_capture_discontinuity import settled
    import numpy as np
    async with opened() as (h, stand):
        # Source is a real PortAudio callback shape, but the fallback has no
        # AEC. Existing physical output ownership must mute it upstream.
        stand.native_echo = None
        stand._headless_output_owners.add("synthetic-output-owner")
        capture = SoundDeviceCaptureController("default")
        capture._loop = asyncio.get_running_loop()
        capture._on_frame = stand._enqueue_headless_audio_frame
        capture._frame_context = stand._headless_frame_owner
        calls, reasons = recognize(h, "Мне трудно дышать")
        assert not stand._headless_audio_accepting()
        for value in (.125, 0.):
            for _ in range(25):
                capture._callback(np.full((512, 1), value, dtype=np.float32), 512, None, None)
            await asyncio.sleep(0)
            await settled(stand)
        assert not calls and not reasons and h.state.active_audio_id == "DIALOGUE_INTRO"


@pytest.mark.parametrize('word,prompt,allowed', [
    ('Кот', 'Что тебе интересно?', True),
    ('Машинки', 'О чём поговорим?', True),
    ('Динозавр', 'Что ты любишь?', True),
    ('Кот', 'Кот! Что хочешь узнать?', False),
    ('Кота', 'Кот! Что хочешь узнать?', False),
    ('Космос', 'Космос! Что хочешь узнать?', False),
    ('Угу', 'О чём поговорим?', False),
    ('Егор', 'Что тебе нравится?', False),
    ('Игры', 'Что тебе нравится?', False),
    ('Сказка', 'Что тебе нравится?', False),
    ('Света', 'Что тебе нравится?', False),
    ('«кот»', 'Что тебе нравится?', False),
])
async def test_one_word_topic_continues_only_known_public_non_echo(word, prompt, allowed):
    from app.foundation.voice_controls import resumed_public_chat_reply
    assert resumed_public_chat_reply(word, prompt) is allowed


async def test_native_endpoint_and_llm_share_one_real_technical_trace():
    import json
    from app.foundation.s2s import MockLLMProvider
    async with opened(output=False) as (h, stand):
        # Exercise the actual canonical model route, not a deterministic reply.
        h.app.bounded_s2s.llm = MockLLMProvider(['<say>В лесу живут белки.</say>'])
        metrics = h.app.bounded_s2s.metrics
        calls, reasons = recognize(h, 'Расскажи о лесе.')
        traces_before = len(metrics.completed_voice_turns)
        active_before = metrics.active_voice_turns.get(h.sid)
        for _ in range(8):
            await frames(stand, 0., 10)
        assert not calls and len(metrics.completed_voice_turns) == traces_before
        assert metrics.active_voice_turns.get(h.sid) is active_before
        await speech(stand, 12)
        await silence(h, stand)
        assert reasons == ['dialogue_turn']
        d = [row for row in metrics.completed_voice_turns
             if row['durations_ms']['vad_to_stt_result_ms'] is not None
             and row['durations_ms']['dispatch_to_first_token_ms'] is not None]
        assert len(d) == 1
        assert d[0]['outcome'] == 'completed'
        stages = d[0]['durations_ms']
        assert abs(stages['vad_to_stt_request_ms'] + stages['stt_request_to_result_ms']
                   - stages['vad_to_stt_result_ms']) <= .02
        assert 0 <= stages['input_safety_ms'] <= stages['stt_to_llm_request_ms']
        assert 'Расскажи' not in json.dumps(d,ensure_ascii=False)
        previous=d[0]
        # The decoder generation can be the same across two sequential turns.
        # Neither idle frames nor that stable hardware epoch defines a turn.
        _, second = recognize(h, 'Где живут белки?')
        await speech(stand, 12)
        await silence(h, stand)
        assert second == ['dialogue_turn']
        d = [row for row in metrics.completed_voice_turns
             if row['durations_ms']['vad_to_stt_result_ms'] is not None
             and row['durations_ms']['dispatch_to_first_token_ms'] is not None]
        assert len(d) == 2 and d[0] == previous
        assert d[1]['correlation_id'] != d[0]['correlation_id']
