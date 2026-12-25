"""Synthetic physical HID->canonical->serial continuation regressions.
No device, patient journal, live providers or original audio.
"""
import uuid

import pytest
from app.foundation.game_engine import (advance, begin_demonstration, desired_buttons,
    game_answer_buttons, start, timer_step)
from test_quiet_game_feedback_owner import phone
from test_quiet_game_continuity import choose, fills


def _seed_uuid(monkeypatch, seed):
    real = uuid.uuid4
    monkeypatch.setattr(uuid, 'uuid4', lambda: uuid.UUID(int=(real().int >> 64 << 64) | seed))


async def _watch(state, advance_clock):
    for _ in range(160):
        engine = state().game_engine_state
        if engine.phase == 'playing':
            return engine
        await advance_clock(.07)
    pytest.fail('owned pattern did not return to input')


@pytest.mark.asyncio
@pytest.mark.parametrize('seed', [37, 93])
async def test_real_chooser_initializes_fresh_visit_seed_not_constant_zero(monkeypatch, seed):
    async with phone('fill_color') as (_, wire, state, edge, clock, tap, silence):
        with monkeypatch.context() as patch:
            _seed_uuid(patch, seed)
            await choose(3, tap, clock)
        engine = await _watch(state, clock)
        assert state().game_entry_seed == engine.seed == seed
        expected = begin_demonstration(start('repeat_pattern', now=0., sequence=0, selection_button=0,
            age_band=engine.age_band, seed=seed, immersive=True, quiet_start=True), 0.)
        assert engine.pattern == expected.pattern
        await silence()


@pytest.mark.asyncio
@pytest.mark.parametrize('band', ['1-3', '4-5', '6-7'])
@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
async def test_completed_phrase_reentry_varies_starter_but_keeps_accessible_two_cues(monkeypatch, band, protocol):
    async with phone(protocol) as (_, wire, state, edge, clock, tap, silence):
        state().age_band = band
        def opening(seed):
            return begin_demonstration(start('repeat_pattern', now=0., sequence=0, selection_button=0,
                age_band=band, seed=seed, immersive=True, quiet_start=True), 0.).pattern
        # Different real random seeds can yield identical ordered two-cue
        # starters. Force this valid collision, not a forged progressed state.
        duplicate = next(seed for seed in range(1, 2000) if opening(seed) == opening(0))
        with monkeypatch.context() as patch:
            _seed_uuid(patch, 0)
            await choose(3, tap, clock)
        first = await _watch(state, clock)
        assert first.seed == 0
        for b in first.pattern:
            await tap(b)
        assert state().game_engine_state.round == 1
        with monkeypatch.context() as patch:
            _seed_uuid(patch, duplicate)
            await tap(7, 1.6)
            await clock(.7)
        assert state().game_entry_seed == duplicate
        assert state().mode == 'game_menu'
        assert (await tap(3))[0]['reason'] == 'game_started'
        restarted = await _watch(state, clock)
        assert restarted.run_id != first.run_id
        assert restarted.level == 1 and restarted.round == 0
        assert len(restarted.pattern) == len(first.pattern) == 2
        assert restarted.pattern != first.pattern
        assert set(restarted.pattern) <= set(game_answer_buttons(restarted))
        await silence()


@pytest.mark.asyncio
@pytest.mark.parametrize('protocol', ['legacy', 'fill_color'])
@pytest.mark.parametrize('band', ['1-3','4-5','6-7'])
async def test_aborted_back_after_partial_pattern_replays_only_unfinished_suffix(protocol, band):
    async with phone(protocol) as (_, wire, state, edge, clock, tap, silence):
        state().age_band = band
        state().game_entry_seed = 13
        await choose(3, tap, clock)
        first = await _watch(state, clock)
        assert len(first.pattern) == 2
        await tap(first.pattern[0])
        before = state().game_engine_state
        assert before.answer_index == 1 and before.round == 0
        await edge(7, True)
        await clock(.72)
        assert state().game_engine_state.seven_exit_phase == 'progress'
        result = await edge(7, False)
        assert result['reason'] == 'game_exit_aborted'
        replay = state().game_engine_state
        assert replay.run_id == before.run_id and replay.pattern == before.pattern
        assert replay.round == before.round and replay.demonstration_resume_index == 1
        observed = []
        last = set()
        for _ in range(80):
            current = state().game_engine_state
            if current.phase == 'playing':
                break
            lit = fills(wire)
            if len(lit) == 1 and lit != last:
                observed.append(next(iter(lit)))
            last = lit
            await clock(.07)
        assert tuple(observed) == first.pattern[1:]
        current = state().game_engine_state
        assert current.answer_index == 1 and current.round == 0
        await tap(first.pattern[1])
        assert state().game_engine_state.round == 1
        await silence()


def _press_release(engine, b):
    for edge in ('ButtonPressed', 'ButtonReleased'):
        out = advance(engine, edge=edge, button=b, sequence=engine.last_sequence+1, now=engine.last_time+.09)
        engine = out.state
    return engine


def _hop_away_from_seven(seed):
    s = start('catch_light', now=0., sequence=0, selection_button=0, age_band='6-7',
              immersive=True, quiet_start=True, seed=seed)
    for _ in range(40):
        if s.target == 7 and s.hop_at is not None:
            out = timer_step(s, s.hop_at)
            assert out.status == 'light_hop' and out.state.previous_target == 7
            return out.state
        s = _press_release(s, s.target)
    pytest.fail('a full older firefly deck failed to present seven')


@pytest.mark.parametrize('seed', range(12))
@pytest.mark.parametrize('contact,release,cancelled,expected', [
    (-.1,.1,False,'progress'), (.01,.2,False,'retry'), (-.1,.1,True,'exit_aborted')])
def test_dual_role_seven_uses_actual_press_time_for_previous_firefly_grace(seed, contact, release, cancelled, expected):
    hopped = _hop_away_from_seven(seed)
    before = hopped.round
    press = advance(hopped, edge='ButtonPressed', button=7, sequence=hopped.last_sequence+1,
                    now=hopped.previous_until+contact)
    assert press.status == 'exit_pending'
    done = advance(press.state, edge='ButtonReleased', button=7, sequence=press.state.last_sequence+1,
                   now=hopped.previous_until+release, cancelled=cancelled)
    assert done.status == expected
    assert done.state.round == before + (expected == 'progress')
    assert done.state.seven_exit_phase == 'idle'


@pytest.mark.asyncio
async def test_actual_hid_old_seven_started_in_grace_accepts_short_release_after_grace():
    async with phone('fill_color') as (h, wire, state, edge, clock, tap, silence):
        state().age_band = '6-7'
        state().game_entry_seed = 13
        await choose(2, tap, clock)
        for _ in range(40):
            game = state().game_engine_state
            if game.target == 7 and game.hop_at is not None:
                break
            await tap(game.target)
        else:
            pytest.fail('seven never reached within full firefly deck')
        await clock(max(0., game.hop_at-h.clock.now())+.015)
        hopped = state().game_engine_state
        assert hopped.previous_target == 7 and hopped.target != 7
        await clock(max(0., hopped.previous_until-h.clock.now()-.10))
        r = await edge(7, True)
        assert r['reason'] == 'game_exit_pending'
        await clock(.20)
        r = await edge(7, False)
        assert r['reason'] == 'game_progress'
        assert state().game_engine_state.round == hopped.round+1
        await silence()


@pytest.mark.parametrize('band', ['1-3','4-5','6-7'])
@pytest.mark.parametrize('seed', [0,1,37,93])
def test_successful_quiet_reentry_deck_visits_every_ordered_pair_without_immediate_repeat(band, seed):
    pool_size = 4 if band == '1-3' else 7
    count = pool_size * (pool_size - 1)
    openings = []
    for level in range(count * 2):
        s = start('repeat_pattern', now=0., sequence=0, selection_button=0, age_band=band,
                  immersive=True, quiet_start=True, level=level, seed=seed)
        demo = begin_demonstration(s, 0.)
        assert len(demo.pattern) == 2 and demo.pattern[0] != demo.pattern[1]
        assert set(demo.pattern) <= set(game_answer_buttons(demo))
        assert not openings or demo.pattern != openings[-1]
        openings.append(demo.pattern)
    for cycle in range(2):
        assert len(set(openings[cycle*count:(cycle+1)*count])) == count

# Reuse the repository's existing synthetic owned-prompt fixture. No new audio.
from test_owned_sequence_game import sequence_game


@pytest.mark.asyncio
async def test_spoken_pattern_cancelled_back_reopens_same_suffix_after_owned_prompt(sequence_game):
    app,clock,send,choose,frame,tick,terminal = sequence_game
    await choose(up=True,seed=13)
    sid = 'sequence'
    state = app.canonical_runtime.sessions[sid]
    await terminal(); await terminal()
    for _ in range(1+2*len(state.game_engine_state.pattern)):
        await tick()
    first = state.game_engine_state
    assert first.phase == 'playing'
    if sid in app._active_audio:
        await terminal()
    b = first.pattern[0]
    await send('ButtonPressed', b)
    clock[0] += .08
    await send('ButtonReleased', b)
    assert state.game_engine_state.answer_index == 1
    await send('ButtonPressed', 7)
    clock[0] += .72
    assert (await app.flush_game_timers())[0]['reason'] == 'game_exit_progress'
    cancelled = await send('ButtonReleased', 7)
    assert cancelled['reason'] == 'game_exit_aborted'
    engine = state.game_engine_state
    assert engine.run_id == first.run_id and engine.pattern == first.pattern
    assert engine.phase == 'instruction' and engine.demonstration_resume_index == 1
    assert engine.round == 0
    assert any(e.get('type')=='game_prompt' and 'оставшиеся огоньки' in e.get('prompt','')
               for e in cancelled['outputs'])
    await terminal()
    engine = state.game_engine_state
    assert engine.phase == 'demonstrate' and engine.demonstration_resume_index == 1
    frame([])
    await tick(); frame([first.pattern[1]])
    await tick(); frame([])
    await tick()
    engine = state.game_engine_state
    assert engine.phase == 'playing' and engine.answer_index == 1 and engine.round == 0
    if sid in app._active_audio:
        await terminal()
    b = first.pattern[1]
    await send('ButtonPressed', b)
    clock[0] += .08
    await send('ButtonReleased', b)
    assert state.game_engine_state.round == 1


@pytest.mark.asyncio
async def test_quiet_pattern_visit_seed_is_private_and_reset_before_new_physical_visit(monkeypatch):
    async with phone('fill_color', runtime_mode='exhibition') as (h, wire, state, edge, clock, tap, silence):
        with monkeypatch.context() as patch:
            _seed_uuid(patch, 37)
            await choose(3, tap, clock)
        first = await _watch(state, clock)
        assert state().quiet_pattern_seed == 37
        assert 'quiet_pattern_seed' not in state().snapshot()
        assert 'quiet_pattern_seed' not in h.stand.panel_snapshot()['canonical_state']
        for b in first.pattern:
            await tap(b)
        assert state().game_engine_state.round == 1
        await edge(0,False)
        assert state().game_engine_state.run_id == first.run_id
        await edge(0,True)
        await clock(6.)
        await tap(6,5.2)
        with monkeypatch.context() as patch:
            _seed_uuid(patch,93)
            await choose(3,tap,clock)
        fresh = await _watch(state,clock)
        assert fresh.run_id != first.run_id and fresh.round == fresh.level == 0
        assert fresh.seed == state().quiet_pattern_seed == 93
        await silence()
