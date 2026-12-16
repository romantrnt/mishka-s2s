"""Second guest utterance began but is not yet a complete endpoint.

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
UNRELATED = ("Мне пять", "Полина", "Нет", "Дальше", "Меня зовут Ира", "Не надо помощь")
CUTS = ((1, 9), (4, 6), (4, 8), (4, 12), (12, 0), (12, 1),
        (12, 6), (12, 9), (12, 10), (12, 12))


async def case(phase, prefix, tail, second, *, direct=False, failure="", action="",
               edge="before_endpoint", confidence=.94, next_age=False, quiet=False):
    first = "Андрюша"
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
                    return STTResult(first, .774, 0.)
                if seen[3]:
                    return STTResult("Мне шесть", .94, 0.)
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
                        and h.state.mode == "exhibition_age_prompt" and not crossed):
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
            if action and edge == "before_transition":
                await change_owner()
            release.set()
            await drain(h)
            if action and edge == "before_endpoint":
                await change_owner()
            if edge == "at_cleanup":
                assert crossed == [True]
            elif action not in {"hangup", "disconnect"} or edge == "in_asr":
                await feed(.375, tail)
                await feed(0., 18)
            if action and edge == "in_asr":
                await asyncio.wait_for(started.wait(), 1.)
                await change_owner()
                submit.set()
            await drain(h)
            if next_age:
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


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("prefix,tail", CUTS)
@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("confidence", [.94, .10])
async def test_whole_second_utterance_kept(phase, prefix, tail, direct, confidence):
    text, reason = PRIORITY[0]
    state, decoded, classes, drops = await case(phase, prefix, tail, text, direct=direct, confidence=confidence)
    assert decoded == [[6144, 0, 0, 0], [0, prefix * 512, tail * 512, 0]]
    assert classes == ["Андрюша", text] and not drops
    assert state == ["safety_stop", reason, "PHRASE_091", "Андрюша", None, reason, "urgent", None]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("text,reason", PRIORITY)
@pytest.mark.parametrize("boundary", ["", "before_endpoint", "in_asr"])
async def test_priority_and_natural_completion(phase, text, reason, boundary):
    state, decoded, classes, drops = await case(phase, 4, 8, text, action="complete" if boundary else "", edge=boundary)
    assert len(decoded) == 2 and classes == ["Андрюша", text] and not drops
    assert state[:6] == ["safety_stop", reason, "PHRASE_091", "Андрюша", None, reason]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("text", UNRELATED)
@pytest.mark.parametrize("direct", [True, False])
async def test_not_an_age_or_any_other_answer(phase, text, direct):
    state, decoded, classes, drops = await case(phase, 4, 8, text, direct=direct)
    assert len(decoded) == 2 and classes == ["Андрюша", text] and drops == ["phase_after_safety"]
    assert state == ["exhibition_age_prompt", "exhibition_age_question_started",
                     "PHRASE_108", "Андрюша", None, None, "none", None]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("quiet,tail", [(True, 0), (False, 0), (False, 8)])
async def test_following_age_remains_usable(phase, direct, quiet, tail):
    state, decoded, classes, drops = await case(phase, 4, tail, "Мне пять", direct=direct,
                                              quiet=quiet, next_age=True)
    assert decoded[-1] == [0, 0, 0, 6144]
    assert classes == (["Андрюша", "Мне пять", "Мне шесть"] if tail else ["Андрюша", "Мне шесть"])
    assert state[3:7] == ["Андрюша", 6, None, "none"]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("failure", ["busy", "failed", "empty"])
async def test_intermediate_failure_does_not_repeat_age(phase, failure):
    state, decoded, classes, drops = await case(phase, 12, 0, "Мне трудно дышать", failure=failure)
    assert len(decoded) == 2 and classes == ["Андрюша"]
    assert state == ["exhibition_age_prompt", "exhibition_age_question_started",
                     "PHRASE_108", "Андрюша", None, None, "none", None]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("edge", ["before_transition", "before_endpoint", "in_asr"])
@pytest.mark.parametrize("action", ["profile", "epoch", "button", "hangup", "disconnect", "capture"])
async def test_admission_revoked(phase, edge, action):
    state, decoded, classes, drops = await case(phase, 12, 0, "Мне трудно дышать",
                                              action=action, edge=edge)
    assert classes == ["Андрюша"]
    if edge != "in_asr":
        assert len(decoded) == 1
    if action == "hangup":
        assert state is None
        return
    assert state[5:] == [None, "none", None]
    if action == "button":
        assert state[4] == (None if edge == "before_transition" else 7)
    if action == "disconnect":
        assert state[:3] == ["safety_stop", "hardware_disconnected", None]


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("direct", [True, False])
@pytest.mark.parametrize("prefix,tail", [(4, 8), (12, 0)])
async def test_endpoint_in_cancel_scheduling_window(phase, direct, prefix, tail):
    text, reason = PRIORITY[0]
    state, decoded, classes, drops = await case(phase, prefix, tail, text, direct=direct, edge="at_cleanup")
    assert decoded == [[6144, 0, 0, 0], [0, prefix * 512, tail * 512, 0]]
    assert classes == ["Андрюша", text] and not drops
    assert state[:3] == ["safety_stop", reason, "PHRASE_091"]
