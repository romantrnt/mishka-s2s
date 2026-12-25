"""A minimal output capability must not change actual snapshot-capable wire frames."""
import hashlib
import pytest
from app.foundation.lighting import (
    LightingCommand, PhysicalLightingOutput, SerialLightingAdapter,
    ExhibitionLightingEngine, LIGHTING_ELEMENT_IDS,
)
from test_lighting_scenario_wire import Wire
from test_quiet_game_continuity import levels


@pytest.mark.parametrize('protocol',['legacy','fill_color'])
def test_snapshot_capable_invitation_exact_wire_fade(protocol):
    wire=Wire()
    serial=SerialLightingAdapter('/synthetic-only',transport=wire,digit_mode=protocol)
    serial.open()
    output=PhysicalLightingOutput(serial)
    clock=[100.]
    try:
        engine=ExhibitionLightingEngine(output,monotonic_now=lambda:clock[0],background_scheduler=False)
        # Prior chooser genuinely owns two lit channels, one is a white numeral.
        frame=tuple(LightingCommand(ch,int(ch in (13,12)),140,follow_fill=False) for ch in LIGHTING_ELEMENT_IDS)
        output.set_elements(frame);output.flush()
        assert levels(wire)[13]==1 and levels(wire)[12]==1
        cursor=len(wire.lines)
        engine.start_breathing(now=clock[0],elements=(2,4),base_elements=(0,),phase='handset_required',restart_phase=True)
        output.flush()
        commands={ch:(state,ms) for ch,state,ms in (map(int,line.split(b',')) for line in wire.lines[cursor:])}
        assert commands[13]==(0,180) and commands[12]==(0,180)
        assert commands[2]==(1,5000) and commands[4]==(1,5000)
        assert not levels(wire)[5] and not levels(wire)[16]
        for dt in (.66,1.45,.69):
            clock[0]+=dt;engine.advance(clock[0],force=True);output.flush()
            assert levels(wire)[0]==1 and not ({5,16} & {ch for ch,v in levels(wire).items() if v})
        engine.cancel_effects(clear=True);output.flush()
        assert not any(levels(wire).values())
        print('WIRE_SHA',protocol,len(wire.lines),hashlib.sha256(b''.join(wire.lines)).hexdigest())
    finally:
        output.close();serial.close()
