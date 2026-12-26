"""Physical-shaped HID and production serial encoder: real seven-fill landing.
Only the clock/wire are synthetic. No actual LED, audio or device is accessed.
"""
import pytest
from app.foundation.game_engine import next_deadline
from test_quiet_game_continuity import choose, fills, digits, levels
from test_quiet_game_feedback_owner import phone


def commands(wire, cursor):
    return [tuple(map(int, line.split(b','))) for line in wire.lines[cursor:]]


async def final_hold(h, wire, state, edge, advance, tap, slot, *, release=False):
    state().age_band = '6-7'
    await choose(slot, tap, advance)
    while state().game_engine_state.phase == 'demonstrate':
        due = next_deadline(state().game_engine_state)
        await advance(max(0., due - h.clock.now()) + .001)
    await edge(7, True)
    started = h.clock.now()
    for i in range(1, 7):
        due = next_deadline(state().game_engine_state)
        await advance(max(0., due - h.clock.now()) + .001)
        assert fills(wire) == set(range(1, i + 1))
        assert not digits(wire)
    cursor = len(wire.lines)
    due = next_deadline(state().game_engine_state)
    if release:
        # Real release crossing the threshold before the independent timer.
        h.clock.advance(max(0., due - h.clock.now()) + .001)
        assert (await edge(7, False))['reason'] == 'game_exited_by_long_button'
    else:
        await advance(max(0., due - h.clock.now()) + .001)
    assert h.clock.now() - started == pytest.approx(1.501)
    assert state().mode == 'game_menu' and state().game_engine_state is None
    # The successor's actual menu is immediately selectable and its numerals
    # readable, while the finished gesture gets one real commanded-target dwell.
    return cursor


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('slot', [2, 3])
@pytest.mark.parametrize('runtime', ['clinical','exhibition'])
async def test_quiet_real_hold_seventh_fill_lands_once(protocol, slot, runtime):
    async with phone(protocol, runtime_mode=runtime) as (h, wire, state, edge, advance, tap, silence):
        cursor = await final_hold(h, wire, state, edge, advance, tap, slot)
        assert (1, 1, 140) in commands(wire, cursor), commands(wire, cursor)
        assert not any(ch == 1 and value == 0 for ch, value, _ in commands(wire, cursor))
        assert fills(wire) == set(range(1, 8)) and digits(wire) == set(range(1, 6))
        assert not any(levels(wire)[ch] for ch in (0, 2, 4, 5, 16, 17))
        await advance(.06)
        await edge(7, False)
        assert state().mode == 'game_menu' and fills(wire) == set(range(1, 8))
        await advance(.11)
        assert fills(wire) == set(range(1, 8))
        await advance(.02)
        assert fills(wire) == digits(wire) == set(range(1,6))
        assert (1, 0, 160) in commands(wire, cursor)
        assert sum(ch == 1 and value == 1 for ch, value, _ in commands(wire,cursor)) == 1
        await advance(.6)
        assert fills(wire) == digits(wire) == set(range(1,6))
        await silence()


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('next_owner', ['next-game', 'hook'])
async def test_quiet_back_landing_does_not_delay_or_restore_stale_new_owner(protocol, next_owner):
    # Actual exhibition runtime in clinical venue hard-resets on handset down.
    async with phone(protocol, runtime_mode='exhibition') as (h, wire, state, edge, advance, tap, silence):
        await final_hold(h, wire, state, edge, advance, tap, 2, release=True)
        assert fills(wire) == set(range(1,8))
        await advance(.05)
        if next_owner == 'next-game':
            assert (await edge(2, True))['reason'] == 'game_started'
            assert state().mode == 'game_active' and state().active_game_id == 'catch_light'
            target = state().game_engine_state.target
            assert fills(wire) == {target} and not digits(wire)
            await advance(.05); await edge(2, False)
            await advance(.45)
            assert fills(wire) == {target} and not digits(wire)
            await silence()
        else:
            await edge(0,False)
            assert state().handset == 'up'
            await advance(.06)
            placed = await edge(0,True)
            await advance(1.)
            current = h.stand.application.canonical_runtime.sessions.get('stand')
            assert current is None or current.handset == 'down'
            assert not wire.snapshot(), (placed['reason'],h.stand.application.led.exhibition_effects.snapshot(),wire.snapshot())
