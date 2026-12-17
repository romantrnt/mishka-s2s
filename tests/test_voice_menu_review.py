"""Independent native admission checks for choices during the root audio tour."""
import asyncio
from contextlib import asynccontextmanager

import pytest

from test_asr_natural_completion_races import held_answer, key, sync_sequence, utterance
from test_game_prompt_capture_continuity import complete, completions
from test_name_hint_capture_continuity import name_capture, playback_started


@asynccontextmanager
async def tutorial_capture(replay=False, *, playing=True):
    async with name_capture(hint=False) as (h, stand, _):
        await complete(h, stand)
        await key(h, stand, 7)
        await complete(h, stand)
        await key(h, stand, 4)
        await complete(h, stand)
        await h.send('ExhibitionOnboardingComplete')
        assert h.state.mode == 'exhibition_menu_tutorial_buttons'
        # First entry has a separately owned title before the numbered
        # choices. An explicit replay starts with the choices themselves.
        assert h.state.active_audio_id == 'SECTION_ROOT'
        first_title = h.state.playback_lease
        assert first_title
        await playback_started(h)
        await complete(h, stand)
        assert h.state.mode == 'exhibition_menu_tutorial_buttons'
        assert h.state.active_audio_id == 'PHRASE_008'
        assert h.state.playback_lease and h.state.playback_lease != first_title
        if replay:
            await playback_started(h)
            await complete(h, stand)
            await h.send('ExhibitionMenuWaveComplete', {'token': h.app.sessions.get(h.sid).cancellation_token})
            await complete(h, stand)
            await h.send('SpeechReceived', text='Да')
            assert h.state.mode == 'exhibition_menu_replay_buttons'
        assert h.state.active_audio_id == 'PHRASE_008'
        if playing:
            await playback_started(h)
        sync_sequence(h, stand)
        yield h, stand


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True])
async def test_native_choice_is_admitted_during_the_root_audio_tour(replay):
    async with tutorial_capture(replay) as (h, stand):
        assert stand._headless_audio_accepting(), 'A ready native duplex must admit the current root tour choice'
        tour_audio = dict(h.app._active_audio[h.sid])
        async with held_answer(h, 'root_full', 'safety') as (entered, release, recognized, checks, updates):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            # VAD alone, or speech still under review, cannot cancel the tour.
            assert h.state.mode == ('exhibition_menu_replay_buttons' if replay
                                    else 'exhibition_menu_tutorial_buttons')
            assert h.state.active_audio_id == 'PHRASE_008'
            assert h.app._active_audio[h.sid] == tour_audio
            assert h.state.root_menu_heard is replay
            release.set()
            await asyncio.wait_for(completions(h), 3)
            assert len(recognized) == len(checks) == 1
            assert updates == ['voice_open_activity'] and h.state.mode == 'game_menu'
            assert h.sid not in h.app._menu_tutorial_tasks
            current_audio = dict(h.app._active_audio[h.sid])
            sync_sequence(h, stand)
            await h.send('AudioCompleted', {**tour_audio, 'response_id': 'PHRASE_008'})
            await h.send('MenuTutorialStep', {'button': 1, 'phase': 'full', 'token': tour_audio['token']})
            assert h.state.mode == 'game_menu' and h.app._active_audio[h.sid] == current_audio
            assert h.state.root_menu_heard is replay


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True])
async def test_owned_light_step_during_input_safety_keeps_the_same_tour_choice(replay):
    from app.foundation.domain import Event

    async with tutorial_capture(replay) as (h, stand):
        entered, release = asyncio.Event(), asyncio.Event()
        original = h.app.safety_classifier.classify

        async def classify(text, **kwargs):
            entered.set()
            await release.wait()
            return await original(text, **kwargs)

        h.app.safety_classifier.classify = classify
        pending = asyncio.create_task(h.send('SpeechReceived', text='Открой меню игр'))
        try:
            await asyncio.wait_for(entered.wait(), 2)
            record = h.app.sessions.get(h.sid)
            step = await h.app.receive_async(Event('MenuTutorialStep', h.sid, 1, h.app.now(),
                'canonical_menu_tutorial_clock', {'button': 1, 'phase': 'digit', 'token': record.cancellation_token},
                'review-menu-digit', h.app.monotonic_now()))
            assert step['reason'] == 'menu_tutorial_digit_lit'
            release.set()
            result = await asyncio.wait_for(pending, 3)
            assert result['reason'] == 'voice_open_activity' and h.state.mode == 'game_menu'
        finally:
            release.set()
            await asyncio.gather(pending, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True])
@pytest.mark.parametrize('boundary', ['button', 'handset', 'profile', 'aec_reset', 'newer_input'])
async def test_pending_native_tour_choice_cannot_revive_a_replaced_owner(replay, boundary):
    from app.foundation.domain import Event

    async with tutorial_capture(replay) as (h, stand):
        async with held_answer(h, 'root_full', 'safety') as (entered, release, recognized, checks, updates):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            assert len(recognized) == len(checks) == 1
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
                h.seq += 1
                newer = await h.app.receive_async(Event('SpeechReceived', h.sid, h.seq, h.app.now(),
                    'uart_audio', {}, 'review-newer-tour-input', h.app.monotonic_now()), 'Просто проверка')
                assert newer['reason'] != 'stale_sequence'
                assert h.state.last_sequence_by_source['uart_audio'] == h.seq
            release.set()
            await asyncio.wait_for(completions(h), 3)
            assert not updates
            state = h.app.canonical_runtime.sessions.get(h.sid)
            assert state is None or state.mode != 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True])
async def test_playing_tour_requires_ready_native_echo_before_admitting_frames(replay):
    async with tutorial_capture(replay) as (h, stand):
        stand.native_echo.ready = False
        assert not stand._headless_audio_accepting()


def test_tour_speech_transition_is_closed_to_other_sources_and_unsafe_events():
    from app.scenarios.canonical_graph import CanonicalLangGraphAuthorizer

    authorizer = CanonicalLangGraphAuthorizer()
    for source in ('exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons'):
        assert authorizer.authorize(source, 'root_menu', 'SpeechStarted')['ok']
        assert not authorizer.authorize(source, 'root_menu', 'SpeechStarted', safety_level='danger')['ok']
    assert not authorizer.authorize('exhibition_age_hint', 'root_menu', 'SpeechStarted')['ok']


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True])
@pytest.mark.parametrize('wait_at', ['stt', 'safety'])
async def test_exact_native_pending_answer_survives_tour_completion_into_its_wave(replay, wait_at):
    async with tutorial_capture(replay, playing=False) as (h, stand):
        async with held_answer(h, 'root_full', wait_at) as (entered, release, recognized, checks, updates):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            assert len(recognized) == 1 and not updates
            await playback_started(h)
            await complete(h, stand)
            assert h.state.mode == 'exhibition_menu_wave' and h.state.root_menu_heard
            assert stand._headless_audio_accepting()  # The current wave independently admits fresh answers.
            release.set()
            await asyncio.wait_for(completions(h), 3)
            assert len(checks) == 1
            assert updates == ['voice_open_activity'] and h.state.mode == 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True])
async def test_exact_native_prefix_survives_tour_completion_into_its_wave(replay):
    import numpy as np
    from test_headless_capture_discontinuity import frames

    async with tutorial_capture(replay) as (h, stand):
        async with held_answer(h, 'root_full', 'stt') as (entered, release, recognized, checks, updates):
            await frames(stand, .125, 4)
            assert h.app.s2s_audio.ingress[h.sid].buffer.chunk(0).samples == (.125,) * 2048
            assert h.state.active_audio_id == 'PHRASE_008'
            await complete(h, stand)
            assert h.state.mode == 'exhibition_menu_wave' and stand._headless_audio_accepting()
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            release.set()
            await asyncio.wait_for(completions(h), 3)
            expected = np.asarray([.125] * 2048 + [.25] * 6144, dtype='<f4')
            actual = np.asarray(recognized[0][:len(expected)], dtype='<f4')
            assert actual.tobytes() == expected.tobytes()
            assert len(checks) == 1
            assert updates == ['voice_open_activity'] and h.state.mode == 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True])
async def test_current_wave_admits_fresh_native_capture_only_with_ready_echo(replay):
    async with tutorial_capture(replay) as (h, stand):
        await complete(h, stand)
        assert h.state.mode == 'exhibition_menu_wave' and h.state.root_menu_heard
        assert stand._headless_audio_accepting()
        stand.native_echo.ready = False
        assert not stand._headless_audio_accepting()


@pytest.mark.asyncio
@pytest.mark.parametrize('boundary', ['profile', 'aec_reset', 'button', 'next_wave_phase'])
async def test_natural_tour_receipt_cannot_outlive_its_exact_wave(boundary):
    async with tutorial_capture(playing=False) as (h, stand):
        async with held_answer(h, 'root_full', 'safety') as (entered, release, recognized, checks, updates):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            await playback_started(h)
            await complete(h, stand)
            assert h.state.mode == 'exhibition_menu_wave'
            if boundary == 'profile':
                h.app._profile_context_generations[h.sid] = h.app._profile_context_generations.get(h.sid, 0) + 1
            elif boundary == 'aec_reset':
                stand.native_echo.resets += 1
            elif boundary == 'button':
                await key(h, stand, 2)
                assert h.state.mode == 'fixed_story_menu'
            else:
                sync_sequence(h, stand)
                await h.send('ExhibitionMenuWaveComplete', {'token': h.app.sessions.get(h.sid).cancellation_token})
                assert h.state.mode == 'exhibition_menu_repeat_prompt'
            release.set()
            await asyncio.wait_for(completions(h), 3)
            assert not updates and h.state.mode != 'game_menu'


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True])
async def test_bare_menu_during_tour_has_a_real_root_prompt(replay):
    async with tutorial_capture(replay) as (h, stand):
        result = await h.send('SpeechReceived', text='Меню')
        assert result['reason'] == 'root_menu_announced' and h.state.mode == 'root_menu'
        # Back to this same menu is a short title, not a forced replay.
        assert h.state.active_audio_id == 'SECTION_ROOT'
        await playback_started(h)
        await complete(h, stand)
        assert h.state.mode == 'root_menu' and h.state.active_audio_id is None
        assert h.state.root_menu_heard is replay


def test_payload_cannot_authorize_a_fresh_wave_voice_command():
    from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime, CanonicalState

    runtime = CanonicalRuntime(exhibition_mode=True)
    state = CanonicalState('wave-owner', mode='exhibition_menu_wave', handset='up')
    runtime.sessions[state.session_id] = state
    result = runtime.handle(CanonicalEvent('VoiceIntentReady', state.session_id, 1, state.state_version,
        'voice', {'intent': 'open_game_menu', 'safety_severity': 'none', 'menu_tour_answer_authorized': True},
        'forged-wave-owner', 1., 1.), transient_text='Игры', personal_welcome_answer_verified=True)
    assert result['reason'] == 'menu_tour_answer_unowned'
    assert state.mode == 'exhibition_menu_wave' and not result['effects']


@pytest.mark.asyncio
@pytest.mark.parametrize('replay', [False, True])
async def test_silent_preroll_does_not_claim_a_new_listener_during_the_wave(replay):
    from test_headless_capture_discontinuity import frames

    async with tutorial_capture(replay) as (h, stand):
        await frames(stand, 0., 8)
        ingress = h.app.s2s_audio.ingress[h.sid]
        assert not ingress.active and ingress.speech_confirmations == 0
        await complete(h, stand)
        assert h.state.mode == 'exhibition_menu_wave'
        assert h.app._menu_tour_continuation_owner(h.sid) is None
        assert stand._headless_audio_accepting()  # A fresh answer uses the current wave, not a pre-roll receipt.


@pytest.mark.asyncio
async def test_automatic_wave_completion_waits_for_the_owned_pending_answer():
    async with tutorial_capture(playing=False) as (h, stand):
        async with held_answer(h, 'root_full', 'safety') as (entered, release, recognized, checks, updates):
            await utterance(stand)
            await asyncio.wait_for(entered.wait(), 2)
            await playback_started(h)
            await complete(h, stand)
            h.app.background_scheduler = True
            h.app._schedule_lighting_wave_completion(h.sid, h.app.sessions.get(h.sid).cancellation_token,
                                                    'ExhibitionMenuWaveComplete', 1)
            wave_task = h.app._lighting_wave_tasks[h.sid]
            await asyncio.sleep(.04)
            assert not wave_task.done() and h.state.mode == 'exhibition_menu_wave'
            release.set()
            await asyncio.wait_for(completions(h), 3)
            await asyncio.wait_for(wave_task, 1)
            assert updates == ['voice_open_activity'] and h.state.mode == 'game_menu'
            assert h.state.active_audio_id == 'MENU_GAME'
