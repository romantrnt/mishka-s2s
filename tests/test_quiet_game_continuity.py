"""Follow physical HID edges, the application, and the serial wire of the old handset."""
import pytest

from app.foundation.game_engine import desired_buttons
from app.foundation.lighting import BUTTON_FILL_ELEMENTS as FILL, BUTTON_DIGIT_ELEMENTS as DIGIT
from test_quiet_game_feedback_owner import phone

pytestmark = pytest.mark.asyncio


def levels(wire):
    # fill_color may project an indicator as 2. Only a white 1 is a separate numeral.
    channels = {i: 0 for i in range(18)}
    indicators = {ch for _, ch in DIGIT.values()} | {4, 17}
    for line in wire.lines:
        assert line.endswith(b"\n") and b"\r" not in line
        ch, value, duration = map(int, line.split(b","))
        assert ch in channels and duration >= 0
        assert value in (0, 1) or (value == 2 and ch in indicators)
        channels[ch] = value
    return channels


def fills(wire):
    current = levels(wire)
    return {b for b, ch in FILL.items() if current[ch]}


def digits(wire):
    current = levels(wire)
    return {b for b, (_, ch) in DIGIT.items() if current[ch] == 1}


async def choose(slot, tap, advance):
    await tap(1)
    await advance(.20)
    assert (await tap(slot))[0]['reason'] == 'game_started'


async def advance_chord_phase(h, advance, origin, *, rising):
    # The unpressed partner keeps its original physical breath. Wait at a
    # stable interior of the intended half-cycle, not a duration since the
    # other key was pressed (which used to reset the entire pulse).
    led = h.stand.application.led.exhibition_effects
    duration = led._breathing_phase_ms / 1000
    now = h.clock.now()
    stage = int((now - origin) / duration)
    wanted = 0 if rising else 1
    if stage % 2 == wanted and origin + (stage + 1) * duration - now > .25:
        at = max(now, origin + stage * duration + .15)
    else:
        stage += 1
        if stage % 2 != wanted:
            stage += 1
        at = origin + stage * duration + .15
    await advance(max(0., at - now))
    assert led.started_at_monotonic == origin


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
async def test_quiet_paint_is_visible_after_ripple_and_owned_by_one_game(protocol, runtime):
    async with phone(protocol, runtime_mode=runtime) as (_, wire, state, edge, advance, tap, silence):
        await choose(1, tap, advance)
        await advance(2)
        assert digits(wire) == set(range(1, 8))
        for button, expected in [(2, {2}), (1, {1, 2}), (2, {1}), (7, {1, 7}), (1, {7}), (7, set())]:
            await tap(button)
            await advance(2)
            assert fills(wire) == expected
            assert digits(wire) == (set() if expected else set(range(1, 8)))
            await silence()
        await tap(4)
        await tap(7, 1.6)
        await advance(2)
        assert state().mode == 'game_menu' and fills(wire) == set(range(1, 6))
        assert state().game_engine_state is None
        await tap(1)
        await advance(2)
        assert not fills(wire) and digits(wire) == set(range(1, 8))


@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
async def test_catch_stops_marching_in_circles_but_waits_for_a_slow_child(runtime):
    async with phone(runtime_mode=runtime) as (_, wire, state, edge, advance, tap, silence):
        await choose(2, tap, advance)
        run = state().game_engine_state.run_id
        seen = []
        for step in range(12):
            await advance(.55)
            expected, = desired_buttons(state().game_engine_state)
            assert fills(wire) == {expected}
            seen.append(expected)
            if step == 4:
                await advance(5.)
                moved, = desired_buttons(state().game_engine_state)
                assert moved != expected and fills(wire) == {moved}
                await advance(7.)
                assert fills(wire) == {moved}
                expected = moved
            pressed, released = await tap(expected)
            if expected == 7:
                assert pressed['reason'] == 'game_exit_pending'
                assert released['reason'] == 'game_progress'
            else:
                assert pressed['reason'] == 'game_progress'
            assert state().game_engine_state.round == step + 1
            assert state().game_engine_state.run_id == run
            await silence()
        assert seen[:4] == [1, 2, 3, 4] and seen[4:] != seen[:4] * 2
        await tap(7)
        assert state().mode == 'game_active'
        await tap(7, 1.6)
        await advance(8.)
        assert state().mode == 'game_menu' and fills(wire) == set(range(1, 6))
        assert state().game_engine_state is None


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
async def test_two_lights_collects_six_different_pairs_without_simultaneous_press(protocol):
    async with phone(protocol) as (_, wire, state, edge, advance, tap, silence):
        await choose(4, tap, advance)
        seen = set()
        for i in range(6):
            await advance(.55)
            a, b = desired_buttons(state().game_engine_state)
            assert fills(wire) == {a, b}
            if i == 0:
                assert abs(a-b) > 1
            seen.add(frozenset((a, b)))
            assert (await tap(b))[0]['reason'] == 'game_pair_partial'
            await advance(.5)
            assert fills(wire) == {a} and digits(wire) == {b}
            await tap(b)
            await advance(.6)
            assert fills(wire) == {a} and digits(wire) == {b}
            assert (await tap(a))[0]['reason'] == 'game_progress'
            await silence()
        assert len(seen) == 6
        assert state().game_engine_state.round == 6


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
async def test_together_shows_anchor_and_pulsing_partner_no_sequential_score(protocol):
    async with phone(protocol) as (h, wire, state, edge, advance, tap, silence):
        await choose(5, tap, advance)
        seen = set()
        for i in range(6):
            await advance(.50)
            a, b = desired_buttons(state().game_engine_state)
            if i < 3:
                assert abs(a-b) == 1
            else:
                assert abs(a-b) > 1
            seen.add((a,b))
            if i % 2:
                a, b = b, a  # Each neighbour also gets to be the steady key.
            await tap(a)
            await tap(b)
            assert state().game_engine_state.round == i and not digits(wire)
            led = h.stand.application.led.exhibition_effects
            origin = led.started_at_monotonic
            await edge(a, True)
            assert digits(wire) == {a} and led.started_at_monotonic == origin
            await advance_chord_phase(h, advance, origin, rising=False)
            assert fills(wire) == {a} and digits(wire) == {a}
            if not i:
                await tap(3)
                assert fills(wire) == {a} and state().game_engine_state.round == 0
            assert led.started_at_monotonic == origin
            await advance_chord_phase(h, advance, origin, rising=True)
            assert fills(wire) == {a, b}
            assert (await edge(b, True))['reason'] == 'game_progress'
            await advance(.08)
            await edge(a, False)
            await edge(b, False)
            await advance(.60)
            assert state().game_engine_state.round == i + 1
            assert not digits(wire)
            await silence()
        assert len(seen) == 6


@pytest.mark.parametrize('runtime', ['clinical','exhibition'])
async def test_sequence_grows_from_previous_cues_and_retry_replays_without_new_answer(runtime):
    async with phone(runtime_mode=runtime) as (_, wire, state, edge, advance, tap, silence):
        await choose(3, tap, advance)
        async def watch():
            observed = []
            last = set()
            for _ in range(90):
                e = state().game_engine_state
                if e.phase == 'playing':
                    assert tuple(observed) == e.pattern
                    return e.pattern
                lit = fills(wire)
                if len(lit) == 1 and lit != last:
                    observed.append(next(iter(lit)))
                last = lit
                await advance(.1)
            pytest.fail('demonstration failed to return control')
        pair = await watch()
        assert len(pair) == 2
        await tap(1 if pair[0] != 1 else 2)
        assert await watch() == pair
        await edge(pair[0], True)
        await advance(.1)
        if pair[0] == 7:
            assert state().game_engine_state.answer_index == 0 and not digits(wire)
        else:
            assert fills(wire) == set(range(1,8)) and digits(wire) == {pair[0]}
        await edge(pair[0], False)
        await advance(.1)
        assert fills(wire) == set(range(1, 8)) and digits(wire) == {pair[0]}
        await tap(pair[1])
        await advance(.40)
        triple = await watch()
        assert len(triple) == 3 and triple[:2] == pair
        assert state().game_engine_state.round == 1
        await silence()


async def test_slot_two_then_one_moves_once_and_accepts_an_already_in_flight_catch():
    async with phone('fill_color', runtime_mode='exhibition') as (h, wire, state, edge, advance, tap, silence):
        await choose(2, tap, advance)
        assert (await tap(1))[0]['reason'] == 'game_progress'
        await advance(.55)
        assert fills(wire) == {2}
        game = state().game_engine_state
        assert game.hop_at is not None
        await advance(game.hop_at - h.clock.now() + .03)
        assert fills(wire) != {2} and len(fills(wire)) == 1
        assert (await tap(2))[0]['reason'] == 'game_progress'
        assert state().game_engine_state.run_id == game.run_id
        assert state().game_engine_state.round == 2
        await silence()


@pytest.mark.parametrize('seven', [False, True])
async def test_slow_catch_does_not_score_an_old_target_after_grace_or_demand_a_fast_press(seven):
    from dataclasses import replace
    async with phone() as (_, wire, state, edge, advance, tap, silence):
        await choose(2, tap, advance)
        await tap(1)
        # Drive both a regular key and the dual-role arrow through the physical port.
        state().game_engine_state = replace(state().game_engine_state, seed=5 if seven else 0)
        await advance(5.)
        moved, = fills(wire)
        assert moved not in (1, 2) and (moved == 7) == seven
        await advance(1.)
        assert (await tap(2))[0]['reason'] == 'game_retry'
        await advance(10.)
        assert fills(wire) == {moved}
        press, release = await tap(moved)
        assert (release if seven else press)['reason'] == 'game_progress'
        assert state().game_engine_state.round == 2
        await silence()


@pytest.mark.parametrize("slot", range(1, 6))
async def test_impatient_two_then_one_never_finishes_or_becomes_help(slot):
    async with phone("fill_color", runtime_mode="exhibition") as (h, wire, state, edge, advance, tap, silence):
        await choose(slot, tap, advance)
        engine = state().game_engine_state
        for b in (2, 1):
            await tap(b)
            await silence()
        await advance(.65)
        current = state().game_engine_state
        assert state().mode == "game_active" and current.run_id == engine.run_id
        assert current.phase in {"playing", "demonstrate"}
        panel = h.stand.panel_snapshot()["canonical_state"]
        assert panel["game_light_rules"] is True
        assert not {"pattern", "painted", "found", "game_engine_state"}.intersection(panel)
        if slot == 1:
            await advance(1.)
            assert fills(wire) == {1, 2}
        elif slot == 2:
            assert current.round == 1 and fills(wire) == {2}
        elif slot == 3:
            assert current.phase == "demonstrate" and not current.answer_index
        elif slot == 4:
            assert digits(wire) == {1} and fills(wire) == {3}
        else:
            assert current.round == 0 and fills(wire) == {1, 2}
        await tap(7, 1.6)
        await advance(4.)
        assert state().mode == "game_menu" and state().game_engine_state is None
        assert "game_light_rules" not in h.stand.panel_snapshot()["canonical_state"]
        await silence()


@pytest.mark.parametrize("slot", [1, 2, 3, 4, 5])
async def test_exit_and_lift_do_not_leak_the_previous_game_into_a_new_visit(slot):
    async with phone("fill_color", runtime_mode="exhibition") as (h, wire, state, edge, advance, tap, silence):
        await choose(slot, tap, advance)
        await tap(1)
        original = state().game_engine_state
        await edge(0, False)
        assert state().game_engine_state.run_id == original.run_id
        assert state().game_engine_state.game_id == original.game_id
        await edge(0, True)
        await advance(6.)
        assert not h.stand.application._active_audio and not fills(wire) and not digits(wire)
        await tap(6, 5.2)
        await choose(slot, tap, advance)
        fresh = state().game_engine_state
        assert fresh.run_id != original.run_id and fresh.round == 0
        assert not fresh.painted and not fresh.found and not fresh.down_times
        await silence()


async def test_seven_as_a_pattern_step_is_scoreable_only_after_release(monkeypatch):
    import uuid
    from app.foundation.game_engine import begin_demonstration, start
    # Select a valid random seed with seven as the opening cue, not a patched game state.
    game = start("repeat_pattern", sequence=0, now=0, selection_button=3, age_band="4-5",
                 immersive=True, quiet_start=True)
    from dataclasses import replace
    seed = next(i for i in range(200) if begin_demonstration(replace(game, seed=i), 0).pattern[0] == 7)
    async with phone("fill_color") as (h, wire, state, edge, advance, tap, silence):
        real = uuid.uuid4
        def seeded():
            return uuid.UUID(int=(real().int >> 64 << 64) | seed)
        with monkeypatch.context() as patch:
            patch.setattr(uuid, "uuid4", seeded)
            await choose(3, tap, advance)
        assert state().game_engine_state.pattern[0] == 7
        for _ in range(40):
            if state().game_engine_state.phase == "playing":
                break
            await advance(.1)
        assert state().game_engine_state.phase == "playing"
        await edge(7, True)
        await advance(.15)
        assert not digits(wire) and state().game_engine_state.answer_index == 0
        await edge(7, False)
        assert state().game_engine_state.answer_index == 1 and digits(wire) == {7}
        await advance(.15)  # Release and the next press are distinct HID edges.
        await tap(7, 1.6)
        assert state().mode == "game_menu" and state().game_engine_state is None
        await silence()


async def test_wrong_light_after_first_find_keeps_the_marker():
    async with phone('fill_color') as (_, wire, state, edge, advance, tap, silence):
        await choose(4, tap, advance)
        await tap(1)
        assert (await tap(2))[0]['reason'] == 'game_retry'
        await advance(.6)
        assert fills(wire) == {3} and digits(wire) == {1}
        assert (await tap(3))[0]['reason'] == 'game_progress'
        await silence()

@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
@pytest.mark.parametrize('delay', [.02, 1.1])
async def test_short_chord_has_a_wire_ack_both_on_rise_and_fall(protocol, runtime, delay):
    # The rising fill already has a target. Mark the actual contact immediately
    # instead of silently sending an identical frame or awarding a false point.
    async with phone(protocol, runtime_mode=runtime) as (h, wire, state, edge, advance, tap, silence):
        await choose(5, tap, advance)
        await advance(delay)
        game = state().game_engine_state
        assert desired_buttons(game) == (1, 2)
        for button, fill, marker in [(2, 13, 12), (1, 14, 15)]:
            offset = len(wire.lines)
            assert (await edge(button, True))['reason'] == 'game_waiting_overlap'
            pressed = [tuple(map(int, row.split(b','))) for row in wire.lines[offset:]]
            assert any(ch == marker and v == 1 and ms <= 80 for ch, v, ms in pressed)
            assert any(ch == fill and v == 1 and ms <= 80 for ch, v, ms in pressed)
            assert digits(wire) == {button} and button in fills(wire)
            await advance(.085)
            offset = len(wire.lines)
            await edge(button, False)
            released = [tuple(map(int, row.split(b','))) for row in wire.lines[offset:]]
            assert any(ch == marker and v != 1 and ms <= 100 for ch, v, ms in released)
            assert not digits(wire)
            await advance(.06)
            assert state().game_engine_state.round == 0 and state().game_engine_state.run_id == game.run_id
            await silence()
        led = h.stand.application.led.exhibition_effects
        origin = led.started_at_monotonic
        await edge(1, True)
        assert led.started_at_monotonic == origin
        await advance_chord_phase(h, advance, origin, rising=False)
        assert fills(wire) == {1} and digits(wire) == {1}
        await tap(4)
        assert fills(wire) == {1} and digits(wire) == {1}
        assert led.started_at_monotonic == origin
        await advance_chord_phase(h, advance, origin, rising=True)
        assert fills(wire) == {1, 2} and digits(wire) == {1}
        assert (await edge(2, True))['reason'] == 'game_progress'
        await edge(2, False)
        await edge(1, False)
        await advance(.7)
        assert state().game_engine_state.round == 1
        assert not digits(wire) and fills(wire) == {3, 4}
        await silence()


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
@pytest.mark.parametrize('seven_first', [False, True])
@pytest.mark.parametrize('release_other_early', [False, True])
async def test_overlap_never_exits_and_fresh_solo_seven_commits_before_release(protocol, runtime, seven_first, release_other_early):
    async with phone(protocol, runtime_mode=runtime) as (h, wire, state, edge, advance, tap, silence):
        await choose(5, tap, advance)
        run = state().game_engine_state.run_id
        if seven_first:
            assert (await edge(7, True))['reason'] == 'game_exit_pending'
            # Even a recognized (partly filled) gesture is invalidated by overlap.
            await advance(.65)
            assert state().game_engine_state.seven_exit_phase == 'progress'
            assert (await edge(2, True))['reason'] == 'game_waiting_overlap'
        else:
            await edge(2, True)
            await edge(7, True)
        assert state().game_engine_state.seven_exit_phase == 'idle'
        assert 2 in dict(state().game_engine_state.down_times)
        assert digits(wire) == {2}
        if release_other_early:
            await edge(2, False)
        await advance(2.)
        assert state().mode == 'game_active' and state().game_engine_state.run_id == run
        await edge(7, False)
        if release_other_early:
            await edge(2, True)
        assert (await edge(1, True))['reason'] == 'game_progress'
        await edge(1, False)
        await edge(2, False)
        await advance(.8)
        assert state().game_engine_state.round == 1
        await edge(7, True)
        await advance(1.6)
        assert state().mode == 'game_menu' and state().game_engine_state is None
        await edge(7, False)
        await advance(.4)
        assert state().mode == 'game_menu' and fills(wire) == set(range(1, 6))
        await tap(7)
        assert state().mode in {'root_menu', 'menu_ready'}
        await silence()


@pytest.mark.parametrize("protocol", ["legacy", "fill_color"])
@pytest.mark.parametrize("runtime", ["clinical", "exhibition"])
async def test_chord_opens_without_slow_chooser_ghosts_and_keeps_its_normal_clock(protocol, runtime):
    async with phone(protocol, runtime_mode=runtime) as (h, wire, state, edge, advance, tap, silence):
        await tap(1)
        await advance(.18)
        assert fills(wire) == set(range(1, 6))
        offset = len(wire.lines)
        await tap(5)
        initial = {int(ch): (int(v), int(ms)) for ch, v, ms in (line.split(b',') for line in wire.lines[offset:])}
        assert fills(wire) == {1, 2} and not digits(wire)
        for ch in (6, 7, 8, 9, 10, 11):
            assert initial[ch][0] == 0 and initial[ch][1] <= 80
        assert all(initial[ch][1] <= 140 for ch in (12, 13, 14, 15))
        await edge(1, True)
        panel = h.stand.panel_snapshot()["lighting_effects"]
        assert panel["last_frame"]["held_digit"] == 15
        assert panel["last_frame"]["transition_overrides_ms"]["14"] == 40
        count = len(wire.lines)
        await advance(1.05)
        assert digits(wire) == {1} and fills(wire) == {1}
        assert b'13,0,1000\n' in wire.lines[count:]
        await edge(2, True)
        await edge(2, False)
        await edge(1, False)
        await advance(.57)
        assert state().game_engine_state.round == 1 and fills(wire) == {3, 4}
        last = {int(ch): (int(v), int(ms)) for ch, v, ms in (line.split(b',') for line in wire.lines)}
        assert all(last[ch][0] == 0 and last[ch][1] <= 80 for ch in (12, 13, 14, 15))
        assert all(last[ch][1] <= 140 for ch in (8, 9, 10, 11))
        await silence()


@pytest.mark.parametrize('seven_first', [False, True])
async def test_free_paint_keeps_both_short_keys_even_when_their_down_intervals_overlap(seven_first):
    async with phone('fill_color') as (_, wire, state, edge, advance, tap, silence):
        await choose(1, tap, advance)
        await advance(.8)
        a, b = (7, 2) if seven_first else (2, 7)
        await edge(a, True)
        await advance(.07)
        await edge(b, True)
        await advance(.07)
        await edge(a, False)
        await edge(b, False)
        await advance(2.)
        assert state().game_engine_state.painted == (2, 7)
        assert fills(wire) == {2, 7}
        await silence()


@pytest.mark.parametrize('seven_first', [False, True])
async def test_overlap_without_timer_dispatch_cannot_exit_on_late_release(seven_first):
    async with phone('fill_color') as (h, wire, state, edge, advance, tap, silence):
        await choose(5, tap, advance)
        a, b = (7, 2) if seven_first else (2, 7)
        await edge(a, True)
        await advance(.08)
        await edge(b, True)
        await edge(2, False)
        h.clock.advance(2.)  # no scheduler flush at all before terminal edge
        assert (await edge(7, False))['reason'] != 'game_exited_by_long_button'
        assert state().mode == 'game_active' and state().game_engine_state.round == 0
        await silence()


@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('runtime', ['clinical', 'exhibition'])
async def test_slow_correct_sequence_step_rearms_wait_and_reminder_keeps_confirmed_prefix(protocol, runtime):
    from app.foundation.game_engine import next_deadline
    async with phone(protocol, runtime_mode=runtime) as (h, wire, state, edge, advance, tap, silence):
        await choose(3, tap, advance)
        app = h.stand.application
        async def tick_due():
            due = next_deadline(state().game_engine_state)
            assert due is not None
            await advance(max(0., due - h.clock.now()) + .001)
        initial = state().game_engine_state
        for _ in range(2 * len(initial.pattern) + 2):
            if state().game_engine_state.phase == 'playing':
                break
            await tick_due()
        engine = state().game_engine_state
        assert engine.phase == 'playing' and engine.answer_index == 0
        old_scope = app._game_timer_scopes['stand']
        old_due = next_deadline(engine)
        # A child answers correctly near the first reminder boundary. Do not
        # make the next movement race the previous step's timer.
        await advance(old_due - h.clock.now() - .25)
        await tap(engine.pattern[0], held=.07)
        partial = state().game_engine_state
        assert partial.answer_index == 1 and partial.round == engine.round
        assert next_deadline(partial) > old_due + 1.
        assert await app._fire_game_timer('stand', old_scope) is None
        await advance(.5)
        assert state().game_engine_state.phase == 'playing'
        assert state().game_engine_state.answer_index == 1
        assert digits(wire) == {engine.pattern[0]}
        # A long pause after this confirmed prefix may request a reminder,
        # but must not take away the completed first answer.
        await tick_due()
        hint = state().game_engine_state
        assert hint.phase == 'demonstrate' and hint.answer_index == 1
        assert hint.pattern == engine.pattern and hint.run_id == engine.run_id
        assert not fills(wire)
        observed = []
        for _ in range(2 * len(engine.pattern) + 2):
            if state().game_engine_state.phase == 'playing':
                break
            await tick_due()
            if state().game_engine_state.phase == 'demonstrate' and fills(wire):
                observed.append(next(iter(fills(wire))))
        assert observed == list(engine.pattern[1:])
        assert state().game_engine_state.answer_index == 1
        assert digits(wire) == {engine.pattern[0]}
        await tap(engine.pattern[1])
        assert state().game_engine_state.round == engine.round + 1
        await silence()


async def test_together_second_cycle_varies_order_without_unreachable_or_repeated_chords():
    async with phone('fill_color') as (h, wire, state, edge, advance, tap, silence):
        await choose(5, tap, advance)
        seen = []
        for i in range(12):
            await advance(.6)
            targets = desired_buttons(state().game_engine_state)
            assert len(targets) == 2 and set(targets) <= set(range(1, 8))
            assert fills(wire) == set(targets)
            if seen:
                assert targets != seen[-1]
            seen.append(targets)
            a, b = reversed(targets) if i % 2 else targets
            await edge(a, True)
            await advance(.15)
            assert (await edge(b, True))['reason'] == 'game_progress'
            await edge(b, False); await edge(a, False)
            assert state().game_engine_state.round == i + 1
            await silence()
        assert len(set(seen[:6])) == len(set(seen[6:])) == 6
        assert set().union(*seen[6:]) == set(range(1, 8))
        assert seen[:6] != seen[6:]
        assert all(abs(a-b) == 1 for a,b in seen[:3])


async def test_two_lights_fresh_collection_rearms_wait_without_rewarding_repeated_marker():
    from app.foundation.game_engine import next_deadline
    async with phone('fill_color') as (h, wire, state, edge, advance, tap, silence):
        await choose(4, tap, advance)
        app = h.stand.application
        original = state().game_engine_state
        first, second = desired_buttons(original)
        old_scope = app._game_timer_scopes['stand']
        old_due = next_deadline(original)
        await advance(old_due - h.clock.now() - .25)
        assert (await tap(first))[0]['reason'] == 'game_pair_partial'
        partial = state().game_engine_state
        assert partial.found == (first,) and partial.round == 0
        assert next_deadline(partial) > old_due + 1.
        new_due = next_deadline(partial)
        assert await app._fire_game_timer('stand', old_scope) is None
        await advance(.5)
        assert fills(wire) == {second} and digits(wire) == {first}
        await tap(first)
        assert next_deadline(state().game_engine_state) == new_due
        assert state().game_engine_state.round == 0
        assert (await tap(second))[0]['reason'] == 'game_progress'
        assert state().game_engine_state.round == 1
        await silence()
