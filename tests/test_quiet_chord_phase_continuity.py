"""Physical-shaped HID and actual legacy/fill-color serial frames."""
import pytest

from app.foundation.hardware import PosixSerialTransport, PTYUARTSimulator
import test_quiet_game_feedback_owner as helpers

from app.foundation.game_engine import desired_buttons
from app.foundation.lighting import BUTTON_FILL_ELEMENTS, BUTTON_DIGIT_ELEMENTS
from test_quiet_game_continuity import choose, fills, digits
from test_quiet_game_feedback_owner import phone


class NativeWire(PosixSerialTransport):
    def __init__(self):
        self.pty = PTYUARTSimulator()
        self._lines = []
        self.pending = b""
        super().__init__(self.pty.slave_path)

    @property
    def lines(self):
        self.pending += self.pty.read_device_available()
        while b"\n" in self.pending:
            line, self.pending = self.pending.split(b"\n", 1)
            self._lines.append(line + b"\n")
        return self._lines

    def close(self):
        super().close()
        if self.pty is not None:
            self.pty.close()
            self.pty = None


@pytest.mark.asyncio
@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("protocol", ["legacy", "fill_color"])
@pytest.mark.parametrize("runtime", ["clinical", "exhibition"])
@pytest.mark.parametrize("held_index", [0,1])
async def test_contact_and_release_do_not_restart_other_target_breath(protocol,runtime,held_index,native,monkeypatch):
    if native:
        original = helpers.SerialLightingAdapter
        monkeypatch.setattr(helpers, "Wire", NativeWire)
        monkeypatch.setattr(helpers, "SerialLightingAdapter",
            lambda path, transport, digit_mode: original(path, transport=transport,
                digit_mode=digit_mode, inter_command_delay_s=.002))
    async with phone(protocol,runtime_mode=runtime) as (h,wire,state,edge,advance,tap,silence):
        await choose(5,tap,advance)
        led=h.stand.application.led.exhibition_effects
        a,b=desired_buttons(state().game_engine_state)
        held,partner=(a,b) if held_index==0 else (b,a)
        origin=led.started_at_monotonic
        phase_ms=led._breathing_phase_ms
        due=origin+phase_ms/1000
        await advance(max(0,due-h.clock.now())+.20)
        assert not fills(wire) and not digits(wire)
        cursor=len(wire.lines)
        assert (await edge(held,True))["reason"]=="game_waiting_overlap"
        assert fills(wire)=={held} and digits(wire)=={held}
        assert led.started_at_monotonic==origin
        assert not any(ch==BUTTON_FILL_ELEMENTS[partner] and v for ch,v,_ in (
            tuple(map(int,line.split(b","))) for line in wire.lines[cursor:]))
        await advance(.075)
        cursor=len(wire.lines)
        await edge(held,False)
        assert led.started_at_monotonic==origin
        assert not fills(wire) and not digits(wire)
        assert not any(ch==BUTTON_FILL_ELEMENTS[partner] and v for ch,v,_ in (
            tuple(map(int,line.split(b","))) for line in wire.lines[cursor:]))
        assert state().game_engine_state.round==0
        second=origin+2*phase_ms/1000
        await advance(max(0,second-h.clock.now())-.02)
        assert not fills(wire)
        await advance(.025)
        assert fills(wire)=={held,partner} and not digits(wire)
        assert led.started_at_monotonic==origin
        await silence()


@pytest.mark.asyncio
@pytest.mark.parametrize("protocol", ["legacy", "fill_color"])
@pytest.mark.parametrize("handoff", ["back", "pickup"])
async def test_real_native_next_chord_has_own_breath_and_old_contact_cannot_relight(protocol,handoff,monkeypatch):
    original=helpers.SerialLightingAdapter
    monkeypatch.setattr(helpers,"Wire",NativeWire)
    monkeypatch.setattr(helpers,"SerialLightingAdapter",
        lambda path,transport,digit_mode:original(path,transport=transport,
            digit_mode=digit_mode,inter_command_delay_s=.002))
    async with phone(protocol) as (h,wire,state,edge,advance,tap,silence):
        await choose(5,tap,advance)
        led=h.stand.application.led.exhibition_effects
        a,b=desired_buttons(state().game_engine_state)
        old_origin=led.started_at_monotonic
        await advance(max(0.,old_origin+1.20-h.clock.now()))
        assert not fills(wire)
        await edge(a,True)
        assert fills(wire)=={a} and digits(wire)=={a}
        assert (await edge(b,True))["reason"]=="game_progress"
        await edge(a,False)
        await edge(b,False)
        await advance(.50)
        new=set(desired_buttons(state().game_engine_state))
        assert state().game_engine_state.round==1 and new!={a,b}
        assert led.breathing_phase=="press_together" and led.started_at_monotonic>old_origin
        assert fills(wire)==new and not digits(wire)
        if handoff=="back":
            await edge(7,True)
            await advance(1.6)
            await edge(7,False)
            await advance(.7)
            assert state().mode=="game_menu" and state().game_engine_state is None
            expected=set(range(1,6))
            # The actual chooser knowingly owns all five labeled options,
            # including their numerals. No prior chord may replace it.
            assert fills(wire)==expected and digits(wire)==expected
            await advance(2.2)
            assert fills(wire)==expected and digits(wire)==expected
            await silence()
        else:
            run=state().game_engine_state.run_id
            await edge(0,False)
            await advance(.50)
            assert state().handset=="up" and state().game_engine_state.run_id==run
            assert not ({a,b}-new).intersection(fills(wire))
            assert not digits(wire)
            await edge(0,True)
            await advance(.7)
            assert state().handset=="down" and not fills(wire) and not digits(wire)
            await advance(2.2)
            assert not fills(wire) and not digits(wire)
