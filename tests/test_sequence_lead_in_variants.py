from test_sequence_lead_in import PanelStand, enter, tick, assert_frame, ge
import pytest

@pytest.mark.parametrize('immersive,age,level',[(False,'4-5',0),(True,'1-3',8),(True,'4-5',8),(True,'6-7',12)])
def test_full_patterns(immersive,age,level):
    e=ge.start('repeat_pattern',sequence=0,now=0,selection_button=3,age_band=age,level=level,immersive=immersive)
    e=ge.finish_prompt(e,1).state
    assert not ge.desired_buttons(e)
    assert ge.next_deadline(e)==pytest.approx(1.45)
    pattern=e.pattern
    if immersive:assert len(pattern)=={'1-3':3,'4-5':5,'6-7':7}[age]
    for i,b in enumerate(pattern):
        e=ge.timer_step(e,ge.next_deadline(e)).state
        assert ge.desired_buttons(e)==(b,)
        assert ge.next_deadline(e)==pytest.approx(2.15+i)
        e=ge.timer_step(e,ge.next_deadline(e)).state
        assert ge.desired_buttons(e)==()
        assert ge.next_deadline(e)==pytest.approx(2.45+i)
    e=ge.timer_step(e,ge.next_deadline(e)).state
    assert e.phase=='playing' and e.answer_index==0

@pytest.mark.asyncio
async def test_closed_visit_does_not_light_next(tmp_path):
    h=PanelStand(tmp_path)
    try:
        await enter(h)
        old=h.app._game_timer_scopes['stand']
        await h.control('end')
        assert_frame(h)
        await h.control('start')
        assert h.state.mode=='menu_ready'
        before=h.app.led.output.snapshot()
        await tick(h,.46)
        assert await h.app._fire_game_timer('stand',old) is None
        assert before==h.app.led.output.snapshot()
        assert 'stand' not in h.app._game_timer_scopes
        await h.control('end')
        assert_frame(h)
    finally:await h.close()

@pytest.mark.asyncio
async def test_lift_at_boundary_preserves_run(tmp_path):
    from test_sequence_lead_in import frame
    from app.foundation.lighting import BUTTON_FILL_ELEMENTS,PICTOGRAM_ELEMENTS
    h=PanelStand(tmp_path)
    try:
        await enter(h)
        engine=h.state.game_engine_state
        run=engine.run_id
        due=ge.next_deadline(engine)
        emblem=PICTOGRAM_ELEMENTS[6]
        first=BUTTON_FILL_ELEMENTS[engine.pattern[0]]
        await tick(h,.2)
        await h.simulator.action({'action':'handset','state':'up'})
        assert h.state.game_engine_state.run_id==run
        # Pickup is independently acknowledged by two short emblem pulses,
        # not a false early demonstration number or a restarted dark lead.
        assert frame(h)==[emblem] and ge.next_deadline(h.state.game_engine_state)==due
        await tick(h,.121)
        assert_frame(h)
        await tick(h,.12)
        assert frame(h)==[emblem]
        await tick(h,due-h.harness.clock.now()+.001)
        onset=h.harness.clock.now()
        assert frame(h)==sorted([emblem,first])
        assert h.state.game_engine_state.demonstration_index==0
        assert ge.next_deadline(h.state.game_engine_state)==pytest.approx(onset+.7)
        await tick(h,.12)
        assert_frame(h,[engine.pattern[0]])
        assert h.state.game_engine_state.run_id==run
        assert ge.next_deadline(h.state.game_engine_state)==pytest.approx(onset+.7)
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('proto',['legacy','fill_color'])
@pytest.mark.parametrize('timer_first',[False,True])
async def test_native_lift_at_first_frame_boundary_keeps_pickup_and_game_owners_independent(proto,timer_first):
    from app.foundation.lighting import BUTTON_FILL_ELEMENTS,PICTOGRAM_ELEMENTS
    from test_quiet_game_feedback_owner import phone
    async with phone(proto) as (h,wire,state,edge,advance,tap,silence):
        await tap(1);await tap(3)
        engine=state().game_engine_state
        run,pattern=engine.run_id,engine.pattern
        first,second=(BUTTON_FILL_ELEMENTS[b] for b in pattern[:2])
        emblem=PICTOGRAM_ELEMENTS[6]
        due=ge.next_deadline(engine)
        assert engine.demonstration_index==-1 and wire.snapshot()==set()
        # Advance only the fake monotonic clock to the first deadline, leaving
        # the timer owner pending until the chosen ordering below.
        await h.advance(due-h.clock.now()+.000001)
        if timer_first:
            await advance(0.)
            assert wire.snapshot()=={first}
            assert state().game_engine_state.demonstration_index==0
        else:
            assert wire.snapshot()==set()
            assert state().game_engine_state.demonstration_index==-1
        onset=h.clock.now()
        await edge(0,False)
        assert state().handset=='up' and state().game_engine_state.run_id==run
        app=h.stand.application
        ring=dict(app._active_audio['stand'])
        assert ring['content_id']=='WELCOME_RING' and state().pickup_ring_pending
        assert wire.snapshot()==({first,emblem} if timer_first else {emblem})
        await advance(0.)
        assert wire.snapshot()=={first,emblem}
        live=state().game_engine_state
        assert live.pattern==pattern and live.run_id==run and live.demonstration_index==0
        assert ge.next_deadline(live)==pytest.approx(onset+.7)
        # Both pulse transitions must preserve the current game fill.
        await advance(.121)
        assert wire.snapshot()=={first}
        await advance(.12)
        assert wire.snapshot()=={first,emblem}
        await advance(.12)
        assert wire.snapshot()=={first}
        assert ge.next_deadline(state().game_engine_state)==pytest.approx(onset+.7)
        # The synthetic audio sink does not finish by time alone. Complete the
        # one admitted pickup lease, while the existing game cue is still on.
        assert app._active_audio['stand']==ring
        await h.audio_completed('WELCOME_RING',identity={**ring,'response_id':'WELCOME_RING'})
        await advance(0.)
        assert not state().pickup_ring_pending and not app._active_audio.get('stand')
        assert state().game_engine_state.run_id==run and wire.snapshot()=={first}
        assert ge.next_deadline(state().game_engine_state)==pytest.approx(onset+.7)
        await advance(onset+.699-h.clock.now())
        assert wire.snapshot()=={first}
        await advance(.002)
        off=h.clock.now()
        assert wire.snapshot()==set()
        assert ge.next_deadline(state().game_engine_state)==pytest.approx(off+.3)
        await advance(.299)
        assert wire.snapshot()==set()
        await advance(.002)
        assert wire.snapshot()=={second}
        assert state().game_engine_state.run_id==run and state().game_engine_state.demonstration_index==1
        assert not h.stand.application._active_audio.get('stand')



def test_exact_nominal_two_element_timeline():
    """Only the initial boundary moves; light dwell and element spacing stay fixed."""
    engine = ge.start('repeat_pattern', sequence=0, now=0, selection_button=3)
    engine = ge.finish_prompt(engine, 10).state
    first, second = engine.pattern
    timeline = [
        (10.45, (first,), 11.15),
        (11.15, (), 11.45),
        (11.45, (second,), 12.15),
        (12.15, (), 12.45),
    ]
    assert ge.desired_buttons(engine) == ()
    assert ge.next_deadline(engine) == pytest.approx(10.45)
    for instant, buttons, next_instant in timeline:
        # The actual scheduler uses its stored deadline. Decimal 11.45 can
        # differ by one float bit from (10.45 + .7) + .3.
        assert ge.next_deadline(engine) == pytest.approx(instant, abs=1e-9)
        engine = ge.timer_step(engine, ge.next_deadline(engine)).state
        assert ge.desired_buttons(engine) == buttons
        assert ge.next_deadline(engine) == pytest.approx(next_instant)
    engine = ge.timer_step(engine, ge.next_deadline(engine)).state
    assert engine.phase == 'playing' and engine.answer_index == 0
    assert ge.desired_buttons(engine) == ge.game_answer_buttons(engine)
