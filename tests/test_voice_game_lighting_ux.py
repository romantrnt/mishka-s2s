"""Real serial-wire lighting UX for voice free_lights and word_game."""
from __future__ import annotations

import asyncio
import pytest

from app.foundation.api import build_application
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.game_engine import EXIT_READY_S, EXIT_RECOGNITION_S, next_deadline
from app.foundation.lighting import (
    BUTTON_DIGIT_ELEMENTS,
    BUTTON_FILL_ELEMENTS,
    PICTOGRAM_ELEMENTS,
    PhysicalLightingOutput,
    SerialLightingAdapter,
)
from app.foundation.s2s import AudioChunk
from app.foundation.stand import UARTLEDController


DIGIT_CHANNELS = {BUTTON_DIGIT_ELEMENTS[b][1] for b in range(1, 8)}
FILL_CHANNELS = {BUTTON_FILL_ELEMENTS[b] for b in range(1, 8)}
BEAR_EMBLEM = PICTOGRAM_ELEMENTS[6]
BEAR_FILL = BUTTON_FILL_ELEMENTS[6]
DIGIT_SEVEN = BUTTON_DIGIT_ELEMENTS[7][1]


class Wire:
    def __init__(self):
        self.lines: list[bytes] = []

    def open(self):
        pass

    def close(self):
        pass

    def write(self, payload: bytes) -> int:
        self.lines.append(bytes(payload))
        return len(payload)

    def levels(self) -> dict[int, int]:
        state = {ch: 0 for ch in range(18)}
        for raw in self.lines:
            ch, value, _ = map(int, raw.strip().split(b","))
            state[ch] = value
        return state

    def white_digits(self) -> set[int]:
        lv = self.levels()
        return {b for b in range(1, 8) if lv[BUTTON_DIGIT_ELEMENTS[b][1]] == 1}

    def lit_fills(self) -> set[int]:
        lv = self.levels()
        return {b for b in range(1, 8) if lv[BUTTON_FILL_ELEMENTS[b]] == 1}


class StubVoice:
    async def synthesize(self, text, token, cancelled):
        return AudioChunk((0.1,) * 480, 24000, token)

    async def convert_private(self, audio, cancelled):
        return audio


class VoiceGameHarness:
    def __init__(self, *, digit_mode: str = "fill_color"):
        self.clock = 10.0
        self.seq = 0
        self.sid = "voice-game-ux"
        self.wire = Wire()
        self.adapter = SerialLightingAdapter("/synthetic-only", transport=self.wire, digit_mode=digit_mode)
        self.adapter.open()
        self.output = PhysicalLightingOutput(self.adapter)
        self.led = UARTLEDController(
            None, output=self.output, monotonic_now=lambda: self.clock, background_scheduler=False
        )
        self.app, *_ = build_application(
            settings=Settings(profile="mock", runtime_mode="exhibition", venue_context="clinical"),
            led_controller=self.led,
            monotonic_now=lambda: self.clock,
            background_scheduler=False,
        )
        self.app.bounded_s2s.tts = self.app.bounded_s2s.voice = StubVoice()
        self.app.audio.private_pcm_supported = True
        self.app.audio.play_pcm_owned = lambda h, a: None

    @property
    def state(self):
        return self.app.canonical_runtime.sessions[self.sid]

    async def send(self, kind: str, payload: dict | None = None, text: str | None = None):
        self.seq += 1
        result = await self.app.receive_async(
            Event(kind, self.sid, self.seq, self.clock, "audit", payload or {}, str(self.seq), self.clock),
            text,
        )
        self.output.flush()
        return result

    async def tap(self, button: int):
        r1 = await self.send("ButtonPressed", {"button_id": button})
        self.clock += 0.08
        r2 = await self.send("ButtonReleased", {"button_id": button})
        return r1, r2

    async def complete(self):
        lease = self.app._active_audio.get(self.sid)
        assert lease is not None
        return await self.send(
            "AudioCompleted",
            {
                "response_id": lease["content_id"],
                **{k: lease[k] for k in ("token", "generation", "playback_id", "playback_lease")},
            },
        )

    def advance(self, seconds: float):
        self.clock += seconds
        self.led.advance_effects(self.clock)
        self.output.flush()

    async def enter_game(self, slot: int):
        await self.send("HandsetLifted")
        st = self.state
        st.mode = "root_menu"
        st.expected_inputs = [f"button_{i}" for i in range(1, 8)] + ["handset_down"]
        await self.tap(1)
        await self.tap(slot)

    async def close(self):
        await self.app._cleanup_session_resources(self.sid)
        self.led.cancel_effects(clear=True)
        self.output.close()
        self.adapter.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("digit_mode", ["legacy", "fill_color"])
async def test_voice_free_lights_shows_inviting_digits_on_entry_and_after_ripple(digit_mode):
    h = VoiceGameHarness(digit_mode=digit_mode)
    try:
        await h.enter_game(1)
        assert h.state.active_game_id == "free_lights"
        assert h.state.active_audio_id == "PHRASE_020"
        # Entry never blanks the keypad to pitch black; all 7 digits invite touch.
        assert h.wire.white_digits() == set(range(1, 8))
        assert h.wire.lit_fills() == set()

        await h.complete()
        assert h.state.active_audio_id == "GAME_PROMPT"
        assert h.wire.white_digits() == set(range(1, 8))

        await h.complete()
        assert h.state.game_audio_stage == "playing"
        assert h.wire.white_digits() == set(range(1, 8))

        # Tap button 3 -> ripple runs in colors, then settles cleanly back to digits 1..7.
        await h.tap(3)
        assert h.led.effect_snapshot()["effect"] == "wave"
        assert h.led.exhibition_effects.wave_phase == "game_ripple"
        assert 3 in h.wire.lit_fills()

        h.advance(2.0)
        assert h.led.effect_snapshot()["effect"] == "idle"
        assert h.wire.white_digits() == set(range(1, 8))
        assert h.wire.lit_fills() == set()
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_voice_free_lights_prompt_cue_preserves_inflight_ripple():
    h = VoiceGameHarness(digit_mode="fill_color")
    cues = []
    h.app.audio.private_pcm_stream_supported = True
    h.app.audio.play_pcm_stream_owned = lambda handle, stream, on_cue=None: cues.append((handle, stream, on_cue))
    try:
        await h.enter_game(1)
        # Child starts pressing button 4 before PHRASE_020 even ends.
        await h.tap(4)
        assert h.led.exhibition_effects.wave_phase == "game_ripple"
        await h.complete()
        assert len(cues) == 1
        _, stream, on_cue = cues[0]
        on_cue(())
        # GAME_PROMPT's cue must not cancel the active ripple; it lands cleanly on digits 1..7.
        assert h.led.effect_snapshot()["effect"] == "wave"
        assert h.led.exhibition_effects.wave_phase == "game_ripple"
        h.advance(2.0)
        assert h.wire.white_digits() == set(range(1, 8))
        await stream.aclose()
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("digit_mode", ["legacy", "fill_color"])
async def test_voice_word_game_uses_bear_speaking_glow_and_never_lights_white_digit_seven(digit_mode):
    h = VoiceGameHarness(digit_mode=digit_mode)
    try:
        await h.enter_game(5)
        assert h.state.active_game_id == "word_game"
        assert h.state.active_audio_id == "PHRASE_020"
        # Entry focuses on Mishka (bear emblem + bear fill breathing), never pitch black, never white 7.
        lv = h.wire.levels()
        assert lv[BEAR_EMBLEM] == 1 and lv[BEAR_FILL] == 1
        assert lv[DIGIT_SEVEN] != 1
        assert h.wire.lit_fills() == {6}

        # GAME_PROMPT preserves Mishka's speaking glow.
        await h.complete()
        assert h.state.active_audio_id == "GAME_PROMPT"
        lv = h.wire.levels()
        assert lv[BEAR_EMBLEM] == 1 and lv[BEAR_FILL] == 1
        assert lv[DIGIT_SEVEN] != 1

        # When prompt completes and mic opens -> listening opens all 7 fills without white digit 7.
        await h.complete()
        assert h.state.game_audio_stage == "playing"
        lv = h.wire.levels()
        assert lv[BEAR_EMBLEM] == 1
        assert lv[DIGIT_SEVEN] != 1
        assert h.wire.lit_fills() == set(range(1, 8))

        # Processing wave keeps bear emblem, never white digit 7.
        await h.app._set_dialogue_lighting_phase(h.sid, "processing")
        h.output.flush()
        lv = h.wire.levels()
        assert lv[BEAR_EMBLEM] == 1 and lv[DIGIT_SEVEN] != 1

        # Output focuses back on Mishka (fill 6 only) without white digit 7.
        await h.app._set_dialogue_lighting_phase(h.sid, "output")
        h.output.flush()
        lv = h.wire.levels()
        assert lv[BEAR_EMBLEM] == 1 and h.wire.lit_fills() == {6} and lv[DIGIT_SEVEN] != 1

        # Hold 7 takes over with exit progress, aborting early restores listening glow (not dark!).
        started = h.clock
        await h.send("ButtonPressed", {"button_id": 7})
        h.clock = started + EXIT_RECOGNITION_S
        await h.app.flush_game_timers()
        h.output.flush()
        assert h.state.game_engine_state.seven_exit_phase == "progress"
        assert h.led.effect_snapshot()["effect"] == "idle"
        # Release early -> aborted -> Mishka resumes with speaking glow ("Продолжаем игру..."),
        # and once that prompt finishes, listening opens all 7 fills without white digit 7.
        h.clock = started + EXIT_RECOGNITION_S + 0.1
        res = await h.send("ButtonReleased", {"button_id": 7})
        assert res["reason"] == "game_exit_aborted"
        lv = h.wire.levels()
        assert lv[BEAR_EMBLEM] == 1 and lv[DIGIT_SEVEN] != 1
        assert h.wire.lit_fills() == {6}
        await h.complete()
        lv = h.wire.levels()
        assert lv[BEAR_EMBLEM] == 1 and lv[DIGIT_SEVEN] != 1
        assert h.wire.lit_fills() == set(range(1, 8))

        # Deliberate hold to EXIT_READY_S exits cleanly to game_menu.
        started = h.clock
        await h.send("ButtonPressed", {"button_id": 7})
        h.clock = started + EXIT_RECOGNITION_S
        await h.app.flush_game_timers()
        h.clock = started + EXIT_READY_S
        results = await h.app.flush_game_timers()
        h.output.flush()
        assert any(r["reason"] == "game_exited_by_long_button" for r in results)
        assert h.state.mode == "game_menu"
    finally:
        await h.close()
