import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.foundation.api import build_application
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.game_engine import advance as advance_game, current_challenge, finish_prompt, game_answer_buttons, start as start_game
from app.foundation.lighting import ExhibitionLightingEngine, FakeLightingOutput, LightingCommand


def _build_app():
    settings = Settings.from_env()
    led = SimpleNamespace(
        output=FakeLightingOutput(),
        exhibition_effects=None,
        clear_all=lambda transition_ms=0: led.output.clear_all(transition_ms),
        set_element=lambda eid, st, transition_ms=0: led.output.set_element(eid, st, transition_ms),
        set_elements=lambda cmds: led.output.set_elements(cmds),
    )
    led.exhibition_effects = ExhibitionLightingEngine(led.output, background_scheduler=False)
    app, _, _, _ = build_application(Path("content"), settings, led_controller=led, background_scheduler=False)
    return app, led


@pytest.mark.parametrize('answer_seven', [False, True])
def test_quiz_single_button_ignores_unlit_buttons_and_accepts_lit_button(answer_seven):
    if answer_seven:
        # Real age-eligible deck, not a fabricated answer or patched engine.
        for seed in range(1, 200):
            state = start_game("quiz", age_band="6-7", seed=seed, now=1.0, immersive=True, sequence=0, selection_button=2)
            ch0 = current_challenge(state)
            if ch0.answer == 7 and len(ch0.options) > 3:
                break
        else:
            pytest.fail('no real quiz question with answer 7')
    else:
        state = start_game("quiz", age_band="5-7", seed=1, now=1.0, immersive=True, sequence=0, selection_button=2)
        ch0 = current_challenge(state)
        assert ch0.answer != 7
    # The selecting key is already held, so a duplicate press is not a miss.
    state = finish_prompt(state, 1.0).state
    inherited = advance_game(state, edge='ButtonPressed', button=2, sequence=1, now=1.1)
    assert inherited.status == 'held' and inherited.state.wrong_attempts == 0
    assert inherited.state.narrowed_options == () and inherited.state.round == 0
    state = advance_game(inherited.state, edge='ButtonReleased', button=2, sequence=2, now=1.2).state
    # Account for three actual fresh misses, not an inherited selector/repeat.
    for attempt in range(1, 4):
        wrong = next(b for b in game_answer_buttons(state) if b != ch0.answer)
        seq = 2 * attempt + 1
        tr = advance_game(state, edge='ButtonPressed', button=wrong, sequence=seq, now=2.0 + attempt)
        tr_rel = advance_game(tr.state, edge='ButtonReleased', button=wrong, sequence=seq + 1, now=2.1 + attempt)
        scored = tr_rel if wrong == 7 else tr
        assert scored.status == 'retry' and scored.state.wrong_attempts == attempt
        assert scored.state.round == 0 and scored.state.challenge_index == 0
        state = finish_prompt(tr_rel.state, 2.2 + attempt).state
        assert ch0.answer in game_answer_buttons(state)
    assert state.narrowed_options == (ch0.answer,)
    assert game_answer_buttons(state) == (ch0.answer,)
    wrong = next(b for b, _ in ch0.options if b not in (7, ch0.answer))
    # Unlit taps must remain logically ignored; a solo short seven tap is no exit.
    tr1 = advance_game(state, edge='ButtonPressed', button=wrong, sequence=9, now=6.0)
    assert tr1.status == 'ignored' and tr1.state.wrong_attempts == 3
    assert tr1.state.narrowed_options == (ch0.answer,)
    s1 = advance_game(tr1.state, edge='ButtonReleased', button=wrong, sequence=10, now=6.1).state
    tr_ok = advance_game(s1, edge='ButtonPressed', button=ch0.answer, sequence=11, now=7.0)
    if ch0.answer == 7:
        assert tr_ok.status == 'exit_pending' and tr_ok.state.round == 0
        tr_ok = advance_game(tr_ok.state, edge='ButtonReleased', button=7, sequence=12, now=7.1)
    assert tr_ok.status == 'progress'
    assert tr_ok.state.challenge_index == 1 and tr_ok.state.round == 1
    assert tr_ok.state.narrowed_options == () and tr_ok.state.wrong_attempts == 0


def test_correct_quiz_answer_button_and_voice_trigger_success_wave_without_overwrite():
    async def scenario():
        app, led = _build_app()
        sid = "quiz-success"
        await app.receive_async(Event("HandsetLifted", sid, 1, 1.0, "hid", {}, "c1", 1.0), None)
        # Enter quiz directly via canonical runtime
        st = app.canonical_runtime.sessions[sid]
        eng = start_game("quiz", age_band="5-7", seed=1, now=2.0, immersive=True, sequence=0, selection_button=2)
        eng = replace_phase(eng)
        st.mode = "game_active"
        st.active_game_id = "quiz"
        st.game_engine_state = eng
        st.game_audio_stage = "playing"
        st.active_audio_id = None
        ch = current_challenge(eng)
        res = await app.receive_async(
            Event("ButtonPressed", sid, 2, 2.0, "hid", {"button_id": ch.answer}, "c2", 2.0),
            None,
        )
        await app.receive_async(
            Event("ButtonReleased", sid, 3, 2.1, "hid", {"button_id": ch.answer}, "c2r", 2.1),
            None,
        )
        assert res["reason"] == "game_progress"
        assert led.exhibition_effects.effect == "wave"
        assert led.exhibition_effects.wave_phase == "game_success"
        # Advance wave to completion and verify next question buttons land cleanly
        origin = led.exhibition_effects.started_at_monotonic or 0.0
        for step in range(1, 10):
            led.exhibition_effects.advance(origin + step * 0.1)
        assert led.exhibition_effects.effect == "idle"
        snap = led.output.snapshot()
        assert any(v == 1 for v in snap.values())
        # Now test voice answer on the next question
        st.game_audio_stage = "playing"
        st.active_audio_id = None
        st.game_engine_state = replace_phase(st.game_engine_state)
        ch2 = current_challenge(st.game_engine_state)
        res_v = await app.receive_async(
            Event("SpeechReceived", sid, 4, 3.0, "audio", {}, "c3", 3.0),
            str(ch2.answer),
        )
        assert res_v["reason"] == "game_progress"
        assert led.exhibition_effects.wave_phase == "game_success"

    def replace_phase(eng):
        from dataclasses import replace
        return replace(eng, phase="playing")

    asyncio.run(scenario())


@pytest.mark.asyncio
@pytest.mark.parametrize('safety_uncertain', [False, True])
@pytest.mark.parametrize('mic_unavailable', [False, True])
async def test_input_retry_stops_after_one_repeat_and_skips_voice_retry_when_mic_unavailable(safety_uncertain, mic_unavailable):
    from test_child_button_access import ChildHarness
    from test_onboarding_voice_slots import age_entry
    from test_live_input_safety_regression import wire_gate

    h = ChildHarness()
    try:
        await age_entry(h)  # Actual handset and owned onboarding transitions.
        st = h.state
        h.app._mic_unavailable_probe = lambda: mic_unavailable
        if safety_uncertain:
            # Native classifier wire returns an uncertain result; the real
            # safety gate—not a stub verdict—must reject even a plausible age.
            h.app.safety_classifier = wire_gate({'severity': 'none', 'confidence': .4})
            text = 'Мне шесть лет'
        else:
            # Verified but unrecognized age uses the current visual button hint.
            text = 'не уверен'
        first = await h.send('SpeechReceived', text=text)
        first_phrase = 'PHRASE_074' if safety_uncertain and not mic_unavailable else 'PHRASE_075'
        first_reason = ('exhibition_age_button_hint' if mic_unavailable else
                        'input_safety_retry' if safety_uncertain else 'exhibition_age_unrecognized')
        assert first['reason'] == first_reason
        assert [e.get('phrase_id') for e in first['outputs'] if e.get('phrase_id')] == [first_phrase]
        assert st.active_audio_id == first_phrase and st.age_years is None and st.reported_age is None
        assert st.safety_severity == 'none' and not st.support_alert_kind and not st.non_critical_alert_kind
        assert h.app.audio.commands[-1]['response_id'] == first_phrase
        assert h.app._active_audio[h.sid]['playback_lease'] == st.playback_lease
        assert st.voice_retry_count == (0 if mic_unavailable else 1)
        if not mic_unavailable:
            # Natural current terminal permits a fresh attempt, not a replay.
            await h.complete()
            second = await h.send('SpeechReceived', text=text)
            assert second['reason'] == 'exhibition_age_button_hint'
            assert [e.get('phrase_id') for e in second['outputs'] if e.get('phrase_id')] == ['PHRASE_075']
            assert st.active_audio_id == 'PHRASE_075' and st.voice_retry_count == 0
            assert st.age_years is None and st.reported_age is None
        else:
            assert not any(e.get('phrase_id') == 'PHRASE_074' for e in first['outputs'])
        # No speech retry is requested after the fallback. The seven physical
        # choices remain enabled, even during its actual owned hint playback.
        assert set(st.expected_inputs) == {*(f'button_{i}' for i in range(1, 8)), 'handset_down'}
        old = dict(h.app._active_audio[h.sid])
        assert old['content_id'] == 'PHRASE_075'
        assert (await h.button(4))['reason'] == 'exhibition_age_selected'
        assert st.age_years == 4 and st.reported_age == 4
        current = dict(h.app._active_audio[h.sid])
        assert current['playback_lease'] != old['playback_lease']
        await h.send('AudioCompleted', {**old, 'response_id': old['content_id']})
        assert h.app._active_audio[h.sid] == current and st.age_years == 4
    finally:
        await h.close()


def test_submenus_never_expose_button5_help_and_silent_hold_has_no_clear_all_flicker():
    async def scenario():
        app, led = _build_app()
        sid = "submenu-and-hold"
        # Button 6 hold step 1 and step 2 must not emit clear_all() batches (all 0s)
        await app.receive_async(Event("ButtonPressed", sid, 1, 1.0, "hid", {"button_id": 6}, "c1", 1.0), None)
        await app.receive_async(Event("SilentHoldTick", sid, 2, 2.0, "timer", {"generation": 1}, "c2", 2.0), None)
        assert not any(all(cmd.state == 0 for cmd in batch) for batch in led.output.batches)

        # Enter fixed_story_menu -> all 5 stories on 1 page, button 5 plays 5th story (not wellbeing_check)
        await app.receive_async(Event("ButtonReleased", sid, 3, 2.5, "hid", {"button_id": 6}, "c2r", 2.5), None)
        await app.receive_async(Event("HandsetLifted", sid, 4, 2.6, "hid", {}, "c2h", 2.6), None)
        st = app.canonical_runtime.sessions[sid]
        st.mode = "menu_ready"
        r_menu = await app.receive_async(Event("ButtonPressed", sid, 5, 3.0, "hid", {"button_id": 2}, "c3", 3.0), None)
        await app.receive_async(Event("ButtonReleased", sid, 6, 3.1, "hid", {"button_id": 2}, "c4", 3.1), None)
        desc = st.scene_menu_descriptor
        assert desc["buttons"] == [1, 2, 3, 4, 5, 7]
        assert "помощь" not in desc["spoken_text"].lower()
        r_story5 = await app.receive_async(Event("ButtonPressed", sid, 7, 4.0, "hid", {"button_id": 5}, "c5", 4.0), None)
        assert r_story5["reason"] == "fixed_story_started"
        assert st.mode == "fixed_story_playing"
        assert st.active_story_id == "fixed_neznayka_v1"

    asyncio.run(scenario())


def test_s2s_transfer_preserves_dialogue_history_and_reopens_capture():
    async def scenario():
        app, _ = _build_app()
        sid = "s2s-transfer"
        await app.receive_async(Event("HandsetLifted", sid, 1, 1.0, "hid", {}, "c1", 1.0), None)
        st = app.canonical_runtime.sessions[sid]
        st.mode = "bear_dialogue"
        ctx = app._bounded_dialogue_context(sid)
        ctx.history.append(("Привет", "Привет! Как дела?"))
        app.conversation_contexts[sid] = ctx

        # Open game_menu from bear_dialogue and press 7 -> returns to bear_dialogue
        r_cat = await app._receive_canonical_event(
            Event("DialogueFallback", sid, 2, 2.0, "internal", {"reason": "catalogue_request", "action": "open_catalog", "target": "games"}, "c2", 2.0),
            dialogue_fallback_authorized=True,
        )
        assert st.mode == "game_menu"
        assert st.activity_return_mode == "bear_dialogue"
        r_back = await app.receive_async(Event("ButtonPressed", sid, 3, 3.0, "hid", {"button_id": 7}, "c3", 3.0), None)
        assert r_back["reason"] == "game_menu_back"
        assert st.mode == "bear_dialogue"

        # Start word_game from bear_dialogue -> preserves suspended dialogue history, restores on exit
        app.canonical_runtime._start_game(st, "word_game", 4.0, from_dialogue=True)
        w_ctx = app._bounded_dialogue_context(sid, game_id="word_game")
        assert w_ctx._game_id == "word_game"
        assert sid in app._suspended_dialogue_contexts
        res_exit = app.canonical_runtime._game_exit(st, "word_game_finished", preserve_output=True)
        assert st.mode == "bear_dialogue"
        assert any(e.get("type") == "capture_open" for e in res_exit["effects"])
        restored = app._bounded_dialogue_context(sid)
        assert restored.history == [("Привет", "Привет! Как дела?")]

        # request_information AudioFailed in bear_dialogue still reopens capture_open
        st.dialogue_information_kind = "weather"
        st.active_audio_id = "TYPED_WEATHER"
        r_fail = await app._receive_canonical_event(
            Event("AudioFailed", sid, 5, 6.0, "audio", {
                "response_id": "TYPED_WEATHER",
                "playback_lease": st.playback_lease,
            }, "c5", 6.0),
        )
        assert r_fail["reason"] == "typed_information_finished"
        assert any(e.get("type") == "capture_open" for e in r_fail.get("outputs", []))

    asyncio.run(scenario())


def test_repeat_pattern_uses_button_7_and_lively_exit_hints():
    for band in ("4-5", "6-7"):
        eng = start_game("repeat_pattern", age_band=band, seed=1, now=1.0, immersive=True, sequence=0, selection_button=3)
        assert 7 in game_answer_buttons(eng)
    app, _ = _build_app()
    st = app.canonical_runtime._new_state("exit-hints", None)
    st.mode = "game_active"
    st.game_engine_state = start_game("quiz", age_band="5-7", seed=1, now=1.0, immersive=True, sequence=0, selection_button=2)
    q_prompt = app.canonical_runtime._game_prompt(st)
    assert "удерживай стрелочку, пока не загорятся все кнопки" in q_prompt["rules_intro"].lower()
    st.game_engine_state = start_game("free_lights", age_band="5-7", seed=1, now=1.0, immersive=True, sequence=0, selection_button=1)
    f_prompt = app.canonical_runtime._game_prompt(st)
    assert "удерживай стрелочку, пока не загорятся все кнопки" in f_prompt["exit_hint"].lower()


def test_exhibition_name_ignores_greetings_and_extracts_real_name():
    from app.foundation.canonical_contract import normalize_exhibition_name
    assert normalize_exhibition_name("привет мишка") is None
    assert normalize_exhibition_name("Привет, Мишка!") is None
    assert normalize_exhibition_name("привет мишка я вася") == "Вася"
    assert normalize_exhibition_name("Я Миша") == "Миша"
