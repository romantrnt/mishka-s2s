"""Panel voice/media requires the lifted handset; providers remain mocked."""
import json
import pytest

from app.foundation.domain import Event
from app.foundation.events import EventValidationError, parse_event
from test_contextual_game_flow import Model
from test_browser_private_pcm import Socket, drain
from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE
from test_panel_session_actions import PanelStand


async def dialogue(h):
    await h.control("start")
    await h.menu()
    await h.simulator.action({"action": "handset", "state": "up"})
    await h.key(6)
    while "stand" in h.app._active_audio:
        await h.done()
    assert h.state.mode == "bear_dialogue" and h.state.handset == "up"


@pytest.mark.asyncio
async def test_actual_browser_pcm_vad_stt_semantic_dialogue_works_after_handset_lift(tmp_path):
    h = PanelStand(tmp_path)
    recognizer = DelayedRecognizer("Как дела?")
    recognizer.release.set()
    model = Model("<say>Я рад тебя слышать.</say>")
    h.app.bounded_s2s.llm = model
    h.app.s2s_audio.recognizer = recognizer
    try:
        await dialogue(h)
        assert h.stand._interaction_audio_accepting()
        assert h.app.sessions.get("stand").handset_up
        assert h.stand.panel_snapshot()["simulator"]["microphone"]["eligible"]
        checked = []
        original = h.app.safety_classifier.classify
        async def classify(text, **kwargs):
            checked.append(text)
            return await original(text, **kwargs)
        h.app.safety_classifier.classify = classify
        result = await h.stand.inject_pcm(SPEECH + SILENCE, 16000, flush_silence=False)
        assert result["reason"] == "dialogue_turn", result
        assert recognizer.calls == 1 and checked == ["Как дела?"] and len(model.calls) == 1
        prompt = model.calls[0][0]["content"]
        context = json.loads(next(line.removeprefix("RUNTIME_CONTEXT_DATA=")
                                  for line in prompt.splitlines() if line.startswith("RUNTIME_CONTEXT_DATA=")))
        assert context["handset"] == "up" and context["interaction_active"] is True
        assert context["interaction_route"] == "panel"
        assert h.state.handset == "up" and h.app.sessions.get("stand").handset_up
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("seed", [0,2,8,19])
async def test_word_game_natural_finish_restores_one_caller_after_handset_lift(tmp_path,seed):
    h = PanelStand(tmp_path)
    from app.foundation import word_game
    model=Model('<action type="offer_game" game_id="word_game"/>')
    h.app.bounded_s2s.llm=model
    try:
        await dialogue(h)
        h.state.word_deck_seed=seed
        await h.stand.inject("text", {"text": "Расскажи, как живёт лиса"})
        assert h.state.pending_game_offer == "word_game"
        await h.done()
        await h.key(1)
        while "stand" in h.app._active_audio:
            await h.done()
        assert h.state.active_game_id == "word_game" and h.state.game_audio_stage == "playing"
        caller = h.app._game_callers["stand"]["context"]
        limit = h.app._canonical_audio_context("stand").max_turns
        engine=h.state.game_engine_state
        band=engine.age_band
        chain=h.app._bounded_dialogue_context("stand",game_id="word_game")._word_state
        assert chain==word_game.opening_state(engine.word_opener)
        assert 0<limit<=engine.rounds
        # Follow the actual opening and each required letter, not the
        # historical fixed кот→Трактор path. The public word bank is a
        # deterministic pool of synthetic player answers, not dialogue data.
        def has_reply(word,used):
            letter=word_game.next_letter(word)
            return any(word_game.spelling(reply).startswith(letter)
                       and word_game.spelling(reply) not in (*used,word_game.spelling(word))
                       and word_game.noun(reply,band)[1] is None
                       for reply in word_game.WORDS)
        for i in range(1,limit+1):
            chain=h.app.conversation_contexts["stand"]._word_state
            heard=chain.pending or chain
            word=next(w for w in word_game.WORDS
                      if word_game.spelling(w).startswith(heard.required)
                      and word_game.spelling(w) not in heard.used
                      and word_game.noun(w,band)[1] is None
                      and (i==limit or has_reply(w,heard.used)))
            await h.stand.inject("text", {"text": word})
            if i < limit:
                assert h.state.game_engine_state.round == i
                assert h.state.game_engine_state.run_id==engine.run_id
                assert h.app.conversation_contexts["stand"] is not caller
        assert len(model.calls)==1
        assert h.state.dialogue_memory.last_game["completed_rounds"] == limit
        assert h.state.mode == "bear_dialogue" and not h.app._game_callers
        assert h.app.conversation_contexts["stand"] is caller
        assert h.state.handset == "up" and h.state.interaction_route == "panel"
        await h.key(7)
        assert h.state.mode == "root_menu"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_fixed_story_menu_selection_and_back_use_current_owned_media_after_lift(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.menu()
        await h.simulator.action({"action": "handset", "state": "up"})
        writer = Socket()
        assert await h.stand.hub.connect(writer)
        h.app.audio._private_available = h.stand._browser_private_pcm_available
        await h.key(2)
        await drain(h.stand)
        old = dict(h.app._active_audio["stand"])
        frames = [message for message in writer.messages if message["type"] == "audio_pcm_output"]
        assert frames[0]["first"] and frames[-1]["final"]
        assert all(frame["playback"]["playback_lease"] == old["playback_lease"] for frame in frames)
        selected = h.state.scene_menu_descriptor["items"][0]
        await h.key(selected["slot"])
        assert h.state.mode == "fixed_story_playing" and h.state.active_story_id == selected["id"]
        assert h.state.handset == "up"
        await h.key(7)
        current = dict(h.app._active_audio["stand"])
        await h.done(old)
        assert h.state.mode == "fixed_story_choice_wave"
        assert h.state.active_audio_id == "PHRASE_066"
        assert h.app._active_audio["stand"] == current
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_untrusted_session_and_skip_events_cannot_bypass_scoped_actions(tmp_path):
    h = PanelStand(tmp_path)
    try:
        for kind in ("SessionStarted", "InterviewSkipped"):
            with pytest.raises(EventValidationError):
                parse_event({"type": kind}, "stand", 1)
            result = await h.app.receive_async(Event(kind, "stand", 1, 1., "forged", {}, kind))
            assert result["reason"] == "session_action_untrusted"
        assert h.state is None and not h.app._active_audio
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_start_and_skip_are_real_activity_but_rejected_replays_do_not_extend_120(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        owner = h.app._engagement_owners["stand"]
        nonce = owner["nonce"]
        assert owner["wait"]==120 and owner["stage"] is None
        first_deadline=owner["deadline"]
        h.harness.clock.advance(1)
        await h.control("start")
        assert h.app._engagement_owners["stand"] is owner and owner["nonce"] == nonce
        assert owner["deadline"]==first_deadline
        await h.menu()
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.key(6)
        while "stand" in h.app._active_audio:
            await h.done()
        owner = h.app._engagement_owners["stand"]
        assert owner["wait"]==60 and owner["stage"]=="chat"
        deadline, nonce = owner["deadline"], owner["nonce"]
        epoch=h.app._session_epochs.get("stand",0)
        assert (await h.control("skip_interview"))["reason"] == "interview_skip_unavailable"
        assert (await h.control("start"))["reason"] == "interaction_already_started"
        assert (owner["deadline"], owner["nonce"]) == (deadline, nonce)
        h.harness.clock.advance(deadline - h.app.monotonic_now() - .01)
        assert await h.app.expire_engagement_sessions() == []
        h.harness.clock.advance(.02)
        assert (await h.app.expire_engagement_sessions())[0]["reason"] == "dialogue_idle_menu"
        assert not h.state.interaction_idle and h.state.mode=="root_menu"
        assert h.state.interaction_open and h.app._session_epochs.get("stand",0)==epoch
        home=h.app._engagement_owners["stand"]
        assert home is not owner and home["nonce"]!=nonce and home["stage"]=="home"
        assert home["wait"]==60
        deadline,nonce=home["deadline"],home["nonce"]
        assert deadline-h.app.monotonic_now()==pytest.approx(60)
        if h.state.active_audio_id:
            assert h.state.active_audio_id=="SECTION_ROOT"
            await h.done()
        assert h.app._engagement_owners["stand"] is home
        assert home["deadline"]==deadline
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"]==list(range(1,8))
        assert not h.state.interaction_idle
        assert (await h.control("skip_interview"))["reason"]=="interview_skip_unavailable"
        assert (await h.control("start"))["reason"]=="interaction_already_started"
        assert (home["deadline"],home["nonce"])==(deadline,nonce)
        h.harness.clock.advance(deadline-h.app.monotonic_now()-.01)
        assert await h.app.expire_engagement_sessions()==[]
        h.harness.clock.advance(.02)
        assert (await h.app.expire_engagement_sessions())[0]["reason"]=="interaction_idle"
        assert h.state.interaction_idle and h.state.mode=="root_menu"
        assert h.app._session_epochs.get("stand",0)==epoch+1
        assert not h.app._active_audio and not h.stand._interaction_audio_accepting()
        assert not any(h.stand.lighting_output.snapshot().values())
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_playing_public_story_is_busy_and_pause_has_its_own_120_wait(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.control("start")
        await h.menu()
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.key(2)
        await h.key(h.state.scene_menu_descriptor["items"][0]["slot"])
        assert h.state.mode == "fixed_story_playing"
        h.harness.clock.advance(400)
        assert await h.app.expire_engagement_sessions() == []
        assert h.state.mode == "fixed_story_playing"
        result = await h.key(6)
        assert result["reason"] == "story_pause_requested"
        assert h.state.active_audio_id == "PHRASE_062"
        await h.done()
        assert h.state.mode == "story_paused"
        deadline = h.app._engagement_owners["stand"]["deadline"]
        h.harness.clock.advance(deadline - h.app.monotonic_now())
        assert (await h.app.expire_engagement_sessions())[0]["reason"] == "interaction_idle"
        assert h.state.mode == "root_menu" and h.state.handset == "up"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_max_absolute_authorization_still_expires_during_panel_down(tmp_path):
    h = PanelStand(tmp_path, identity=True)
    try:
        await h.ready()
        deadline = h.state.identity_expires_monotonic
        await h.control("start")
        assert h.state.identity_ready_deadline is None
        assert h.state.identity_expires_monotonic == deadline
        h.harness.clock.advance(deadline - h.app.monotonic_now() + .01)
        result = await h.app.expire_identity_leases()
        assert result[0]["reason"] == "identity_expired"
        assert not h.state.interaction_open and not h.app._canonical_profiles
        assert not h.app._active_audio and h.state.handset == "down"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_panel_down_pcm_never_reaches_recognizer_and_old_owner_cannot_cross_lift(tmp_path):
    h = PanelStand(tmp_path)
    recognizer = DelayedRecognizer("Открой сказки")
    recognizer.release.set()
    h.app.s2s_audio.recognizer = recognizer
    try:
        await h.control("start")
        guard = h.stand._audio_owner_guard("stand")
        assert not h.stand._interaction_audio_accepting()
        assert not h.stand.panel_snapshot()["simulator"]["microphone"]["eligible"]
        result = await h.stand.inject_pcm(SPEECH + SILENCE, 16000, flush_silence=False)
        assert result["reason"] == "audio_not_listening"
        assert recognizer.calls == 0 and not h.app._active_audio
        await h.simulator.action({"action": "handset", "state": "up"})
        assert not guard()
        stale = await h.stand.inject_pcm(SPEECH + SILENCE, 16000, flush_silence=False, _ingress_guard=guard)
        assert stale["reason"] == "stale_session_generation"
        assert recognizer.calls == 0 and h.state.mode == "menu_ready"
    finally:
        await h.close()
