"""Physical-shaped HID and actual serial commands; no device/audio or records."""
import pytest
from app.foundation.game_engine import desired_buttons
from test_quiet_game_continuity import choose, fills, digits, levels
from test_quiet_game_feedback_owner import phone

pytestmark = pytest.mark.asyncio


async def _next_seven_pair(state, edge, clock, tap, game):
    # Reach a real older-age pair by accepted actions, never inject GameState.
    for _ in range(12):
        await clock(.55)
        engine = state().game_engine_state
        pair = tuple(desired_buttons(engine))
        assert len(pair) == 2
        if 7 in pair:
            return engine, next(b for b in pair if b != 7)
        a, b = pair
        if game == 'find_pair':
            await tap(a); await tap(b)
        else:
            await edge(a, True); await edge(b, True)
            await clock(.10); await edge(b, False); await edge(a, False)
        assert state().game_engine_state.round == engine.round + 1
    pytest.fail('real advanced pair deck did not expose a seven target')


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
@pytest.mark.parametrize('band', ['4-5', '6-7'])
async def test_quiet_chord_seven_first_has_same_steady_anchor_as_other_target(protocol, runtime, band):
    async with phone(protocol, runtime_mode=runtime) as (h, wire, state, edge, clock, tap, silence):
        state().age_band = band
        await choose(5, tap, clock)
        before, partner = await _next_seven_pair(state, edge, clock, tap, 'press_together')
        assert not digits(wire)
        # Ordinary fresh first target produces a confirmable steady anchor.
        await edge(partner, True)
        assert digits(wire) == {partner}
        await clock(.11); await edge(partner, False)
        assert not digits(wire)
        assert state().game_engine_state.round == before.round
        await clock(.19)
        # Exact same actual gameplay evidence for seven; pending is not exit.
        pressed = await edge(7, True)
        assert pressed['reason'] == 'game_exit_pending'
        e = state().game_engine_state
        assert e.held == (7,) and dict(e.down_times).keys() == {7}
        assert e.round == before.round and e.seven_exit_phase == 'pending'
        assert 7 in fills(wire) and digits(wire) == {7}, 'valid first target must become steady before Back recognition'
        await clock(.21)
        assert 7 in fills(wire) and digits(wire) == {7}
        # No score from a lone short seven. Then actual overlap scores once.
        await edge(7, False); await clock(.17)
        assert state().game_engine_state.round == before.round and not digits(wire)
        await edge(7, True); await clock(.16)
        assert digits(wire) == {7}
        done = await edge(partner, True)
        assert done['reason'] == 'game_progress'
        assert state().game_engine_state.round == before.round+1
        await clock(.09); await edge(partner, False); await edge(7, False)
        await clock(.60)
        assert state().game_engine_state.round == before.round+1 and not digits(wire)
        assert state().game_engine_state.run_id == before.run_id
        await silence()


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
async def test_actual_chord_seven_anchor_still_yields_to_recognized_solo_back(protocol, runtime):
    async with phone(protocol, runtime_mode=runtime) as (_, wire, state, edge, clock, tap, silence):
        state().age_band = '6-7'
        await choose(5, tap, clock)
        before, partner = await _next_seven_pair(state, edge, clock, tap, 'press_together')
        await edge(7, True); await clock(.72)
        assert state().game_engine_state.seven_exit_phase == 'progress'
        assert state().game_engine_state.round == before.round
        assert (await edge(7, False))['reason'] == 'game_exit_aborted'
        await clock(.60)
        assert state().game_engine_state.round == before.round
        assert state().game_engine_state.run_id == before.run_id
        assert set(desired_buttons(state().game_engine_state)) == {7,partner}
        assert not digits(wire)
        await clock(.20); await tap(7, 1.6); await clock(.65)
        assert state().mode == 'game_menu' and state().game_engine_state is None
        assert fills(wire) == set(range(1,6))
        await silence()


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
async def test_quiet_chooser_has_five_real_games_and_unassigned_six_does_not_start_or_ring(protocol, runtime):
    async with phone(protocol, runtime_mode=runtime) as (_, wire, state, edge, clock, tap, silence):
        await tap(1); await clock(.65)
        assert state().mode == 'game_menu'
        desc=state().scene_menu_descriptor
        assert [(x['slot'], x['id']) for x in desc['items']] == [
            (1,'free_lights'),(2,'catch_light'),(3,'repeat_pattern'),(4,'find_pair'),(5,'press_together')]
        assert desc['buttons']==[1,2,3,4,5,7]
        before=levels(wire)
        await tap(6); await clock(.60)
        assert state().mode=='game_menu' and state().game_engine_state is None
        assert state().scene_menu_descriptor==desc and levels(wire)==before
        await silence()
        await tap(4); await clock(.55)
        assert state().active_game_id=='find_pair'
        await silence()


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
async def test_seven_is_a_real_pair_piece_and_short_release_does_not_leave(protocol, runtime):
    async with phone(protocol, runtime_mode=runtime) as (_, wire, state, edge, clock, tap, silence):
        state().age_band='6-7'
        await choose(4,tap,clock)
        before, partner=await _next_seven_pair(state,edge,clock,tap,'find_pair')
        assert fills(wire)=={7,partner}
        await edge(7,True); await clock(.16)
        assert state().game_engine_state.round==before.round and not state().game_engine_state.found
        assert (await edge(7,False))['reason']=='game_pair_partial'
        await clock(.30)
        assert fills(wire)=={partner} and digits(wire)=={7}
        assert state().game_engine_state.found==(7,)
        await tap(7); await clock(.30)
        assert state().game_engine_state.round==before.round and state().game_engine_state.found==(7,)
        await tap(partner); await clock(.55)
        assert state().game_engine_state.round==before.round+1 and not state().game_engine_state.found
        await silence()


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
async def test_cancelled_native_seven_contact_restores_pair_without_score(protocol):
    from app.foundation.input_adapters import NormalizedInputEvent
    from test_hid_dispatch_races import settle_physical_inputs
    async with phone(protocol) as (h, wire, state, edge, clock, tap, silence):
        state().age_band = '6-7'
        await choose(5,tap,clock)
        before, partner=await _next_seven_pair(state,edge,clock,tap,'press_together')
        await edge(7,True); await clock(.16)
        assert digits(wire)=={7}
        # Synthetic normalized edge from the same authorized HID generation.
        # Ordinary HID level release below merely resynchronizes the test adapter.
        h.stand._on_physical_input(NormalizedInputEvent('ButtonReleased',
            {'button_id':7,'cancelled':True},'hid',h.clock.now()),1)
        await settle_physical_inputs(h.stand); await clock(.01)
        after=state().game_engine_state
        assert after.round==before.round and after.seven_exit_phase=='idle'
        assert not after.held and not after.down_times
        assert not digits(wire) and set(desired_buttons(after))=={7,partner}
        await edge(7,False); await clock(.18)
        assert state().game_engine_state.round==before.round
        await silence()


@pytest.mark.parametrize('protocol', ['legacy','fill_color'])
@pytest.mark.parametrize('band', ['1-3','6-7'])
async def test_unlit_seven_is_not_a_fake_chord_anchor_and_old_hold_threshold_is_unchanged(protocol, band):
    async with phone(protocol) as (_, wire, state, edge, clock, tap, silence):
        state().age_band=band
        await choose(5,tap,clock);await clock(.55)
        before=state().game_engine_state
        assert 7 not in desired_buttons(before)
        await edge(7,True);await clock(.49)
        assert state().game_engine_state.seven_exit_phase=='pending'
        assert 7 not in fills(wire) and 7 not in digits(wire)
        assert state().game_engine_state.round==before.round
        await clock(.02)
        assert state().game_engine_state.seven_exit_phase=='progress'
        assert state().game_engine_state.round==before.round
        await clock(.97)
        assert state().mode=='game_active'
        await clock(.04)
        assert state().mode=='game_menu' and state().game_engine_state is None
        await edge(7,False);await clock(.65)
        assert fills(wire)==set(range(1,6))
        await tap(5);await clock(.55)
        assert state().game_engine_state.run_id!=before.run_id
        assert state().game_engine_state.round==0 and not digits(wire)
        await silence()


@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_real_second_target_cancels_seven_preview_and_scores_one_overlapping_chord(protocol):
    async with phone(protocol) as (_, wire, state, edge, clock, tap, silence):
        state().age_band='6-7'
        await choose(5,tap,clock)
        before,partner=await _next_seven_pair(state,edge,clock,tap,'press_together')
        await edge(7,True);await clock(.72)
        assert state().game_engine_state.seven_exit_phase=='progress'
        assert (await edge(partner,True))['reason']=='game_progress'
        e=state().game_engine_state
        assert e.round==before.round+1 and e.seven_exit_phase=='idle'
        await edge(partner,False);await clock(.95)
        assert state().mode=='game_active' and state().game_engine_state.run_id==before.run_id
        await edge(7,False);await clock(.60)
        assert state().game_engine_state.round==before.round+1 and not digits(wire)
        await silence()


@pytest.mark.parametrize('protocol',['legacy','fill_color'])
async def test_collected_seven_is_preserved_when_back_preview_is_released_in_pair_game(protocol):
    async with phone(protocol) as (_, wire, state, edge, clock, tap, silence):
        state().age_band='6-7'
        await choose(4,tap,clock)
        before,partner=await _next_seven_pair(state,edge,clock,tap,'find_pair')
        await tap(7);await clock(.25)
        assert state().game_engine_state.found==(7,)
        await edge(7,True);await clock(.72)
        assert state().game_engine_state.seven_exit_phase=='progress'
        await edge(7,False);await clock(.55)
        assert state().game_engine_state.run_id==before.run_id
        assert state().game_engine_state.round==before.round and state().game_engine_state.found==(7,)
        assert fills(wire)=={partner} and digits(wire)=={7}
        await tap(partner);await clock(.55)
        assert state().game_engine_state.round==before.round+1
        await silence()
