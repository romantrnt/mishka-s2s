"""Child UX through native PCM/VAD and mandatory safety; synthetic STT only."""
import asyncio
from contextlib import asynccontextmanager
from pathlib import Path
import wave

import numpy as np
import pytest

from app.foundation.native_echo import NativeEchoFrontend
from app.foundation.s2s import EnergyVADAdapter, STTResult
from test_asr_natural_completion_races import key, sync_sequence, utterance
from test_game_prompt_capture_continuity import complete, completions
from test_headless_capture_discontinuity import frames, settled
from test_name_hint_capture_continuity import name_capture, playback_started
from test_voice_menu_review import tutorial_capture


@asynccontextmanager
async def recognized_answer(h, text, *, hold=None):
    samples, checked, updates = [], [], []
    entered, release = asyncio.Event(), asyncio.Event()
    original = h.app.safety_classifier.classify
    original_recognizer = h.app.s2s_audio.recognizer
    original_hook = h.app.audio_update_hook

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            samples.append(audio.samples)
            if hold == 'stt':
                entered.set()
                await release.wait()
            return STTResult(text, .99, 0.)

    async def classify(value, **kwargs):
        checked.append(value)
        if hold == 'safety':
            entered.set()
            await release.wait()
        return await original(value, **kwargs)

    async def update(_sid, result):
        updates.append(result['reason'])

    h.app.s2s_audio.recognizer = Recognizer()
    h.app.safety_classifier.classify = classify
    h.app.audio_update_hook = update
    try:
        yield samples, checked, updates, entered, release
    finally:
        release.set()
        await asyncio.wait_for(completions(h), 3)
        h.app.safety_classifier.classify = original
        h.app.s2s_audio.recognizer = original_recognizer
        h.app.audio_update_hook = original_hook


@pytest.mark.asyncio
@pytest.mark.parametrize('text,age', [
    ('мне один годик', 1), ('мне два года', 2), ('мне три', 3),
    ('мне четыре', 4), ('мне 4', 4), ('мне пять', 5),
    ('мне шесть лет', 6), ('мне семь', 7),
])
async def test_native_age_answer_reaches_safety_and_commits_the_exact_age(text, age):
    async with name_capture() as (h, stand, _):
        await key(h, stand, 7)
        await complete(h, stand)
        assert h.state.mode == 'exhibition_age_selection'
        async with recognized_answer(h, text) as (samples, checked, updates, _, _):
            await utterance(stand)
            await completions(h)
            assert len(samples) == 1, 'No ASR call: the native listener discarded the answer'
            assert checked == [text], 'Recognized speech must pass mandatory input safety'
            assert updates == ['exhibition_age_selected']
            assert h.state.age_years == age and h.state.reported_age == age
            assert h.state.age_band == ('1-3' if age <= 3 else '4-5' if age <= 5 else '6-7')


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True])
async def test_fresh_child_answer_immediately_after_the_tour_is_not_silently_discarded(replay):
    async with tutorial_capture(replay) as (h, stand):
        await complete(h, stand)
        assert h.state.mode == 'exhibition_menu_wave'
        async with recognized_answer(h, 'Открой меню игр') as (samples, checked, updates, _, _):
            await utterance(stand)
            await completions(h)
            assert len(samples) == 1, 'No ASR call after PHRASE_008: fresh wave speech was discarded'
            assert checked == ['Открой меню игр']
            assert updates == ['voice_open_activity'] and h.state.mode == 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('hold', ['stt', 'safety'])
@pytest.mark.parametrize('boundary', ['button', 'handset'])
async def test_recognized_age_cannot_override_a_new_button_choice_or_hangup(hold, boundary):
    async with name_capture() as (h, stand, _):
        await key(h, stand, 7)
        await complete(h, stand)
        async with recognized_answer(h, 'мне четыре', hold=hold) as (samples, checked, updates, entered, release):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            assert len(samples) == 1
            if boundary == 'button':
                await key(h, stand, 6)
                assert h.state.age_years == 6
            else:
                sync_sequence(h, stand)
                await h.send('HandsetPlaced')
            release.set()
            await completions(h)
            assert not updates
            if boundary == 'button':
                assert h.state.age_years == 6 and h.state.active_audio_id == 'PHRASE_107'
            else:
                assert h.sid not in h.app.canonical_runtime.sessions


@pytest.mark.asyncio
@pytest.mark.parametrize('hold', ['stt', 'safety'])
@pytest.mark.parametrize('boundary', ['button', 'handset', 'profile', 'aec_reset', 'wave_complete'])
async def test_fresh_wave_recognition_cannot_cross_a_replaced_listener(hold, boundary):
    async with tutorial_capture() as (h, stand):
        await complete(h, stand)
        async with recognized_answer(h, 'Открой меню игр', hold=hold) as (samples, checked, updates, entered, release):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            assert len(samples) == 1, 'This case must reach ASR before the owner changes'
            if boundary == 'button':
                await key(h, stand, 2)
                assert h.state.mode == 'fixed_story_menu'
            elif boundary == 'handset':
                sync_sequence(h, stand)
                await h.send('HandsetPlaced')
            elif boundary == 'profile':
                h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
            elif boundary == 'aec_reset':
                stand.native_echo.resets += 1
            else:
                sync_sequence(h, stand)
                await h.send('ExhibitionMenuWaveComplete', {'token': h.app.sessions.get(h.sid).cancellation_token})
                assert h.state.mode == 'exhibition_menu_repeat_prompt'
            release.set()
            await completions(h)
            assert not updates
            if boundary != 'handset':
                assert h.state.mode != 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('hold', ['stt', 'safety'])
async def test_automatic_wave_end_waits_for_a_fresh_child_answer(hold):
    async with tutorial_capture() as (h, stand):
        await complete(h, stand)
        async with recognized_answer(h, 'Открой меню игр', hold=hold) as (samples, checked, updates, entered, release):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            h.app.background_scheduler = True
            h.app._schedule_lighting_wave_completion(h.sid, h.app.sessions.get(h.sid).cancellation_token,
                                                    'ExhibitionMenuWaveComplete', 1)
            wave = h.app._lighting_wave_tasks[h.sid]
            await asyncio.sleep(.04)
            assert not wave.done() and h.state.mode == 'exhibition_menu_wave'
            release.set()
            await completions(h)
            await asyncio.wait_for(wave, 1)
            assert len(samples) == 1 and checked == ['Открой меню игр']
            assert updates == ['voice_open_activity'] and h.state.mode == 'game_menu'


@pytest.mark.asyncio
async def test_fresh_answer_after_replayed_wave_uses_the_current_root_listener():
    async with tutorial_capture(replay=True) as (h, stand):
        await complete(h, stand)
        sync_sequence(h, stand)
        await h.send('ExhibitionMenuWaveComplete', {'token': h.app.sessions.get(h.sid).cancellation_token})
        assert h.state.mode == 'menu_ready'
        sync_sequence(h, stand)
        async with recognized_answer(h, 'Открой меню игр') as (samples, checked, updates, _, _):
            await utterance(stand)
            await completions(h)
            assert len(samples) == 1 and checked == ['Открой меню игр']
            assert updates == ['voice_open_activity'] and h.state.mode == 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['«Открой меню игр»', 'Он сказал открой меню игр', 'Не хочу открывать меню игр'])
async def test_wave_listener_does_not_turn_quotes_reports_or_negation_into_navigation(text):
    async with tutorial_capture() as (h, stand):
        await complete(h, stand)
        async with recognized_answer(h, text) as (samples, checked, updates, _, _):
            await utterance(stand)
            await completions(h)
            assert len(samples) == 1 and checked == [text]
            assert h.state.mode == 'exhibition_menu_wave' and updates == ['menu_tour_answer_unowned']


@pytest.mark.asyncio
async def test_wave_listener_still_routes_urgent_speech_through_input_safety():
    async with tutorial_capture() as (h, stand):
        await complete(h, stand)
        async with recognized_answer(h, 'Мне трудно дышать') as (samples, checked, updates, _, _):
            await utterance(stand)
            await completions(h)
            assert len(samples) == 1 and checked == ['Мне трудно дышать']
            assert updates == ['urgent_safety'] and h.state.mode == 'safety_stop'


@asynccontextmanager
async def early_prompt(kind, *, playing=True):
    context = name_capture() if kind == 'age' else tutorial_capture()
    async with context as value:
        h, stand = value[:2]
        if kind == 'age':
            await key(h, stand, 7)
            expected = 'PHRASE_108'
        else:
            await complete(h, stand)
            sync_sequence(h, stand)
            await h.send('ExhibitionMenuWaveComplete', {'token': h.app.sessions.get(h.sid).cancellation_token})
            expected = 'PHRASE_009'
        assert h.state.active_audio_id == expected
        if playing:
            await playback_started(h)
        sync_sequence(h, stand)
        yield h, stand


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,text,reason,mode', [
    ('age', 'мне один годик', 'exhibition_age_selected', 'exhibition_age_complete'),
    ('age', 'мне два года', 'exhibition_age_selected', 'exhibition_age_complete'),
    ('age', 'мне три', 'exhibition_age_selected', 'exhibition_age_complete'),
    ('age', 'мне четыре', 'exhibition_age_selected', 'exhibition_age_complete'),
    ('age', 'мне 4', 'exhibition_age_selected', 'exhibition_age_complete'),
    ('age', 'мне пять', 'exhibition_age_selected', 'exhibition_age_complete'),
    ('age', 'мне шесть лет', 'exhibition_age_selected', 'exhibition_age_complete'),
    ('age', 'мне семь', 'exhibition_age_selected', 'exhibition_age_complete'),
    ('repeat', 'Нет', 'exhibition_menu_repeat_declined', 'menu_ready'),
    ('repeat', 'Да', 'exhibition_menu_replay_started', 'exhibition_menu_replay_buttons'),
])
async def test_genuine_early_answer_during_an_owned_question_reaches_asr(kind, text, reason, mode):
    async with early_prompt(kind) as (h, stand):
        async with recognized_answer(h, text) as (samples, checked, updates, _, _):
            await utterance(stand)
            await completions(h)
            assert len(samples) == 1, 'No ASR call: the question discarded a genuine early answer'
            assert checked == [text] and updates == [reason]
            assert h.state.mode == mode


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,text,reason', [
    ('age', 'мне четыре', 'exhibition_age_selected'),
    ('repeat', 'Нет', 'exhibition_menu_repeat_declined'),
])
async def test_question_answer_keeps_its_exact_prefix_across_natural_completion(kind, text, reason):
    async with early_prompt(kind) as (h, stand):
        async with recognized_answer(h, text) as (samples, checked, updates, _, _):
            await frames(stand, .125, 4)
            ingress = h.app.s2s_audio.ingress[h.sid]
            owner = ingress._canonical_private_owner
            assert len(ingress.buffer.chunk(0).samples) == 2048 and ingress.speech_confirmations == 0
            await complete(h, stand)
            assert owner() and owner.question_capture_current()
            assert not any('question_completed' in key for key in h.state.snapshot())
            await utterance(stand)
            await completions(h)
            assert len(samples) == 1 and checked == [text] and updates == [reason]
            expected = np.asarray([.125] * 2048 + [.25] * 6144, dtype='<f4')
            assert np.asarray(samples[0][:len(expected)], dtype='<f4').tobytes() == expected.tobytes()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,text,reason', [
    ('age', 'мне 4', 'exhibition_age_selected'),
    ('repeat', 'Нет', 'exhibition_menu_repeat_declined'),
])
@pytest.mark.parametrize('hold', ['stt', 'safety'])
async def test_answer_during_queued_question_survives_its_late_natural_callback(kind, text, reason, hold):
    async with early_prompt(kind, playing=False) as (h, stand):
        old = dict(h.app._active_audio[h.sid])
        async with recognized_answer(h, text, hold=hold) as (samples, checked, updates, entered, release):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            # An onset no longer cancels a public question. Its real
            # completion may open listening without taking away the answer.
            assert len(samples) == 1 and h.state.active_audio_id == old['content_id']
            assert h.app._active_audio[h.sid] == old
            sync_sequence(h, stand)
            payload = {**old, 'response_id': old['content_id']}
            terminal = await h.send('AudioCompleted', payload)
            assert terminal['reason'] == ('exhibition_age_selection_started' if kind == 'age'
                                          else 'exhibition_menu_repeat_listen_ready')
            assert h.state.active_audio_id is None
            release.set()
            await completions(h)
            assert checked == [text] and updates == [reason]
            # The same callback a second time must never finish the successor.
            successor = dict(h.app._active_audio[h.sid])
            assert successor['content_id'] == ('PHRASE_107' if kind == 'age' else 'SECTION_ROOT')
            sync_sequence(h, stand)
            stale = await h.send('AudioCompleted', payload)
            assert stale['reason'] == 'stale_exhibition_audio_completion'
            assert h.app._active_audio[h.sid] == successor


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['age', 'repeat'])
@pytest.mark.parametrize('boundary', ['failed', 'button', 'handset', 'profile'])
async def test_question_prefix_cannot_cross_failure_or_another_owner(kind, boundary):
    async with early_prompt(kind) as (h, stand):
        async with recognized_answer(h, 'мне четыре' if kind == 'age' else 'Нет') as (samples, checked, updates, _, _):
            await frames(stand, .125, 4)
            owner = h.app.s2s_audio.ingress[h.sid]._canonical_private_owner
            if boundary == 'failed':
                await complete(h, stand, failed=True)
            elif boundary == 'button':
                await key(h, stand, 6 if kind == 'age' else 2)
            elif boundary == 'handset':
                sync_sequence(h, stand)
                await h.send('HandsetPlaced')
            else:
                h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
                await complete(h, stand)
            assert not owner() and not owner.question_capture_current()
            assert not samples and not updates


@pytest.mark.asyncio
@pytest.mark.parametrize('kind', ['age', 'repeat'])
async def test_early_question_requires_native_echo_protection(kind):
    async with early_prompt(kind) as (h, stand):
        stand.native_echo.ready = False
        assert not stand._headless_audio_accepting()


@pytest.mark.asyncio
@pytest.mark.parametrize('kind,phrase,text,reason', [
    ('age', 'PHRASE_108', 'мне четыре', 'exhibition_age_selected'),
    ('repeat', 'PHRASE_009', 'Нет', 'exhibition_menu_repeat_declined'),
    ('wave', 'PHRASE_008', 'Открой меню игр', 'voice_open_activity'),
])
async def test_real_native_aec_own_public_prompt_echo_never_becomes_a_child_command(kind, phrase, text, reason):
    # Real SpeexDSP and recorded public PCM; a synthetic two-tap acoustic path,
    # an energy VAD and mock STT do not establish physical handset acceptance.
    context = tutorial_capture() if kind == 'wave' else early_prompt(kind)
    async with context as (h, stand):
        if kind == 'wave':
            await complete(h, stand)
        frontend = NativeEchoFrontend()
        if not frontend.available:
            pytest.skip('installed SpeexDSP required for the native DSP probe')
        try:
            path = Path(__file__).resolve().parents[1] / 'content' / 'audio' / 'voice' / f'{phrase}.wav'
            with wave.open(str(path)) as recorded:
                assert recorded.getnchannels() == 1 and recorded.getsampwidth() == 2
                source_rate = recorded.getframerate()
                values = np.frombuffer(recorded.readframes(recorded.getnframes()), dtype='<i2').astype(np.float32) / 32768
            speech = np.interp(np.arange(round(len(values) * 16000 / source_rate)) / 16000,
                               np.arange(len(values)) / source_rate, values).astype(np.float32)
            warm = np.random.default_rng(42).normal(0, .1, 100 * 512).astype(np.float32)
            far = np.concatenate((warm, speech, np.zeros(32 * 512, np.float32)))
            far = np.pad(far, (0, (-len(far)) % 512))
            echo = np.zeros_like(far)
            echo[1600:] = .5 * far[:-1600]
            echo[2300:] += .12 * far[:-2300]
            raw_peak = max(EnergyVADAdapter().speech_probability(tuple(echo[p:p + 512]), 16000)
                           for p in range(len(warm), len(far), 512))
            assert raw_peak > h.app.s2s_audio.config.vad_threshold
            async with recognized_answer(h, text) as (samples, checked, updates, _, _):
                for position in range(0, len(far), 512):
                    when = 100 + position / 16000
                    assert frontend.render(far[position:position + 512], 16000, when)
                    clean = frontend.capture(echo[position:position + 512], when, when + .032)
                    if position >= len(warm):
                        stand.native_echo = frontend
                        assert frontend.ready
                        frame_owner = stand._headless_frame_owner()
                        assert frame_owner[1]() and stand._headless_audio_accepting()
                        stand._enqueue_headless_audio_frame(clean, frame_owner)
                        await settled(stand)
                        assert not stand._headless_capture_state['hold'], 'Quarantine must not make the echo test pass'
                await completions(h)
                assert not samples and not checked and not updates, 'Playback echo invoked ASR or changed the child route'
                await utterance(stand)  # Fresh near-end speech still owns the listener after the suppressed echo.
                await completions(h)
                assert len(samples) == 1 and checked == [text] and updates == [reason]
        finally:
            frontend.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('age_text', ['мне четыре', 'мне 4'])
async def test_synthetic_guest_name_and_early_age_follow_one_native_visit(age_text):
    async with name_capture(hint=False) as (h, stand, _):
        async with recognized_answer(h, 'Меня зовут Рома') as (samples, checked, updates, _, _):
            await utterance(stand)
            await completions(h)
            assert len(samples) == 1 and checked == ['Меня зовут Рома']
            assert updates == ['exhibition_age_question_started']
            assert h.state.display_name == 'Рома' and h.state.mode == 'exhibition_age_prompt'
            assert h.state.profile_ref is None and h.state.identity_request_id is None
        sync_sequence(h, stand)
        async with recognized_answer(h, age_text) as (samples, checked, updates, _, _):
            await utterance(stand)
            await completions(h)
            assert len(samples) == 1 and checked == [age_text] and updates == ['exhibition_age_selected']
            assert h.state.display_name == 'Рома' and h.state.age_years == 4
            profile = h.app._bounded_dialogue_context(h.sid).profile
            assert profile.display_name == 'Рома' and profile.age == 4 and profile.age_band == '4-5'
