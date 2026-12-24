"""Game narration only offers a timely baseline or timely optional enhancement."""
import asyncio
import time

import pytest

from app.foundation.game_engine import current_challenge
from app.foundation.s2s import AudioChunk
from test_scene_menu_runtime import Harness
from test_game_prompt_diagnostics import start_odd_game, diagnostics


class Voice:
    def __init__(self):
        self.synth_calls = 0
        self.convert_calls = 0
        self.entered = asyncio.Event()
        self.release = asyncio.Event()
        self.late_synthesis = None
        self.late_calls = 0
        self.late_conversion = None

    async def synthesize(self, text, token, cancelled):
        self.synth_calls += 1
        if (self.late_synthesis == "always"
                or (self.late_synthesis == "first" and self.synth_calls == 1)):
            self.late_calls += 1
            time.sleep(.85)
            return AudioChunk((.923, .817, .761), 24000, token)
        return AudioChunk((.1, .2), 24000, token)

    async def convert_private(self, audio, cancelled):
        self.convert_calls += 1
        self.entered.set()
        if self.late_conversion == "blocking":
            time.sleep(.25)
        elif self.late_conversion == "resistant":
            try:
                await asyncio.sleep(10.)
            except asyncio.CancelledError:
                pass
        elif self.late_conversion == "held":
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                await self.release.wait()
        return AudioChunk((.7, .8), 24000, audio.token)


@pytest.mark.asyncio
@pytest.mark.parametrize("late_every_attempt", [False, True], ids=["fresh-retry", "both-expired"])
async def test_real_game_retry_cannot_dispatch_baseline_synthesized_after_total_deadline(late_every_attempt):
    h = Harness("4-5")
    voice = Voice()
    try:
        await start_odd_game(h)
        h.app.bounded_s2s.tts = voice
        h.app.bounded_s2s.voice = object()  # isolate direct baseline PCM
        h.app.audio.owned_render_timeout_s = .75
        voice.late_synthesis = "always" if late_every_attempt else "first"
        was_played = len(h.played)
        dispatched = []
        play = h.app.audio.play_pcm_owned

        def observe(handle, audio):
            dispatched.append((handle, audio))
            play(handle, audio)

        h.app.audio.play_pcm_owned = observe
        challenge = current_challenge(h.state.game_engine_state)
        wrong = next(button for button, _ in challenge.options if button != challenge.answer)
        result = await h.button(wrong)
        assert h.state.mode == "game_active"
        assert diagnostics(h)[-1]["reason"] == "render_timeout"
        if late_every_attempt:
            # One fresh retry is allowed; if that independently expires it
            # must fail closed, not dispatch either overdue result.
            assert voice.late_calls == 2 and result["reason"] == "game_prompt_audio_failed"
            assert len(h.played) == was_played and not dispatched and h.sid not in h.app._active_audio
            assert h.state.game_audio_stage == "prompt_failed"
            assert len(diagnostics(h)) == 2
        else:
            assert voice.late_calls == 1 and result["reason"] == "game_prompt_retried"
            assert len(diagnostics(h)) == 1 and len(dispatched) == 1
            handle, audio = dispatched[0]
            assert handle.response_id == "GAME_PROMPT"
            assert h.app._active_audio[h.sid]["playback_id"] == handle.playback_id
            assert len(h.played) == was_played + 1
            assert not any(audio.samples[i:i+3] == (.923, .817, .761) for i in range(len(audio.samples)))
            assert any(audio.samples[i:i+2] == (.1, .2) for i in range(len(audio.samples)))
            assert (await h.complete())["reason"] == "game_prompt_finished"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_a_baseline_that_finishes_assembly_after_total_deadline_is_not_eligible(monkeypatch):
    h = Harness("4-5")
    voice = Voice()
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = voice
    h.app.audio.owned_render_timeout_s = .75
    original = h.app._assemble_game_audio
    assembled = asyncio.Event()

    async def late(*args, **kwargs):
        result = await original(*args, **kwargs)
        time.sleep(.85)
        assembled.set()
        return result

    monkeypatch.setattr(h.app, "_assemble_game_audio", late)
    try:
        result = await h.app._render_game_prompt(h.sid, {"prompt": "Найди лишнее."}, 1, lambda: True)
        assert assembled.is_set()
        assert result is None and not voice.convert_calls
        assert diagnostics(h)[-1]["reason"] == "render_timeout"
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("delay", ["blocking", "resistant"])
async def test_late_optional_game_voice_conversion_uses_only_valid_early_baseline(delay):
    h = Harness("4-5")
    voice = Voice()
    voice.late_conversion = delay
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = voice
    h.app.audio.owned_render_timeout_s = 3.
    h.app.audio.owned_voice_timeout_s = .15
    try:
        audio, cues = await h.app._render_game_prompt(
            h.sid, {"prompt": "Найди лишнее."}, 1, lambda: True)
        assert voice.synth_calls == voice.convert_calls == 1
        assert audio.samples[:2] == (.1, .2)  # not the late replacement .7,.8
        assert cues == ((0., ()),) and not diagnostics(h)
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_valid_game_baseline_survives_total_limit_but_resistant_work_retains_owner():
    h = Harness("4-5")
    voice = Voice()
    voice.late_conversion = "held"
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = voice
    h.app.audio.owned_render_timeout_s = .75
    h.app.audio.owned_voice_timeout_s = 3.
    pending = asyncio.create_task(h.app._render_game_prompt(
        h.sid, {"prompt": "Найди лишнее."}, 1, lambda: True))
    try:
        await asyncio.wait_for(voice.entered.wait(), .5)
        owner, = h.app._owned_text_jobs
        audio, cues = await asyncio.wait_for(asyncio.shield(pending), 2.)
        assert audio.samples[:2] == (.1, .2) and cues == ((0., ()),)
        assert h.app._owned_text_jobs == {owner} and not owner.done()
        voice.release.set()
        done, _ = await asyncio.wait({owner}, timeout=2.)
        assert owner in done
        await asyncio.gather(owner, return_exceptions=True)
        await asyncio.sleep(0)
        assert not h.app._owned_text_jobs
        assert audio.samples[:2] == (.1, .2) and not diagnostics(h)
    finally:
        voice.release.set()
        await asyncio.gather(pending, return_exceptions=True)
        await h.close()
