"""Private journal observes actual application ASR/game/lease boundaries, synthetic only."""
import asyncio
from dataclasses import replace
import json
from types import SimpleNamespace

import pytest

from app.foundation.domain import PlaybackHandle
from app.foundation.game_engine import current_challenge
from app.foundation.s2s import AudioChunk, MockSpeechRecognizer, SpeechRecognizerBusyError, TurnResult
from test_contextual_game_flow import Harness as GameHarness
from test_game_audio_reminder_race import SPEECH, SILENCE, DelayedRecognizer
from test_session_journal_integration import Harness, inputs


@pytest.mark.asyncio
@pytest.mark.parametrize("pending", [False, True])
async def test_real_vad_stt_records_one_verbatim_hypothesis_before_canonical_decision(tmp_path, pending, caplog):
    h = Harness(tmp_path / "absent", "session")
    text = "Синтетическая реплика о деревьях."
    try:
        await h.turn("Начальная реплика.")
        h.app.s2s_audio.recognizer = MockSpeechRecognizer(text, .99)
        before = len(await h.events())
        result = await h.app.receive_audio_async(h.sid, SPEECH + SILENCE, 1000, wait_for_turn=not pending)
        if pending:
            assert result["pending"]
            await asyncio.gather(*tuple(h.app._audio_completions.get(h.sid, ())))
        events = (await h.events())[before:]
        hypotheses = [e for e in events if e["kind"] == "input" and e.get("source") == "voice"]
        assert len(hypotheses) == 1 and hypotheses[0]["text"] == text
        assert hypotheses[0]["recognized"] is True and hypotheses[0]["confidence"] == .99
        assert "непроверенная" in hypotheses[0]["label"]
        decision = next(e for e in events if e["kind"] == "decision" and e["action"] == "SpeechReceived")
        assert hypotheses[0]["sequence"] < decision["sequence"]
        assert not any(e.get("source") == "text" and e.get("text") == text for e in events)
        assert text not in caplog.text and text not in repr(h.app.last_canonical_event)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_collecting_frames_are_not_fake_asr_and_empty_recognition_has_no_invented_words(tmp_path):
    h = Harness(tmp_path / "absent", "session")
    try:
        await h.turn()
        before = len(await h.events())
        h.app.s2s_audio.recognizer = MockSpeechRecognizer("", .1)
        result = await h.app.receive_audio_async(h.sid, SPEECH[:512], 1000)
        assert result["audio_status"] == "collecting"
        assert len(await h.events()) == before
        await h.app.receive_audio_async(h.sid, SPEECH + SILENCE, 1001)
        hypotheses = [e for e in (await h.events())[before:] if e["kind"] == "input" and e.get("source") == "voice"]
        assert len(hypotheses) == 1 and hypotheses[0]["recognized"] is False and "text" not in hypotheses[0]
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_real_stt_failure_records_fixed_stage_reaction_without_provider_body(tmp_path, caplog):
    h = Harness(tmp_path / "absent", "session")
    class FailedRecognizer:
        async def transcribe(self, audio, cancelled):
            raise RuntimeError("PRIVATE_STT_ERROR_BODY")
    try:
        await h.turn()
        h.app.s2s_audio.recognizer = FailedRecognizer()
        await h.app.receive_audio_async(h.sid, SPEECH + SILENCE, 1000)
        events = await h.events()
        assert any(e["kind"] == "error" and e["code"] == "stt_failure" and e["stage"] == "stt"
                   and e["reaction"] == "retry_input" for e in events)
        assert "PRIVATE_STT_ERROR_BODY" not in repr(events) + caplog.text + repr(h.app.last_canonical_event)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_real_stt_busy_has_fixed_stage_reaction_and_no_fake_hypothesis(tmp_path):
    h = Harness(tmp_path / "absent", "session")
    class BusyRecognizer:
        async def transcribe(self, audio, cancelled):
            raise SpeechRecognizerBusyError()
    try:
        await h.turn()
        before = len(await h.events())
        h.app.s2s_audio.recognizer = BusyRecognizer()
        await h.app.receive_audio_async(h.sid, SPEECH + SILENCE, 1000)
        events = (await h.events())[before:]
        assert any(e["kind"] == "error" and e["code"] == "stt_busy" and e["stage"] == "stt" for e in events)
        assert not any(e["kind"] == "input" and e.get("source") == "voice" for e in events)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_actual_synthesis_queue_failure_reports_audio_pipeline_without_exception_text(tmp_path, caplog):
    h = Harness(tmp_path / "absent", "session")
    async def failed_audio(*args, **kwargs):
        raise RuntimeError("PRIVATE_AUDIO_ERROR")
    provider = h.app.bounded_s2s.tts
    while hasattr(provider, "delegate"):
        provider = provider.delegate
    provider.synthesize = failed_audio
    try:
        await h.turn()
        events = await h.events()
        assert any(e["kind"] == "error" and e["code"] == "response_audio_failed"
                   and e["stage"] == "audio_pipeline" and e["reaction"] == "safe_fallback" for e in events)
        assert "PRIVATE_AUDIO_ERROR" not in repr(events) + caplog.text
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_provider_failure_before_any_submitted_chunk_still_has_fixed_journal_error(tmp_path):
    h = Harness(tmp_path / "absent", "session")
    async def no_chunk(*args, **kwargs):
        return TurnResult((), (), True, "provider_or_validation_failure")
    h.app.bounded_s2s.run_text_turn = no_chunk
    try:
        await h.turn()
        assert any(e["kind"] == "error" and e["code"] == "provider_or_validation_failure"
                   and e["stage"] == "dialogue_response" for e in await h.events())
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_noop_button_release_is_observed_without_falsely_accepted_action(tmp_path):
    h = Harness(tmp_path / "absent", "session")
    try:
        await h.turn()
        await h.send("ButtonReleased", payload={"button_id": 3})
        events = await h.events()
        assert any(e["kind"] == "input" and e.get("edge") == "released" for e in events)
        assert any(e["kind"] == "decision" and e["action"] == "ButtonReleased" and not e["accepted"] for e in events)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_late_pending_asr_after_hangup_cannot_create_or_pollute_new_visit(tmp_path):
    h = Harness(tmp_path / "absent", "session")
    recognizer = DelayedRecognizer("Старая распознанная реплика.", resist_cancel=True)
    try:
        await h.turn()
        h.app.s2s_audio.recognizer = recognizer
        result = await h.app.receive_audio_async(h.sid, SPEECH + SILENCE, 1000, wait_for_turn=False)
        assert result["pending"]
        await asyncio.wait_for(recognizer.entered.wait(), 2)
        await h.send("HandsetPlaced")
        assert not h.app._journal_visits
        await h.send("HandsetLifted")
        h.install_dialogue()
        await h.turn("Новый визит.")
        recognizer.release.set()
        await asyncio.gather(*tuple(h.app._audio_completions.get(h.sid, ())), return_exceptions=True)
        assert "Старая распознанная реплика." not in inputs(await h.events())
        assert inputs(await h.events()) == ["Новый визит."]
    finally:
        recognizer.release.set()
        await h.close()


@pytest.mark.asyncio
async def test_game_questions_answers_outcomes_and_hint_follow_actual_game_engine(tmp_path):
    h = GameHarness()
    h.app._init_session_journal(replace(h.app.settings, session_journal_mode="session", dialogue_journal_dir=str(tmp_path)))
    try:
        await h.launch("quiz")
        sid = h.state.session_id
        challenge = current_challenge(h.state.game_engine_state)
        events = h.app._journal_snapshot(sid)["events"]
        assert any(e["kind"] == "game" and e["phase"] == "started" and e["game_name"] == "Вопросы Мишки" for e in events)
        assert any(e["kind"] == "game" and e["phase"] == "question" and challenge.prompt in e["question"]
                   and all(option in e["question"] for _, option in challenge.options) for e in events)
        wrong = next(button for button, _ in challenge.options if button != challenge.answer)
        await h.key(wrong)
        events = h.app._journal_snapshot(sid)["events"]
        assert any(e["kind"] == "game" and e["phase"] == "answer" and e["answer"] == str(wrong) for e in events)
        assert any(e["kind"] == "game" and e["phase"] == "result" and e["result"] == "incorrect" for e in events)
        if h.state.active_audio_id:
            await h.done()
        scope = h.app._game_timer_scopes[sid]
        h.clock = scope[-1] + .1
        await h.app.flush_game_timers()
        assert any(e["kind"] == "game" and e["phase"] == "hint" and e.get("hint")
                   for e in h.app._journal_snapshot(sid)["events"])
    finally:
        await h.close()
        await h.app.shutdown_identity()


@pytest.mark.asyncio
async def test_word_game_result_comes_from_explicit_accepted_word_and_completion_is_not_cancellation(tmp_path):
    h = GameHarness(band="1-3")
    h.app._init_session_journal(replace(h.app.settings, session_journal_mode="session", dialogue_journal_dir=str(tmp_path)))
    try:
        await h.launch("word_game")
        # Mishka opens with кот; each answer follows the last letter of its reply.
        for index, word in enumerate(("Трактор", "Сыр", "Соль", "Арбуз")):
            result = await h.send("SpeechReceived", text=word)
            assert result["reason"] == ("word_game_finished" if index == 3 else "word_game_turn_finished")
        events = [e for e in h.app._journal_snapshot(h.state.session_id)["events"] if e["kind"] == "game"]
        assert len([e for e in events if e["phase"] == "result" and e["result"] == "accepted"]) == 4
        assert any(e["phase"] == "completed" for e in events)
        assert all(e.get("round", 1) <= 4 for e in events)
        assert next(e for e in events if e["phase"] == "completed")["round"] == 4
        assert not any(e["phase"] == "cancelled" for e in events)
    finally:
        await h.close()
        await h.app.shutdown_identity()


@pytest.mark.asyncio
async def test_audio_capture_matches_exact_lease_without_private_metadata_in_official_lease(tmp_path):
    h = Harness(tmp_path / "absent", "session")
    try:
        await h.turn()
        h.app._register_audio_lease(h.sid, "SYNTHETIC", 7, "playback-one", "lease-one")
        owner = dict(h.app._active_audio[h.sid])
        native = PlaybackHandle(h.sid, owner["generation"], "playback-one", "lease-one", "SYNTHETIC", 7)
        handle = h.app._journal_audio_plan(h.sid, "SYNTHETIC", "Разрешённая реплика.", "generated")
        assert h.app._active_audio[h.sid] == owner and "journal" not in owner
        assert h.app._journal_audio_capture(native) is handle
        for bad in [replace(native, token=8), replace(native, generation=native.generation+1),
                    replace(native, playback_id="old"), replace(native, playback_lease="old"), replace(native, response_id="old")]:
            assert h.app._journal_audio_capture(bad) is None
        for state in ("queued", "dispatch_started", "started", "completed"):
            assert h.app._journal_audio_state(handle, state)
        assert not h.app._journal_audio_state(handle, "completed")
        assert not h.app._journal_audio_state(handle, "cancelled")
        h.app._invalidate_audio_lease(h.sid)
        assert json.dumps(owner) and "Разрешённая реплика" not in repr(h.app.last_canonical_event)
        h.app._register_audio_lease(h.sid, "SYNTHETIC", 8, "playback-two", "lease-two")
        old = h.app._journal_audio_plan(h.sid, "SYNTHETIC", "Будет отменено.", "generated")
        h.app._invalidate_audio_lease(h.sid)
        assert old["states"] == {"cancelled"}
        pending = h.app._journal_audio_plan(h.sid, "SYNTHETIC", "Не началось.", "generated")
        await h.send("HandsetPlaced")
        assert pending["states"] == {"cancelled"} and not h.app._journal_audio_state(pending, "started")
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_explicit_private_provenance_keeps_phases_but_never_copies_payload_or_error_repr(tmp_path):
    h = Harness(tmp_path / "absent", "session")
    try:
        await h.turn()
        handle = h.app._journal_audio_plan(h.sid, "TYPED_CARD_DOCTORS", "PRIVATE_CARD_CANARY", "generated", private=True)
        assert h.app._journal_audio_state(handle, "started")
        assert h.app._journal_audio_state(handle, "completed")
        events = await h.events()
        record = next(e for e in events if e.get("response_id") == handle["response_id"] and e["kind"] == "output")
        assert "text" not in record and "Личная" in record["label"]
        assert "PRIVATE_CARD_CANARY" not in repr(events) + repr(h.app.last_canonical_event) + repr(h.app.publisher.events)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_same_visit_stale_turn_can_cancel_only_its_known_audio_without_accepting_late_text(tmp_path):
    h = Harness(tmp_path / "absent", "session")
    live = [True]
    try:
        visit = h.app._journal_visit(h.sid)
        observe = h.app._journal_output_observer(h.sid, visit, lambda: live[0])
        event = {"session_id": h.sid, "turn_id": "old-turn", "token": 1, "chunk_index": 0,
                 "text": "Уже запланированная реплика."}
        observe({**event, "state": "planned"})
        observe({**event, "state": "dispatch_started"})
        live[0] = False  # Same open visit, but a barge-in/new revision owns the turn.
        observe({**event, "chunk_index": 1, "state": "planned", "text": "LATE_TEXT_CANARY"})
        observe({**event, "state": "completed"})
        observe({**event, "state": "failed"})
        observe({**event, "chunk_index": 9, "state": "cancelled"})
        observe({**event, "state": "cancelled"})
        observe({**event, "state": "cancelled"})
        events = await h.events()
        assert [e["state"] for e in events if e["kind"] == "playback"] == ["dispatch_started", "cancelled"]
        assert len([e for e in events if e["kind"] == "output"]) == 1
        assert not any(e["kind"] == "error" for e in events)
        assert "LATE_TEXT_CANARY" not in repr(events) and not visit["audio"]
        h.app._end_journal_visit(h.sid)
        new = h.app._journal_visit(h.sid)
        observe({**event, "state": "cancelled"})
        observe({**event, "state": "planned"})
        assert new is not visit and h.app._journal_snapshot(h.sid)["events"][0]["state"] == "started"
        assert len(h.app._journal_snapshot(h.sid)["events"]) == 1 and not new["audio"]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("matching_asset", [True, False])
async def test_recorded_phrase_plan_and_matching_browser_lifecycle_share_exact_private_binding(tmp_path, matching_asset):
    h = Harness(tmp_path / "absent", "session")
    try:
        visit = h.app._journal_visit(h.sid)
        state = h.app.canonical_runtime.sessions[h.sid]
        asset = h.app.voice_manifest.resolve("PHRASE_079")
        state.active_audio_id, state.playback_lease = "PHRASE_079", "browser-recorded-lease"
        asset_path = str(asset["asset_path"]) if matching_asset else "unverified-recorded.wav"
        handle = h.app._play_owned_audio(h.sid, "PHRASE_079", asset_path, 1,
                                         {"playback_lease": state.playback_lease})
        captured = h.app._journal_audio_capture(handle)
        assert captured is not None
        kwargs = dict(session_id=h.sid, generation=handle.generation,
                      playback_id=handle.playback_id, playback_lease=handle.playback_lease)
        before = list(h.app._journal_snapshot(h.sid)["events"])
        assert not h.app._mark_audio_effect_lifecycle(handle.response_id, "playing", **{**kwargs, "playback_id": "stale"})
        assert h.app._journal_snapshot(h.sid)["events"] == before
        for phase in ("queued", "playing", "finished"):
            assert h.app._mark_audio_effect_lifecycle(handle.response_id, phase, **kwargs)
        events = h.app._journal_snapshot(h.sid)["events"]
        output = next(e for e in events if e["kind"] == "output")
        assert output["source"] == "recorded"
        if matching_asset:
            assert output["text"] == asset["transcript"]
        else:
            assert "text" not in output and "недоступен" in output["label"]
        assert [e["state"] for e in events if e["kind"] == "playback"] == ["queued", "dispatch_started", "completed"]
        assert not visit["audio"] and "journal" not in h.app._active_audio[h.sid]
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_long_recorded_story_keeps_verified_title_without_inventing_a_transcript(tmp_path):
    h = Harness(tmp_path / "absent", "session")
    try:
        h.app._journal_visit(h.sid)
        story = h.app.canonical_runtime.stories.get_verified("fixed_aibolit_v1")
        assert story and "exact_text_file" not in story
        h.app._play_owned_audio(h.sid, "fixed_aibolit_v1", story["audio_file"], 1, {"playback_lease": "story-lease"})
        output = next(e for e in h.app._journal_snapshot(h.sid)["events"] if e["kind"] == "output")
        assert "text" not in output and story["display_title"] in output["label"]
        assert "недоступен" in output["label"] and output["source"] == "recorded"
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("slot,game", [(1, "free_lights"), (2, "catch_light"),
    (3, "repeat_pattern"), (4, "find_pair"), (5, "press_together")])
async def test_actual_silent_game_entry_records_its_current_light_task_and_updated_catch_target(tmp_path, slot, game):
    h = GameHarness(mode="root_menu")
    h.state.handset = "down"
    h.state.interaction_route = "panel"  # Silent visits use the accepted panel-start route.
    h.app._init_session_journal(replace(h.app.settings, session_journal_mode="session", dialogue_journal_dir=str(tmp_path)))
    try:
        await h.key(1)
        await h.key(slot)
        engine = h.state.game_engine_state
        assert h.state.mode == "game_active" and engine.game_id == game
        tasks = [e for e in h.app._journal_snapshot(h.state.session_id)["events"]
                 if e["kind"] == "game" and e["phase"] == "question"]
        assert tasks and all(e.get("label") == "Световое задание" for e in tasks)
        assert tasks[-1]["round"] == engine.round + 1
        if game == "catch_light":
            assert str(engine.target) in tasks[-1]["question"]
            await h.key(engine.target)
            current = h.state.game_engine_state
            assert current.round > engine.round and current.target != engine.target
            tasks = [e for e in h.app._journal_snapshot(h.state.session_id)["events"]
                     if e["kind"] == "game" and e["phase"] == "question"]
            assert str(current.target) in tasks[-1]["question"] and tasks[-1]["round"] == current.round + 1
            events = h.app._journal_snapshot(h.state.session_id)["events"]
            answers = [e for e in events if e["kind"] == "game" and e["phase"] in {"answer", "result"}]
            assert answers and all(e["round"] == engine.round + 1 for e in answers)
            rejected = await h.send("SpeechReceived", text="один")
            assert rejected["reason"] == "voice_handset_required"
            assert [e for e in h.app._journal_snapshot(h.state.session_id)["events"]
                    if e["kind"] == "game" and e["phase"] in {"answer", "result"}] == answers
            # After the first catch, an owned movement precedes the age-policy
            # reminder. That movement is a new task, never an answer or hint.
            sid = h.state.session_id
            events = h.app._journal_snapshot(sid)["events"]
            before_hop = len(events)
            scope = h.app._game_timer_scopes[sid]
            assert scope[-1] == current.hop_at < current.hint_deadline
            h.clock = scope[-1] + .1
            result = await h.app.flush_game_timers()
            assert len(result) == 1 and result[0]["reason"] == "game_light_hop"
            moved = h.state.game_engine_state
            assert moved.round == current.round and moved.run_id == current.run_id
            assert moved.target != current.target and moved.hints_emitted == current.hints_emitted
            movement = [e for e in h.app._journal_snapshot(sid)["events"][before_hop:] if e["kind"] == "game"]
            assert [(e["phase"], e.get("question"), e["round"]) for e in movement] == [
                ("question", f"Нажми кнопку {moved.target}.", moved.round + 1)]
            assert await h.app._fire_game_timer(sid, scope) is None

            # The next real timer owns the actual reminder for the *current*
            # target. The pre-hop button is no longer the suggested answer.
            before_hint = len(h.app._journal_snapshot(sid)["events"])
            hint_scope = h.app._game_timer_scopes[sid]
            assert hint_scope != scope and hint_scope[-1] == moved.hint_deadline
            h.clock = hint_scope[-1] + .1
            result = await h.app.flush_game_timers()
            assert len(result) == 1 and result[0]["reason"] == "game_wait_hint"
            after_hint = h.state.game_engine_state
            assert after_hint.target == moved.target and after_hint.round == moved.round
            assert after_hint.hints_emitted == moved.hints_emitted + 1
            hints = [e for e in h.app._journal_snapshot(sid)["events"][before_hint:] if e["kind"] == "game"]
            assert [(e["phase"], e.get("hint"), e["round"]) for e in hints] == [
                ("hint", f"Нажми кнопку {moved.target}.", moved.round + 1)]
            assert await h.app._fire_game_timer(sid, hint_scope) is None
            assert [e for e in h.app._journal_snapshot(sid)["events"]
                    if e["kind"] == "game" and e["phase"] in {"answer", "result"}] == answers
        elif game == "repeat_pattern":
            assert all(str(button) in tasks[-1]["question"] for button in engine.pattern)
    finally:
        await h.close()
        await h.app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize("duration,consumed", [(.01, True), (.6, False)])
async def test_quiz_seven_is_an_answer_only_when_its_short_release_actually_consumes_it(tmp_path, duration, consumed):
    h = GameHarness(band="6-7")
    h.app._init_session_journal(replace(h.app.settings, session_journal_mode="session", dialogue_journal_dir=str(tmp_path)))
    try:
        await h.launch("quiz")
        engine = h.state.game_engine_state
        index = next(i for i, challenge in enumerate(engine.deck) if challenge.answer == 7)
        h.state.game_engine_state = replace(engine, challenge_index=index)
        before = len(h.app._journal_snapshot(h.state.session_id)["events"])
        await h.send("ButtonPressed", {"button_id": 7})
        assert not any(e["kind"] == "game" and e["phase"] in {"answer", "result"}
                       for e in h.app._journal_snapshot(h.state.session_id)["events"][before:])
        h.clock += duration
        await h.send("ButtonReleased", {"button_id": 7})
        answers = [e for e in h.app._journal_snapshot(h.state.session_id)["events"][before:]
                   if e["kind"] == "game" and e["phase"] == "answer"]
        assert bool(answers) is consumed
        if consumed:
            assert len(answers) == 1 and answers[0]["answer"] == "7" and answers[0]["round"] == engine.round + 1
    finally:
        await h.close()
        await h.app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize("personalized", [False, True])
async def test_typed_initiative_offer_keeps_ordinary_text_with_or_without_a_name(tmp_path, personalized):
    h = Harness(tmp_path / "absent", "session")
    try:
        h.app._journal_visit(h.sid)
        state = h.app.canonical_runtime.sessions[h.sid]
        if personalized:
            state.display_name = "СинтетическоеИмя"
        h.app.audio.play_pcm_owned = lambda handle, audio: None
        text = "Синтетическое предложение игры."
        h.app._play_typed_audio(h.sid, AudioChunk((.01,) * 100, 1000, 1),
            {"content_id": "INITIATIVE_OFFER", "playback_lease": "initiative-lease"}, 1, journal_text=text)
        output = next(e for e in h.app._journal_snapshot(h.sid)["events"] if e["kind"] == "output")
        assert output["text"] == text
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("response_id", ["PERSONAL_WELCOME", "NAME_CONFIRMATION", "NAME_ANSWER", "AGE_ACCEPTED"])
async def test_known_approved_ordinary_name_text_is_visible_but_unknown_text_is_never_invented(tmp_path, response_id):
    h = Harness(tmp_path / "absent", "session")
    try:
        h.app._journal_visit(h.sid)
        h.app.canonical_runtime.sessions[h.sid].display_name = "Синтетик"
        text = "Синтетик, привет!"
        known = h.app._journal_audio_plan(h.sid, response_id, text, "generated")
        unknown = h.app._journal_audio_plan(h.sid, response_id, None, "generated")
        private = h.app._journal_audio_plan(h.sid, response_id, "PRIVATE_SOURCE_CANARY", "generated", private=True)
        rows = {e["response_id"]: e for e in h.app._journal_snapshot(h.sid)["events"] if e["kind"] == "output"}
        assert rows[known["response_id"]]["text"] == text
        assert "text" not in rows[unknown["response_id"]] and "недоступен" in rows[unknown["response_id"]]["label"]
        assert "text" not in rows[private["response_id"]] and "PRIVATE_SOURCE_CANARY" not in repr(rows)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("response_id,public", [("TYPED_CARD_DOCTORS", False),
    ("TYPED_SCHEDULE", False), ("TYPED_SCHEDULE", True)])
async def test_typed_clinical_provenance_keeps_values_hidden_without_tainting_the_visit(tmp_path, response_id, public):
    h = Harness(tmp_path / "absent", "session")
    try:
        h.app._journal_visit(h.sid)
        state = h.app.canonical_runtime.sessions[h.sid]
        state.display_name = "Синтетик"
        state.active_audio_id, state.playback_lease = response_id, "typed-provenance"
        h.app.audio.play_pcm_owned = lambda handle, audio: None
        text = "Точного плана у меня пока нет." if public else "PRIVATE_CLINICAL_CANARY"
        h.app._play_typed_audio(h.sid, AudioChunk((.01,) * 100, 1000, 1),
            {"content_id": response_id, "playback_lease": state.playback_lease, "_schedule_public": public},
            1, journal_text=text)
        output = next(e for e in h.app._journal_snapshot(h.sid)["events"] if e["kind"] == "output")
        if public:
            assert output["text"] == text and h.app._journal_private_output(h.sid) is False
        else:
            assert "text" not in output and "PRIVATE_CLINICAL_CANARY" not in repr(output)
            assert h.app._journal_private_output(h.sid) is True
        h.app._invalidate_audio_lease(h.sid)
        assert h.app._journal_private_output(h.sid) is False and state.display_name
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_quiet_repeat_timer_hint_is_evidenced_by_hint_counter_not_initial_demonstration(tmp_path):
    h = GameHarness(mode="root_menu")
    h.state.handset, h.state.interaction_route = "down", "panel"
    h.app._init_session_journal(replace(h.app.settings, session_journal_mode="session", dialogue_journal_dir=str(tmp_path)))
    try:
        await h.key(1)
        await h.key(3)
        for _ in range(16):
            if h.state.game_engine_state.phase == "playing":
                break
            scope = h.app._game_timer_scopes[h.state.session_id]
            h.clock = scope[-1] + .01
            await h.app.flush_game_timers()
        engine = h.state.game_engine_state
        assert engine.phase == "playing" and engine.hints_emitted == 0
        assert not any(e["kind"] == "game" and e["phase"] == "hint" for e in h.app._journal_snapshot(h.state.session_id)["events"])
        scope = h.app._game_timer_scopes[h.state.session_id]
        h.clock = scope[-1] + .01
        await h.app.flush_game_timers()
        assert h.state.game_engine_state.hints_emitted == 1
        hints = [e for e in h.app._journal_snapshot(h.state.session_id)["events"] if e["kind"] == "game" and e["phase"] == "hint"]
        assert len(hints) == 1 and hints[0]["label"] == "Световая подсказка"
        assert all(str(button) in hints[0]["hint"] for button in engine.pattern)
    finally:
        await h.close()
        await h.app.shutdown_identity()


@pytest.mark.asyncio
async def test_last_quiz_answer_and_result_precede_game_completion_in_the_same_transition(tmp_path):
    h = GameHarness()
    h.app._init_session_journal(replace(h.app.settings, session_journal_mode="session", dialogue_journal_dir=str(tmp_path)))
    try:
        await h.launch("quiz")
        engine = h.state.game_engine_state
        h.state.game_engine_state = replace(engine, rounds=1)
        before = len(h.app._journal_snapshot(h.state.session_id)["events"])
        await h.key(current_challenge(engine).answer)
        events = [e for e in h.app._journal_snapshot(h.state.session_id)["events"][before:]
                  if e["kind"] == "game" and e["phase"] in {"answer", "result", "completed"}]
        assert [e["phase"] for e in events] == ["answer", "result", "completed"]
        assert all(e["round"] == 1 for e in events)
    finally:
        await h.close()
        await h.app.shutdown_identity()
