"""Phone entry regressions through the actual simulator/App boundary."""
import pytest
from app.foundation.canonical_contract import SILENT_HOLD_SECONDS
from app.foundation.game_engine import EXIT_READY_S, advance, next_deadline, start, timer_step, desired_buttons
from test_panel_session_actions import PanelStand

@pytest.mark.asyncio
@pytest.mark.parametrize('early', [False, True])
async def test_silent_hold_commits_on_final_fill_and_release_never_restarts(tmp_path, early):
    h = PanelStand(tmp_path)
    try:
        await h.edge(6)
        began=h.harness.clock.now()
        await h.harness.advance((SILENT_HOLD_SECONDS - 0.001) if early else SILENT_HOLD_SECONDS)
        await h.app.flush_silent_hold_timers()
        await h.edge(6,'release')
        assert h.state.mode == ('idle' if early else 'menu_ready')
        assert not h.state.silent_hold_active
        assert not h.app._active_audio and not h.state.audio_open
        version=h.state.state_version
        await h.harness.advance(3)
        await h.app.flush_silent_hold_timers()
        assert h.state.state_version == version
    finally: await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('button,game', [(2,'catch_light'),(4,'find_pair'),(5,'press_together')])
async def test_onhook_games_are_playable_without_voice_and_survive_handset_edges(tmp_path,button,game):
    h=PanelStand(tmp_path)
    try:
        await h.control('start'); await h.key(1)
        assert h.state.scene_menu_descriptor['buttons']==[1,2,3,4,5,7]
        await h.key(button)
        assert h.state.active_game_id==game and h.state.game_audio_stage=='playing'
        if game == 'press_together':
            assert h.app.led.exhibition_effects.effect == 'breathing'
            assert h.app.led.exhibition_effects.breathing_phase == 'press_together'
        else:
            assert h.app.led.exhibition_effects.effect != 'breathing'
        assert not h.app._active_audio and not h.state.audio_open
        before=h.state.game_engine_state
        targets=desired_buttons(before)
        if game=='press_together':
            for target in targets: await h.edge(target)
            for target in targets: await h.edge(target,'release')
            h.harness.clock.advance(0.6)
            h.app.led.exhibition_effects.advance(h.harness.clock.now(), force=True)
            assert h.app.led.exhibition_effects.effect == 'breathing'
            assert h.app.led.exhibition_effects.breathing_phase == 'press_together'
        else:
            for target in targets: await h.key(target)
        assert h.state.game_engine_state.round==before.round+1
        assert not h.app._active_audio
        run=h.state.game_engine_state.run_id
        await h.simulator.action({'action':'handset','state':'up'})
        assert h.state.active_game_id==game and h.state.game_engine_state.run_id==run
        await h.simulator.action({'action':'handset','state':'down'})
        # Hanging up closes the physical visit, including any voice/profile state.
        assert h.state is None and not h.app._active_audio
        await h.control('start'); await h.key(1); await h.key(button)
        assert h.state.active_game_id==game and not h.state.audio_open
    finally: await h.close()

@pytest.mark.asyncio
async def test_pickup_keeps_original_five_voice_game_assignments(tmp_path):
    h=PanelStand(tmp_path)
    try:
        await h.control('start'); await h.key(1)
        await h.simulator.action({'action':'handset','state':'up'})
        assert [i['id'] for i in h.state.scene_menu_descriptor['items']]==['free_lights','quiz','repeat_pattern','odd_one_out','word_game']
    finally: await h.close()

def test_exit_commits_on_final_fill_without_waiting_for_release():
    engine=start('free_lights',sequence=0,now=10.,selection_button=0)
    engine=advance(engine,edge='ButtonPressed',button=7,sequence=1,now=10.).state
    while (deadline:=next_deadline(engine)) is not None:
        result=timer_step(engine,deadline)
        engine=result.state
        if engine.seven_exit_step==7: break
    assert deadline==10. + EXIT_READY_S
    assert result.status=='exit_requested'
    assert engine.seven_exit_step==7

@pytest.mark.asyncio
async def test_silent_release_at_threshold_commits_even_before_timer_dispatch(tmp_path):
    h=PanelStand(tmp_path)
    try:
        await h.edge(6)
        h.harness.clock.advance(SILENT_HOLD_SECONDS)
        result=await h.edge(6,'release')
        assert h.state.mode=='menu_ready' and result['reason']=='silent_hold_6_started'
        assert not h.app._active_audio
    finally: await h.close()


@pytest.mark.asyncio
async def test_silent_hold_fast_repeat_after_early_release_commits_on_last_light(tmp_path):
    h = PanelStand(tmp_path)
    try:
        await h.edge(6)
        await h.harness.advance(SILENT_HOLD_SECONDS - 0.05)
        await h.app.flush_silent_hold_timers()
        early = await h.edge(6, 'release')
        assert early['reason'] == 'silent_hold_cancelled' and h.state.mode == 'idle'
        await h.edge(6)
        await h.harness.advance(SILENT_HOLD_SECONDS)
        await h.app.flush_silent_hold_timers()
        assert h.state.mode == 'menu_ready' and not h.state.silent_hold_active
        rel = await h.edge(6, 'release')
        assert rel['reason'] == 'silent_hold_release_consumed'
    finally:
        await h.close()

@pytest.mark.asyncio
async def test_actual_game_timer_exits_once_and_held_release_cannot_navigate(tmp_path):
    h=PanelStand(tmp_path)
    try:
        await h.control('start'); await h.key(1); await h.key(1)
        await h.edge(7)
        run=h.state.game_engine_state.run_id
        for _ in range(7):
            scope=h.app._game_timer_scopes['stand']
            h.harness.clock.advance(scope[-1]-h.harness.clock.now())
            results=await h.app.flush_game_timers()
        assert h.state.mode=='game_menu' and h.state.active_game_id is None
        assert results[0]['reason']=='game_exited_by_long_button'
        await h.edge(7,'long_hold'); await h.edge(7,'release')
        assert h.state.mode=='game_menu' and h.state.active_game_id is None
        assert not h.app._game_timer_scopes and not h.app._active_audio
    finally: await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('age, band', [(2, '1-3'), (4, '4-5'), (6, '6-7')])
@pytest.mark.parametrize('handset_up', [False, True])
async def test_profile_selected_age_repeat_game_seven_policy_in_both_entry_routes(tmp_path, age, band, handset_up):
    from app.foundation.game_engine import game_answer_buttons
    from app.foundation.game_content import normalize_band
    from test_sequence_lead_in import enter, sequence
    h = PanelStand(tmp_path, identity=True)
    try:
        await enter(h, up=handset_up, age=age)
        assert normalize_band(h.state.age_band) == band and h.state.age_years == age
        assert h.state.handset == ('up' if handset_up else 'down')
        assert h.state.active_game_id == 'repeat_pattern'
        await sequence(h)
        if handset_up and 'stand' in h.app._active_audio:
            await h.done()
        run = h.state.game_engine_state.run_id
        assert h.state.game_engine_state.age_band == band
        assert (7 in game_answer_buttons(h.state.game_engine_state)) == (age > 3)
        assert (await h.edge(7))['reason'] == 'game_exit_pending'
        await h.harness.advance(.08)
        assert (await h.edge(7, 'release'))['reason'] not in {'game_exited_by_button', 'game_exited_by_long_button'}
        assert h.state.mode == 'game_active' and h.state.game_engine_state.run_id == run
        await h.harness.advance(.2)
        assert (await h.edge(7))['reason'] == 'game_exit_pending'
        await h.harness.advance(EXIT_READY_S + .025)
        await h.app.flush_game_timers()
        assert h.state.mode == 'game_menu' and h.state.game_engine_state is None
        assert 7 in h.state.accepted_buttons_down
        await h.edge(7, 'release')
        assert h.state.mode == 'game_menu'
    finally:
        await h.close()
