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
    h=PanelStand(tmp_path)
    try:
        await enter(h)
        run=h.state.game_engine_state.run_id
        await tick(h,.2)
        await h.simulator.action({'action':'handset','state':'up'})
        assert h.state.game_engine_state.run_id==run
        assert_frame(h)
        await tick(h,.251)
        assert_frame(h,[h.state.game_engine_state.pattern[0]])
    finally:await h.close()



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
