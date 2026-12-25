"""Actual voiced sequence final-step cue should match the earlier tap semantics."""
import pytest
from app.foundation.game_engine import next_deadline, game_answer_buttons, DEMONSTRATION_LEAD_IN_S
from app.foundation.lighting import SerialLightingAdapter, PhysicalLightingOutput, BUTTON_FILL_ELEMENTS, BUTTON_DIGIT_ELEMENTS
from app.foundation.stand import UARTLEDController
from test_lighting_scenario_wire import Wire
from test_quiet_game_continuity import fills, digits
from test_owned_sequence_game import sequence_game


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["legacy", "fill_color"])
@pytest.mark.parametrize("band", ["1-3","6-7"])
async def test_last_voiced_memory_tap_has_same_local_ack_and_keeps_real_praise_owner(sequence_game,protocol,band):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    wire=Wire()
    serial=SerialLightingAdapter("/synthetic-only",transport=wire,digit_mode=protocol)
    serial.open()
    output=PhysicalLightingOutput(serial)
    app.led=UARTLEDController(None,output=output,monotonic_now=lambda:clock[0],background_scheduler=False)
    try:
        await send("HandsetLifted")
        state=app.canonical_runtime.sessions["sequence"]
        state.age_band=band
        await choose(seed=20)
        await terminal();await terminal()
        pattern=state.game_engine_state.pattern
        for _ in range(1+2*len(pattern)):await tick()
        assert state.active_audio_id=="PHRASE_042"
        await terminal()
        output.flush()
        offered=set(game_answer_buttons(state.game_engine_state))
        assert fills(wire)==offered and not digits(wire)
        for b in pattern[:-1]:
            p=await send("ButtonPressed",b);clock[0]+=.06
            q=await send("ButtonReleased",b);output.flush()
            assert (q if b==7 else p)["reason"]=="game_sequence_partial"
            assert digits(wire)=={b} and fills(wire)==offered
        b=pattern[-1]
        cursor=len(wire.lines)
        p=await send("ButtonPressed",b);clock[0]+=.06
        q=await send("ButtonReleased",b);output.flush()
        assert (q if b==7 else p)["reason"]=="game_progress"
        owner=dict(app._active_audio["sequence"])
        assert owner["content_id"]=="GAME_PRAISE"
        assert state.game_engine_state.round==1 and state.game_engine_state.demonstration_index==-1
        await send("AudioStarted",**owner,response_id=owner["content_id"]);output.flush()
        assert fills(wire)=={b} and digits(wire)=={b}
        stage=app.led.exhibition_effects._wave_stage_ms/1000
        clock[0]=app.led.exhibition_effects.started_at_monotonic+stage+.015
        app.led.advance_effects(clock[0],force=True);output.flush()
        assert fills(wire)=={b} and digits(wire)=={b}
        assert not any(ch in {BUTTON_FILL_ELEMENTS[k] for k in offered-{b}} and v
                       for ch,v,_ in (tuple(map(int,line.split(b","))) for line in wire.lines[cursor:]))
        assert state.playback_lease==owner["playback_lease"]
        # The real owned praise terminal remains the only input-cue authority.
        clock[0]+=.5;app.led.advance_effects(clock[0],force=True);output.flush()
        assert not fills(wire) and not digits(wire)
        assert await app.flush_game_timers()==[]
        due_before=next_deadline(state.game_engine_state)
        await terminal(owner=owner)
        assert next_deadline(state.game_engine_state)==pytest.approx(
            max(due_before,clock[0]+DEMONSTRATION_LEAD_IN_S))
    finally:
        output.close();serial.close()
