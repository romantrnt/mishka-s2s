"""Contextual LLM story generation: RAM-only session motifs, profile hints, switches & honest fallback."""
from __future__ import annotations

import asyncio
import json
import re
import time
from dataclasses import replace

import pytest

from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.personal_story import (
    DURATION_BOUNDS,
    STORY_ID,
    PersonalStoryService,
    extract_story_context_hint,
    parse_story_topic_request,
    story_messages,
)
from app.foundation.s2s import AudioChunk, CachedTTSProvider, OllamaLLMProvider, PassthroughVoiceProvider
from app.foundation.stand import build_application
from app.foundation.story_context import StoryBackendContract, StoryContextReceipt
from app.foundation.validation import AsyncResponseValidator
from test_personal_story_service import PLOT_SENTENCES, Mini, story_text


async def _verified_contract(url: str, model: str):
    digest = "a" * 64
    receipt = StoryContextReceipt(
        url, model, digest, "0.40.11", 16384, 2048, time.time() + 300,
        truncate_false_verified=True, shift_false_verified=True,
    )
    c = StoryBackendContract(receipt)

    async def metadata(path: str):
        return (
            {"version": "0.40.11"} if path == "/api/version"
            else {"models": [{"name": model, "digest": digest, "runner": "llamacpp", "context_length": 16384}]}
        )

    c._metadata = metadata
    await c.refresh()
    return c


async def _make_verified_app():
    app, *_ = build_application(settings=Settings(profile="mock", runtime_mode="clinical"))
    app._owned_menu_voice_capable = lambda: False
    url, model = "http://127.0.0.1:11434", "qwen3:14b"
    contract = await _verified_contract(url, model)
    llm = OllamaLLMProvider(url, model, 20, story_backend_contract=contract)
    mini = Mini()
    captured_prompts: list[list[dict[str, str]]] = []
    block_event: asyncio.Event | None = None
    entered_event = asyncio.Event()

    async def fake_stream_story(messages, token, cancelled, *, age_band=None):
        captured_prompts.append(messages)
        entered_event.set()
        if block_event is not None:
            await block_event.wait()
        if cancelled():
            return
        band = age_band or "3-5"
        count = 5 if band == "1-3" else 10 if band in {"5-7", "6-7"} else 7
        plot = {
            "setting": " ".join(PLOT_SENTENCES[0][:count]),
            "problem": " ".join(PLOT_SENTENCES[1][:count]),
            "attempt": " ".join(PLOT_SENTENCES[2][:count]),
            "resolution": " ".join(PLOT_SENTENCES[3][:count]),
        }
        yield json.dumps({
            "title": "Лесная прогулка",
            "plot": plot,
            "age_band": band,
            "estimated_duration_sec": DURATION_BOUNDS[band][0],
            "safety_tags": ["safe"],
            "ending_state": "safe_resolved",
        }, ensure_ascii=False)

    llm.stream_story = fake_stream_story
    llm.stream_story_for_age = fake_stream_story

    async def synth(text, token, cancelled):
        return AudioChunk((0.05,) * 24000 * 3 * max(1,len(re.findall(r'[.!?]+',text))), 24000, token)

    app.bounded_s2s.llm = llm
    while isinstance(app.bounded_s2s.tts, CachedTTSProvider):
        app.bounded_s2s.tts = app.bounded_s2s.tts.delegate
    app.bounded_s2s.tts.synthesize = synth
    app.bounded_s2s.voice = PassthroughVoiceProvider()
    app.bounded_s2s.response_validator = AsyncResponseValidator(mini=mini)
    app.bounded_s2s.config = replace(app.bounded_s2s.config, max_turn_seconds=60.0)
    seq = {"n": 0}

    async def send(kind, payload=None, text=None):
        seq["n"] += 1
        ev = Event(kind, "story-ctx", seq["n"], float(seq["n"]), "test", payload or {}, str(seq["n"]), float(seq["n"]))
        return await app.receive_async(ev, text) if text is not None else await app.receive_async(ev)

    def set_block(ev: asyncio.Event | None):
        nonlocal block_event
        block_event = ev

    return app, send, captured_prompts, entered_event, set_block


def test_story_context_sanitization_excludes_clinical_and_keeps_motifs():
    assert extract_story_context_hint("Я очень люблю рыжих сов") == ("рыжих сов", False)
    assert extract_story_context_hint("Лучше про звёздочку") == ("звёздочку", True)
    assert extract_story_context_hint("Придумай сказку про динозавра") == ("динозавра", True)
    # Medical / clinical / safety hints must never pollute creative story memory
    assert extract_story_context_hint("Мне больно и я люблю врача") is None
    assert extract_story_context_hint("У меня приём в пятом кабинете") is None
    assert extract_story_context_hint("Я боюсь уколов") is None

    assert parse_story_topic_request("Что угодно неизвестное", allow_bare=True) is None
    assert parse_story_topic_request("Придумай сказку про белую сову", require_invent=True) == ("лес", "белую сову")
    assert parse_story_topic_request("Лучше про ракету", require_switch=True) == ("космос", "ракету")


def test_story_messages_keeps_base_contract_and_injects_safe_context():
    base = story_messages("лес", "3-5", ())
    assert "estimated_duration_sec must be a JSON integer from 60 to 100" in base[0]["content"]
    assert "session_context" not in base[0]["content"]

    enriched = story_messages(
        "лес", "3-5", (),
        custom_topic="белую сову",
        session_context=["рыжий кот", "болит голова в кабинете"],
        profile_hints={"display_name": "Саша", "interests": ["космос", "врач"]},
    )[0]["content"]
    assert "белую сову" in enriched
    assert "рыжий кот" in enriched
    assert "Саша" in enriched
    brief = json.loads(enriched.split('Brief: ', 1)[1])
    assert all(marker not in json.dumps(brief, ensure_ascii=False) for marker in ('болит', 'кабинет', 'врач'))


@pytest.mark.asyncio
async def test_session_context_from_dialogue_and_button4_flows_into_real_llm_and_clears():
    app, send, captured, _, _ = await _make_verified_app()
    try:
        app.bounded_s2s.llm.generate = None  # Use story streaming test directly via recorded session state
        await send("HandsetLifted")
        state = app.canonical_runtime.sessions["story-ctx"]
        state.display_name = "Милана"
        state.profile_status = "identified"
        state.interests = ["поезда", "врач"]

        # Capture safe motifs from bear_dialogue & support_intake while filtering clinical turns
        await send("ButtonPressed", {"button_id": 6})
        state.dialogue_memory.story_context_notes.extend(["зелёный дракончик"])
        from app.foundation.personal_story import record_story_context_hint
        assert record_story_context_hint(state, "У меня дома живёт белый кролик") == "белый кролик"
        assert record_story_context_hint(state, "У меня болит рука перед кабинетом") is None

        await send("ButtonPressed", {"button_id": 7})
        await send("ButtonPressed", {"button_id": 3})
        await send("ButtonReleased", {"button_id": 3})
        res = await send("SpeechReceived", {}, "Придумай сказку про белую сову")
        assert res["reason"] == "personal_story_ready"
        assert state.mode == "personal_story_playing"
        assert len(captured) == 1
        prompt_text = captured[0][0]["content"]
        assert "зелёный дракончик" in prompt_text
        assert "белый кролик" in prompt_text
        assert "Милана" in prompt_text
        brief = json.loads(prompt_text.split('Brief: ', 1)[1])
        # Transport is a permitted canonical category. Clinical labels and
        # the raw profile strings must not leak into the creative prompt.
        assert brief['profile_hints'] == {'listener_name': 'Милана', 'interests': ['cars']}
        assert 'поезда' not in json.dumps(brief, ensure_ascii=False)
        assert all(marker not in json.dumps(brief, ensure_ascii=False) for marker in ('врач', 'болит'))

        # SessionReset scrubs RAM-only story context completely
        await send("SessionReset", {}, text=None)
        app.canonical_runtime.reset("story-ctx")
        assert app.canonical_runtime.sessions.get("story-ctx") is None or app.canonical_runtime.sessions["story-ctx"].dialogue_memory.story_context_notes == []
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
async def test_voice_custom_topic_and_theme_switch_cancel_inflight_generation():
    app, send, captured, entered, set_block = await _make_verified_app()
    try:
        await send("HandsetLifted")
        await send("ButtonPressed", {"button_id": 3})
        await send("ButtonReleased", {"button_id": 3})
        blocker = asyncio.Event()
        set_block(blocker)

        task = asyncio.create_task(send("SpeechReceived", {}, "Придумай сказку про серебристую ракету"))
        await asyncio.wait_for(entered.wait(), 5.0)
        assert app.canonical_runtime.sessions["story-ctx"].mode == "personal_story_generating"

        # Child changes theme mid-generation: "лучше про сову"
        set_block(None)
        switched = await send("SpeechReceived", {}, "Лучше про сову")
        blocker.set()
        first_res = await asyncio.wait_for(task, 2.0)

        assert first_res["reason"] == "stale_session_generation"
        assert switched["reason"] == "personal_story_ready"
        assert app.canonical_runtime.sessions["story-ctx"].mode == "personal_story_playing"
        assert len(captured) == 2
        assert "серебристую ракету" in captured[0][0]["content"]
        assert "сову" in captured[1][0]["content"]
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
async def test_verified_llm_generation_failure_speaks_honest_fallback():
    app, send, _captured, _entered, _set_block = await _make_verified_app()

    async def broken_story(messages, token, cancelled, *, age_band=None):
        yield "{broken json"

    app.bounded_s2s.llm.stream_story = broken_story
    app.bounded_s2s.llm.stream_story_for_age = broken_story
    try:
        await send("HandsetLifted")
        await send("ButtonPressed", {"button_id": 3})
        await send("ButtonReleased", {"button_id": 3})
        res = await send("SpeechReceived", {}, "Придумай сказку про белую сову")
        assert res["reason"] == "personal_story_unavailable"
        assert app.canonical_runtime.sessions["story-ctx"].mode == "fixed_story_menu"
        assert any(c.get("response_id") == "PHRASE_080" for c in app.audio.commands)
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
async def test_ready_catalogue_story_remains_authored_when_real_generation_is_available():
    from app.foundation.demo_story_catalog import render_story

    app, send, captured, _, _ = await _make_verified_app()
    spoken = []
    synthesize = app.bounded_s2s.tts.synthesize

    async def capture_speech(text, *args):
        spoken.append(text)
        return await synthesize(text, *args)

    app.bounded_s2s.tts.synthesize = capture_speech
    try:
        assert PersonalStoryService(app.bounded_s2s).capable()
        await send('HandsetLifted')
        await send('ButtonPressed', {'button_id': 3})
        await send('ButtonReleased', {'button_id': 3})
        state = app.canonical_runtime.sessions['story-ctx']
        state.display_name = 'Саша'
        state.profile_status = 'identified'
        selected_id = state.scene_menu_descriptor['items'][0]['id']
        entry = next(row for row in state.personal_story_selection if row['id'] == selected_id)
        expected = render_story(entry, state.visit_profile())
        result = await send('ButtonPressed', {'button_id': 1})
        assert result['reason'] == 'personal_story_ready'
        assert not captured, 'a ready title must retain its authored plot, without a model round trip'
        owner = app._personal_stories['story-ctx']
        if owner.task:
            await asyncio.wait_for(asyncio.shield(owner.task), 2)
        assert re.findall(r'\w+', ' '.join(spoken)) == re.findall(r'\w+', expected)
        assert not any(effect.get('phrase_id') == 'PHRASE_079' for effect in result['outputs'])
        assert state.mode == 'personal_story_playing' and owner.audio is not None
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
async def test_exhibition_button3_accepts_custom_story_during_narrating_and_repeat_listen():
    for wait_repeat in (False, True):
        app, send, captured, _, _ = await _make_verified_app()
        try:
            app.settings = replace(app.settings, runtime_mode="exhibition")
            app.canonical_runtime.runtime_mode = "exhibition"
            app.canonical_runtime.menu_voice_capable = True
            app._owned_menu_voice_capable = lambda: True

            await send("HandsetLifted")
            state = app.canonical_runtime.sessions["story-ctx"]
            state.mode = "root_menu"
            state.onboarding_complete = True
            state.expected_inputs = [f"button_{b}" for b in range(1, 8)] + ["speech", "handset_down"]

            await send("ButtonPressed", {"button_id": 3})
            await send("ButtonReleased", {"button_id": 3})
            assert state.mode == "personal_story_theme"
            assert "speech" in state.expected_inputs

            if wait_repeat:
                for _ in range(3):
                    lease = app._active_audio.get("story-ctx")
                    if not lease:
                        break
                    await send("AudioCompleted", {
                        **{k: lease[k] for k in ("token", "generation", "playback_lease", "playback_id")},
                        "response_id": lease["content_id"],
                    })
                assert state.scene_menu_phase == "repeat_listen"
            else:
                assert state.scene_menu_phase == "narrating"

            res = await send("SpeechReceived", {}, "Придумай сказку про серебристую ракету")
            assert res["reason"] == "personal_story_ready", f"wait_repeat={wait_repeat}: {res}"
            assert state.mode == "personal_story_playing"
            assert len(captured) == 1
            assert "серебристую ракету" in captured[0][0]["content"]
        finally:
            await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('self_topic', [False, True])
async def test_name_overuse_on_first_draft_recovers_via_revision_loop(self_topic):
    app, send, captured, _, _ = await _make_verified_app()
    calls = 0

    async def overuse_then_clean(messages, token, cancelled, *, age_band=None):
        nonlocal calls
        calls += 1
        captured.append(messages)
        band = age_band or "6-7"
        count = 10
        if calls == 1:
            plot = {
                "setting": "Саша " + " ".join(PLOT_SENTENCES[0][:count]),
                "problem": "Саша " + " ".join(PLOT_SENTENCES[1][:count]),
                "attempt": "Саша " + " ".join(PLOT_SENTENCES[2][:count]),
                "resolution": "Саша " + " ".join(PLOT_SENTENCES[3][:count]),
            }
        else:
            plot = {
                "setting": " ".join(PLOT_SENTENCES[0][:count]),
                "problem": " ".join(PLOT_SENTENCES[1][:count]),
                "attempt": " ".join(PLOT_SENTENCES[2][:count]),
                "resolution": " ".join(PLOT_SENTENCES[3][:count]),
            }
        yield json.dumps({
            "title": "Серебристая ракета",
            "plot": plot,
            "age_band": band,
            "estimated_duration_sec": DURATION_BOUNDS[band][0],
            "safety_tags": ["safe"],
            "ending_state": "safe_resolved",
        }, ensure_ascii=False)

    app.bounded_s2s.llm.stream_story = overuse_then_clean
    app.bounded_s2s.llm.stream_story_for_age = overuse_then_clean
    try:
        await send("HandsetLifted")
        state = app.canonical_runtime.sessions["story-ctx"]
        state.display_name = "Саша"
        state.age_band = "6-7"
        state.profile_status = "identified"
        await send("ButtonPressed", {"button_id": 3})
        await send("ButtonReleased", {"button_id": 3})
        topic = 'меня и серебристую ракету' if self_topic else 'серебристую ракету'
        res = await send("SpeechReceived", {}, "Придумай сказку про " + topic)
        assert res["reason"] == "personal_story_ready", res
        assert state.mode == "personal_story_playing"
        assert calls == 2
        if self_topic:
            assert 'clearly fictional adventure' in captured[0][0]['content']
            repair = json.loads(captured[1][-1]['content'])
            assert 'Replace repeated listener names with pronouns' in repair['name_limit_instruction']
            assert 'Do not replace the hero with an animal' in repair['revision_request']
        else:
            assert "NEVER listener_name" in captured[0][0]["content"]
        assert "name_limit_instruction" in captured[1][-1]["content"]
    finally:
        await app.shutdown_identity()


@pytest.mark.asyncio
@pytest.mark.parametrize('stage', ['generation', 'semantic', 'tts'])
@pytest.mark.parametrize('stop', ['hangup', 'identity_revoked'])
async def test_verified_model_story_never_plays_partial_or_late_pcm(stage, stop):
    app, send, _, _, _ = await _make_verified_app()
    entered, release = asyncio.Event(), asyncio.Event()
    pending = None

    async def blocked():
        entered.set()
        try:
            await release.wait()
        except asyncio.CancelledError:
            await release.wait()  # A provider may finish after owner cancellation.

    if stage == 'generation':
        generate = app.bounded_s2s.llm.stream_story_for_age

        async def delayed_generation(*args, **kwargs):
            await blocked()
            async for part in generate(*args, **kwargs):
                yield part

        app.bounded_s2s.llm.stream_story_for_age = delayed_generation
    else:
        provider = app.bounded_s2s.response_validator if stage == 'semantic' else app.bounded_s2s.tts
        method = 'validate_story' if stage == 'semantic' else 'synthesize'
        original = getattr(provider, method)

        async def delayed(*args, **kwargs):
            await blocked()
            return await original(*args, **kwargs)

        setattr(provider, method, delayed)

    try:
        await send('HandsetLifted')
        await send('ButtonPressed', {'button_id': 3})
        await send('ButtonReleased', {'button_id': 3})
        pending = asyncio.create_task(send('SpeechReceived', {}, 'Придумай сказку про белую сову'))
        await asyncio.wait_for(entered.wait(), 5)
        owner = app._personal_stories['story-ctx']
        assert app.canonical_runtime.sessions['story-ctx'].mode == 'personal_story_generating'
        assert owner.audio is None
        assert not any(command.get('response_id') == STORY_ID for command in app.audio.commands)
        if stop == 'hangup':
            await send('HandsetPlaced')
        else:
            # Exercise the actual private-owner revocation seam without Max/real profiles.
            app._drop_identity_owner('story-ctx')
        # The handset must detach immediately even when a provider suppresses
        # cancellation. The admission slot stays held until it actually exits.
        assert owner.closed and not app._personal_stories
        if stage == "generation":
            assert len(app._personal_story_jobs) == 1
        release.set()
        result = await asyncio.wait_for(pending, 2)
        assert result['reason'] != 'personal_story_ready'
        assert owner.closed and owner.audio is None
        await asyncio.wait_for(asyncio.gather(*tuple(app._personal_story_jobs), return_exceptions=True), 2)
        assert not app._personal_stories and not app._personal_story_jobs
        assert not any(command.get('response_id') == STORY_ID for command in app.audio.commands)
    finally:
        release.set()
        if pending:
            await asyncio.wait_for(asyncio.gather(pending, return_exceptions=True), 2)
        await app.shutdown_identity()
