"""Both quiet and lifted games must retain feedback on a non-game key."""
import pytest
from app.foundation.game_engine import game_answer_buttons, desired_buttons
from app.foundation.lighting import BUTTON_FILL_ELEMENTS
from test_quiet_game_feedback_owner import phone

@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["legacy", "fill_color"])
@pytest.mark.parametrize("lifted", [False, True])
@pytest.mark.parametrize("outcome", ["success", "retry"])
async def test_unused_key_cannot_replace_joined_game_feedback(protocol,lifted,outcome):
    async with phone(protocol) as (h, wire, state, edge, advance, tap, silence):
        state().age_band="1-3"
        await tap(1)
        await tap(2)
        assert state().active_game_id == "catch_light"
        game = state().game_engine_state
        assert game.quiet_start and set(game_answer_buttons(game))=={1,2,3,4}
        if lifted:
            from test_voice_game_lighting_ux import StubVoice
            app=h.stand.application
            app.bounded_s2s.tts = app.bounded_s2s.voice = StubVoice()
            app.audio._private_available = lambda: True
            app.audio.play_pcm_owned = lambda *a, **k: None
            r=await edge(0,False)
            assert state().handset=="up" and state().audio_open, r["reason"]
            await advance(.4)
            app=h.stand.application
            if (lease:=app._active_audio.get("stand")) is not None:
                await h.audio_completed(lease["content_id"], token=lease["token"])
            await advance(.02)
        wanted=desired_buttons(state().game_engine_state)
        button=wanted[0] if outcome=="success" else next(b for b in game_answer_buttons(game) if b not in wanted)
        r=await edge(button,True)
        assert r["reason"]==("game_progress" if outcome=="success" else "game_retry")
        led=h.stand.application.led.exhibition_effects
        expected="game_success" if outcome=="success" else "game_retry"
        assert led.wave_phase==expected
        await advance(.04)
        owner=led.generation;cursor=len(wire.lines)
        revision=state().state_version;lease=state().playback_lease
        r=await edge(5,True)
        assert r["reason"]=="game_ignored"
        assert led.generation==owner and led.wave_phase==expected
        assert len(wire.lines)==cursor
        assert state().state_version==revision and state().playback_lease==lease
        await edge(5,False)
        await edge(button,False)
        assert state().state_version==revision and state().playback_lease==lease
        assert led.generation==owner and led.wave_phase==expected
        await advance(.35)
        assert led.effect=="idle"
        assert wire.snapshot()=={BUTTON_FILL_ELEMENTS[b]
                                 for b in desired_buttons(state().game_engine_state)}
