"""Second guest utterance began before a private name confirmation.

A synthetic source crosses a real admission/ASR/safety boundary. The first
answer is held at its normal asynchronous safety classifier; subsequent PCM
goes through the frame pump or direct API without recording a real user.
"""
import asyncio

import pytest

from app.foundation.s2s import STTResult, SpeechRecognizerBusyError
from test_name_initial_quiet import bind, cursor, drain
from test_name_hint_capture_continuity import name_capture, frames


PHASES = ("question", "hint", "idle")
PRIORITY = (("Мне трудно дышать", "urgent_safety"),
            ("Мне нужна помощь", "help_requested"),
            ("Позови взрослого", "help_requested"))
UNRELATED = ("Да", "Нет", "Мне пять", "Полина", "Дальше", "Меня зовут Ира", "Не надо помощь")


async def case(phase, prefix, tail, second, *, direct=False, failure="", action="",
               edge="before_endpoint", confidence=.94, fresh_yes=False, quiet=False,
               first="Рома, наверное", initial_confidence=.774, queued=False, late=False):
    async with name_capture(hint=phase == "hint") as (h, stand, decoded):
        bind(h, stand)
        if phase == "idle":
            await h.complete()
        cursor(h, stand)
        app, sid = h.app, h.sid
        started, submit, entered, release = [asyncio.Event() for i in range(4)]
        classes, drops = [], []
        classify = app.safety_classifier.classify
        journal = app._journal_voice_rejected

        async def hold(*args, **kwargs):
            classes.append(str(args[0]))
            if len(classes) == 1:
                entered.set()
                await release.wait()
            return await classify(*args, **kwargs)

        def reject(*args, **kwargs):
            drops.append(kwargs.get("stage") or kwargs.get("reason"))
            return journal(*args, **kwargs)

        app.safety_classifier.classify = hold
        app._journal_voice_rejected = reject

        class Recognizer:
            async def transcribe(self, audio, cancelled):
                seen = [sum(v == level for v in audio.samples) for level in (.125, .25, .375, .5)]
                decoded.append(seen)
                if len(decoded) == 1:
                    return STTResult(first, initial_confidence, 0.)
                if seen[3]:
                    return STTResult("Да", .94, 0.)
                started.set()
                if edge == "in_asr":
                    await submit.wait()
                if failure == "busy":
                    raise SpeechRecognizerBusyError("fixture")
                if failure == "empty":
                    return STTResult("", .94, 0.)
                if failure == "failed":
                    raise RuntimeError("fixture")
                return STTResult(second, confidence, 0.)

        app.s2s_audio.recognizer = Recognizer()

        async def feed(value, count):
            if count <= 0:
                return
            if direct:
                h.seq = max(app.sessions.get(sid).last_sequence, h.seq) + 1
                await app.receive_audio_async(sid, (value,) * (count * 512), h.seq, wait_for_turn=False)
            else:
                await frames(stand, value, count)

        async def change_owner():
            cursor(h, stand)
            if action == "profile":
                app._profile_context_generations[sid] = app._profile_context_generations.get(sid, 0) + 1
            elif action == "epoch":
                app._session_epochs[sid] = app._session_epochs.get(sid, 0) + 1
            elif action == "button":
                await h.button(7)
            elif action == "hangup":
                await h.send("HandsetPlaced")
            elif action == "complete":
                await h.complete()
            elif action == "capture":
                app.s2s_audio.close_capture(sid)
            elif action == "aec":
                stand.native_echo.ready = False
                assert not stand._headless_audio_accepting()
            elif action == "lease":
                h.state.playback_lease = "another-test-owner"
                assert not stand._headless_audio_accepting()
            elif action == "version":
                h.state.state_version += 1
                assert not stand._headless_audio_accepting()
            elif action == "disconnect":
                await h.send("HardwareDisconnected", {"kind": "audio"})
            else:
                raise ValueError(action)
            if app.sessions.get(sid) is not None:
                cursor(h, stand)

        # Deliberately pause at the real async cleanup boundary. PCM
        # can finish between selecting an owner and running its task.
        if edge == "at_cleanup":
            cancel = app._cancel_audio_owner
            crossed = []

            async def delay(owner, *args, **kwargs):
                if (owner is app.s2s_audio and kwargs.get("operation") == "audio_stop"
                        and h.state.substate == "exhibition_name_confirmation_started" and not crossed):
                    crossed.append(True)
                    cursor(h, stand)
                    await feed(.375, tail)
                    await feed(0., 18)
                    assert sid in app.s2s_audio._background_queued
                return await cancel(owner, *args, **kwargs)
            app._cancel_audio_owner = delay

        try:
            await feed(.125, 12)
            await feed(0., 18)
            await asyncio.wait_for(entered.wait(), 3.)
            await feed(0. if quiet else .25, prefix)
            ingress = app.s2s_audio.ingress[sid]
            assert ingress.active == (not quiet)
            assert not app.s2s_audio._background_queued and len(decoded) == 1
            if queued:
                await feed(0., 18)
                assert sid in app.s2s_audio._background_queued and len(decoded) == 1
            if action and edge == "before_transition":
                await change_owner()
            release.set()
            await drain(h)
            if edge == "gate":
                assert h.state.pending_name and not h.state.name_confirmation_ready
                assert not stand._interaction_audio_accepting()
                assert not stand._duplex_audio_accepting()
                assert stand._headless_audio_accepting() == (not direct and not queued and not quiet)
            if action and edge == "before_endpoint":
                await change_owner()
            if edge == "at_cleanup":
                assert crossed == [True]
            elif not queued and (action not in {"hangup", "disconnect"} or edge == "in_asr"):
                await feed(.375, tail)
                await feed(0., 18)
            if action and edge == "in_asr":
                await asyncio.wait_for(started.wait(), 1.)
                await change_owner()
                submit.set()
            await drain(h)
            if late:
                cursor(h, stand)
                assert not stand._headless_audio_accepting()
                await feed(.25, 12)
                await feed(0., 18)
                await drain(h)
            if fresh_yes:
                assert h.state.pending_name and not h.state.display_name
                cursor(h, stand)
                if h.state.active_audio_id:
                    await h.complete()
                cursor(h, stand)
                await feed(.5, 12)
                await feed(0., 18)
                await drain(h)
            await asyncio.sleep(0)  # done callbacks release pending_tasks
            state = app.canonical_runtime.sessions.get(sid)
            assert not app.s2s_audio._background_queued and not app.s2s_audio.pending_tasks
            snap = None if state is None else [
                state.mode, state.substate, state.active_audio_id, state.display_name,
                state.age_years, state.support_alert_kind, state.safety_severity, state.pending_name,
            ]
            return snap, decoded, classes, drops
        finally:
            release.set()
            submit.set()
            await drain(h)



PENDING = ["exhibition_name_capture", "exhibition_name_confirmation_started",
           "NAME_CONFIRMATION", None, None, None, "none", "Рома"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("text,reason", PRIORITY)
@pytest.mark.parametrize("confidence", [.94, .10])
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("prefix,tail,queued", [(12, 0, True), (12, 0, False), (4, 8, False)])
async def test_confirming_name_preserves_exact_priority_speech(phase, text, reason, confidence, direct,
                                                             prefix, tail, queued):
    state, seen, classes, drops = await case(phase, prefix, tail, text, queued=queued, direct=direct, confidence=confidence)
    assert seen == [[6144, 0, 0, 0], [0, prefix * 512, tail * 512, 0]]
    assert classes == ["Рома, наверное", text] and not drops
    assert state[:6] == ["safety_stop", reason, "PHRASE_091", None, None, reason]
    assert state[7] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("text", UNRELATED)
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("queued", [False, True])
async def test_old_turn_never_answers_confirmation(phase, text, direct, queued):
    state, seen, classes, drops = await case(phase, 12, 0, text, direct=direct, queued=queued)
    assert len(seen) == 2 and classes == ["Рома, наверное", text]
    assert drops == ["phase_after_safety"] and state == PENDING


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("text", ["Да", "Нет", "Мне трудно дышать"])
@pytest.mark.parametrize("edge", ["before_endpoint", "in_asr"])
async def test_confirm_prompt_naturally_finishes(phase, text, edge):
    state, seen, classes, drops = await case(phase, 4, 8, text, action="complete", edge=edge)
    assert len(seen) == 2 and classes == ["Рома, наверное", text]
    if text in {"Да", "Нет"}:
        assert state[1] == "exhibition_name_confirmation_ready" and state[3:] == PENDING[3:]
        assert drops == ["phase_after_safety"]
    else:
        assert not drops and state[:6] == ["safety_stop", "urgent_safety", "PHRASE_091", None, None, "urgent_safety"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("text", ["Да", "Мне нужна помощь"])
async def test_second_endpoint_inside_scheduling_window(phase, direct, text):
    state, seen, classes, drops = await case(phase, 4, 8, text, direct=direct, edge="at_cleanup", first="Петя, наверное")
    assert seen == [[6144, 0, 0, 0], [0, 2048, 4096, 0]]
    assert classes == ["Петя, наверное", text]
    if text == "Да":
        assert state == PENDING[:7] + ["Петя"] and drops == ["phase_after_safety"]
    else:
        assert state[1] == "help_requested" and not drops and state[3:6] == [None, None, "help_requested"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("action", ["hangup", "button", "disconnect", "profile", "epoch", "capture"])
@pytest.mark.parametrize("edge", ["before_endpoint", "in_asr"])
async def test_revoke_prefix_or_decoder_removes_authority(phase, action, edge):
    state, seen, classes, drops = await case(phase, 12, 0, "Мне нужна помощь", action=action, edge=edge)
    assert classes == ["Рома, наверное"]
    if edge == "before_endpoint":
        assert len(seen) == 1
    if action == "hangup":
        assert state is None
        return
    assert state[3:7] == [None, None, None, "none"]
    if action == "button":
        assert state[1] == "exhibition_name_skipped_to_age" and state[7] is None
    if action == "disconnect":
        assert state[1] == "hardware_disconnected" and state[7] is None


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("action", ["lease", "version", "aec"])
async def test_strict_carry_owner(phase, action):
    state, seen, classes, drops = await case(phase, 12, 0, "Да", action=action)
    assert classes == ["Рома, наверное"] and len(seen) == 1
    assert state == PENDING


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("direct,quiet", [(False, True), (False, False), (True, False)])
async def test_no_extra_mic_over_confirmation(phase, direct, quiet):
    state, seen, classes, drops = await case(phase, 12, 0, "Да", quiet=quiet, direct=direct,
                                            late=not direct, edge="gate")
    assert classes == (["Рома, наверное"] if quiet else ["Рома, наверное", "Да"])
    assert len(seen) == len(classes) and state == PENDING


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("direct", [False, True])
@pytest.mark.parametrize("queued", [False, True])
async def test_only_new_yes_commits_name(phase, direct, queued):
    state, seen, classes, drops = await case(phase, 12, 0, "Нет", direct=direct, queued=queued, fresh_yes=True)
    assert classes == ["Рома, наверное", "Нет", "Да"] and drops == ["phase_after_safety"]
    assert seen[-1] == [0, 0, 0, 6144]
    assert state == ["exhibition_age_prompt", "exhibition_age_question_started",
                     "PHRASE_108", "Рома", None, None, "none", None]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("failure", ["busy", "failed", "empty"])
async def test_failed_continuation_cannot_reprompt_or_mutate(phase, failure):
    state, seen, classes, drops = await case(phase, 12, 0, "Да", failure=failure)
    assert classes == ["Рома, наверное"] and len(seen) == 2
    assert state == PENDING
