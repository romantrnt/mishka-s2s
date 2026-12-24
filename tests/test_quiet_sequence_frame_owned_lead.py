"""Actual app HID->serialized writer, fake clock and synthetic assets only."""
import asyncio
import json
from pathlib import Path

import pytest
from app.foundation.canonical_contract import VoiceManifest
from app.foundation.game_engine import EXIT_READY_S, next_deadline
from app.foundation.lighting import BUTTON_FILL_ELEMENTS
from app.foundation.s2s import AudioChunk
from test_onboarding_age_wire_frame import tone
from test_quiet_game_feedback_owner import phone
from test_sequence_lead_in import PanelStand, enter, tick

@pytest.fixture
def spoken_assets(tmp_path):
    folder=Path('content/audio/voice_manifest.json')
    original=json.loads(folder.read_text(encoding='utf-8'))
    clips=[]
    for item in original['assets']:
        if item['phrase_id'] not in {'PHRASE_020','PHRASE_040','PHRASE_041','PHRASE_042','PHRASE_007','PHRASE_008'}:
            continue
        path=tmp_path/(item['phrase_id']+'.wav')
        clips.append(dict(item,asset_path=path.name,asset_sha256=tone(path,24000,600,2400),
                          status='approved',sample_rate=24000,channels=1,sample_width_bits=16,duration_ms=100))
    path=tmp_path/'voice-manifest.json'
    path.write_text(json.dumps(dict(original,assets=clips)))
    return path


@pytest.mark.asyncio
@pytest.mark.parametrize('proto',['legacy','fill_color'])
@pytest.mark.parametrize('late',[0., .420, .510])
async def test_actual_quiet_sequence_first_flash_has_dark_lead(proto,late):
    async with phone(proto) as (h,wire,state,edge,advance,tap,silence):
        await tap(1)
        assert state().mode=='game_menu' and state().scene_menu_descriptor['items'][2]['id']=='repeat_pattern'
        initial=wire.snapshot()
        assert initial
        app=h.stand.application
        original=app.bounded_s2s.cancel_session
        entered,release=asyncio.Event(),asyncio.Event()
        async def held(*args,**kwargs):
            entered.set()
            await release.wait()
            return await original(*args,**kwargs)
        if late:
            app.bounded_s2s.cancel_session=held
        input_task=asyncio.create_task(edge(3,True))
        try:
            if late:
                await asyncio.wait_for(entered.wait(),1.)
                assert state().game_engine_state.phase=='demonstrate'
                await advance(late)
                if state().game_engine_state.demonstration_index != -1:
                    print(json.dumps(dict(proto=proto, delay=late, early_first=True,
                                          initial=sorted(initial), premature=sorted(wire.snapshot()))))
                    pytest.fail('first visible cue advanced while the initial dark frame was still undispatched')
                assert wire.snapshot() == initial
            release.set()
            result=await asyncio.wait_for(input_task,2.)
            assert result['reason'] in ('game_started','stale_session_generation')
            assert wire.snapshot() == set()
            stage=state().game_engine_state
            due=next_deadline(stage)
            delta=due-h.clock.now()
            if .001 < delta:
                await advance(delta-.001)
            assert wire.snapshot()==set()
            await advance(.002)
            assert wire.snapshot()=={BUTTON_FILL_ELEMENTS[stage.pattern[0]]}
            print(json.dumps(dict(proto=proto,delay=late,early_first=False,
                dark_before_flash=True,diff_ms=round(delta*1000,3),initial=sorted(initial))))
            assert delta==pytest.approx(.45,abs=.002)
            await edge(3,False)
            await silence()
        finally:
            app.bounded_s2s.cancel_session=original
            release.set()
            await asyncio.gather(input_task,return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize('proto',['legacy','fill_color'])
@pytest.mark.parametrize('band,keys',[('1-3',tuple(range(1,5))),
                                     ('4-5',tuple(range(1,8))),
                                     ('6-7',tuple(range(1,8)))])
@pytest.mark.parametrize('paced',[False,True])
async def test_slot_two_quiet_keeps_single_unmissable_target_and_fast_valid_progress(proto,band,keys,paced):
    async with phone(proto) as (h,wire,state,edge,advance,tap,silence):
        # Younger visitors retain the four-key teaching floor. For older
        # visitors all seven keys really are answers, including a short seven.
        state().age_band=band
        await tap(1)
        await edge(2,True)
        assert state().active_game_id=='catch_light'
        assert state().game_engine_state.phase=='playing'
        assert state().game_engine_state.age_band==band
        await advance(.042);await edge(2,False)
        assert wire.snapshot()=={BUTTON_FILL_ELEMENTS[1]}
        await advance(.7)
        assert wire.snapshot()=={BUTTON_FILL_ELEMENTS[1]} and state().game_engine_state.round==0
        visited=[]
        for i in keys:
            # Keep the actual first teaching circuit deterministic, not merely
            # whatever the engine happens to claim is the target.
            assert state().game_engine_state.target==i
            visited.append(i)
            if paced:
                # Through native HID and the real UART encoder, each settled
                # cue is exactly one fill: no residual old digit/emblem/fill.
                assert wire.snapshot()=={BUTTON_FILL_ELEMENTS[i]}
            if i==7:
                prior=state().game_engine_state.round
                assert (await edge(7,True))['reason']=='game_exit_pending'
                await advance(.07)
                assert state().game_engine_state.round==prior and state().mode=='game_active'
                if paced:
                    assert wire.snapshot()=={BUTTON_FILL_ELEMENTS[7]}
                assert (await edge(7,False))['reason']=='game_progress'
                await advance(.04)
            else:
                assert (await tap(i))[0]['reason']=='game_progress'
            assert state().game_engine_state.round==i
            assert state().mode=='game_active'
            if paced:
                await advance(.65)
        assert tuple(visited)==keys
        await advance(.65)
        target=state().game_engine_state.target
        assert wire.snapshot()=={BUTTON_FILL_ELEMENTS[target]}
        # The just-completed circuit ended on its last target, so seven is
        # either reserved (youngest) or a wrong answer (older). Neither tap
        # exits, and neither can increment the round.
        assert target!=7
        old_scope=h.stand.application._game_timer_scopes.get('stand')
        short=await tap(7)
        assert short[0]['reason']=='game_exit_pending'
        assert short[1]['reason']==('game_exit_aborted' if band=='1-3' else 'game_retry')
        assert state().mode=='game_active' and state().game_engine_state.round==len(keys)
        await advance(.65)
        assert wire.snapshot()=={BUTTON_FILL_ELEMENTS[target]}
        await tap(7, 1.6)
        assert state().mode=='game_menu' and state().game_engine_state is None
        if old_scope is not None:
            assert await h.stand.application._fire_game_timer('stand',old_scope) is None
        await silence()


@pytest.mark.asyncio
async def test_voice_instruction_ends_before_its_full_lead(tmp_path,spoken_assets):
    # The simulator delivers the matching owned spoken completion, not a guess
    # based on playing time; hardware keys are exercised in the paired quiet tests.
    h=PanelStand(tmp_path)
    try:
        h.app.voice_manifest.manifest=VoiceManifest(spoken_assets)
        h.app.audio.play_pcm_owned=lambda *args,**kwargs:None
        async def synth(text,token,cancelled): return AudioChunk((.06,-.06)*1200,24000,token)
        provider=h.app.bounded_s2s.tts
        getattr(provider,'delegate',provider).synthesize=synth
        await enter(h,up=True)
        state=h.state.game_engine_state
        assert state.phase=='demonstrate' and state.demonstration_index==-1
        assert next_deadline(state)-h.harness.clock.now()==pytest.approx(.45)
        await tick(h,.449)
        assert h.state.game_engine_state.demonstration_index==-1
        await tick(h,.002)
        assert h.state.game_engine_state.demonstration_index==0
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('proto',['legacy','fill_color'])
async def test_quiet_sequence_clean_fast_taps_retry_lift_and_back(proto):
    async with phone(proto) as (h,wire,state,edge,advance,tap,silence):
        await tap(1);await tap(3)
        app=h.stand.application
        st=state().game_engine_state
        assert st.phase=='demonstrate'
        for _ in range(2*len(st.pattern)+1):
            due=next_deadline(state().game_engine_state)
            await advance(max(due-h.clock.now(),0)+.001)
        assert state().game_engine_state.phase=='playing'
        wrong=next(btn for btn in range(1,5) if btn!=st.pattern[0])
        assert (await edge(wrong,True))['reason']=='game_sequence_retry'
        assert wire.snapshot()==set()
        begin=next_deadline(state().game_engine_state)-h.clock.now()
        assert begin==pytest.approx(.45)
        await advance(.041); await edge(wrong,False)
        run=state().game_engine_state.run_id
        await edge(0,False)  # Actual synthetic handset lift preserves the game.
        assert state().game_engine_state.run_id==run
        assert state().game_engine_state.phase=='demonstrate'
        await advance(.001)
        # The handset pictogram pulses immediately, without giving a false
        # first number or consuming the 450 ms all-buttons-dark lead.
        assert wire.snapshot()=={4}
        await advance(.125)
        assert wire.snapshot()==set()
        await advance(.24)
        assert wire.snapshot()==set()
        assert state().game_engine_state.run_id==run
        # Leave via the qualified game Back edge, not an optimistic lamp write.
        before=app._game_timer_scopes['stand']
        await tap(7,EXIT_READY_S+.025)
        assert state().mode in ('game_menu','root_menu')
        assert state().game_engine_state is None
        await advance(.8)
        assert await app._fire_game_timer('stand',before) is None

@pytest.mark.asyncio
@pytest.mark.parametrize('proto',['legacy','fill_color'])
async def test_press_during_dark_lead_has_no_speculative_fill_but_same_fast_answer_counts_later(proto):
    async with phone(proto) as (h,wire,state,edge,advance,tap,silence):
        await tap(1)
        await tap(3)
        current=state().game_engine_state
        answer=current.pattern[0]
        assert wire.snapshot()==set()
        line=len(wire.lines)
        await tap(answer,held=.044)
        assert wire.snapshot()==set() and len(wire.lines)==line
        assert state().game_engine_state.answer_index==0
        for _ in range(2*len(current.pattern)+1):
            due=next_deadline(state().game_engine_state)
            await advance(max(due-h.clock.now(),0)+.001)
        assert state().game_engine_state.phase=='playing'
        for button in current.pattern:
            await tap(button,held=.044)
        assert state().game_engine_state.round==1 and state().game_level==1
        assert state().game_engine_state.phase=='demonstrate'
        await silence()

@pytest.mark.asyncio
@pytest.mark.parametrize("proto", ["legacy", "fill_color"])
async def test_quiet_sequence_waits_for_host_write_of_dark_frame(proto):
    # Pauses the real serial adapter's first native line, not only the app
    # dispatch or registration. Keep the fake clock independent of I/O.
    import threading
    async with phone(proto) as (h, wire, state, edge, advance, tap, silence):
        await tap(1)
        before = len(wire.lines)
        assert wire.snapshot()
        app = h.stand.application
        loop = asyncio.get_running_loop()
        original = wire.write
        entered, release = asyncio.Event(), threading.Event()

        def blocked_first(payload):
            if not release.is_set():
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(2.0), "test transport was not released"
            return original(payload)

        wire.write = blocked_first
        # edge() drains synchronously in this fixture, so while holding the
        # native write use the actual normalized physical dispatch without
        # adding a presentation-layer flush.
        task = asyncio.create_task(h.stand.inject_physical(
            {"type":"button_pressed","button_id":3,"_source":"physical_hid","_hid_generation":1}))
        try:
            await asyncio.wait_for(entered.wait(), .5)
            assert state().active_game_id == "repeat_pattern"
            h.clock.advance(.510)
            await app.flush_game_timers()
            assert len(wire.lines) == before
            assert state().game_engine_state.demonstration_index == -1
            release.set()
            await asyncio.wait_for(task, 1.0)
            await advance(0.0)
            assert wire.snapshot() == set()
            assert next_deadline(state().game_engine_state) - h.clock.now() == pytest.approx(.450)
            await advance(.449)
            assert wire.snapshot() == set()
            await advance(.002)
            assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[state().game_engine_state.pattern[0]]}
            assert all(line.split(b',')[1] == b'0' for line in wire.lines[before:before+18])
            await silence()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            wire.write = original


def physical(stand, kind, button=None):
    payload = {"type": kind, "_source": "physical_hid", "_hid_generation": 1}
    if button is not None:
        payload["button_id"] = button
    return stand.inject_physical(payload)


@pytest.mark.asyncio
@pytest.mark.parametrize("proto", ["legacy", "fill_color"])
@pytest.mark.parametrize("exit_path", ["back", "lift_and_place"])
async def test_first_quiet_cue_does_not_return_after_exit_with_audio_cleanup_blocked(proto, exit_path):
    # The current Clinical reducer can intentionally carry a visual game
    # past the hook; verify hard hook-reset separately in exhibition mode.
    runtime = "exhibition" if exit_path == "lift_and_place" else "clinical"
    async with phone(proto, runtime_mode=runtime) as (h, wire, state, edge, advance, tap, silence):
        await tap(1)
        app = h.stand.application
        original = app.bounded_s2s.cancel_session
        entered, release = asyncio.Event(), asyncio.Event()

        async def hold_first(*args, **kwargs):
            if not entered.is_set():
                entered.set()
                await release.wait()
            return await original(*args, **kwargs)

        app.bounded_s2s.cancel_session = hold_first
        task = asyncio.create_task(edge(3, True))
        try:
            await asyncio.wait_for(entered.wait(), 1.0)
            assert state().game_engine_state is not None
            # Stock bounded audio cancellation must still fence old audio before
            # lighting. The first timer must not be armed during this wait.
            assert app._game_timer_scopes.get("stand") is None
            if exit_path == "back":
                # Selection is still physically down while its audio cleanup
                # is blocked. Release it without waiting for that owner: a
                # two-key overlap is not a qualified solo Back gesture.
                assert state().game_engine_state.held == (3,)
                released = await physical(h.stand, "button_released", 3)
                assert released['reason'] == 'game_released'
                assert state().game_engine_state.held == ()
                assert state().game_engine_state.waiting_quiet_first_frame
                assert app._game_timer_scopes.get('stand') is None
                await physical(h.stand, "button_pressed", 7)
                # Some age bands legitimately need to hold Back. Commit by
                # the existing exact duration; do not move the clock again
                # until the cancellation/exit is already owned.
                h.clock.advance(EXIT_READY_S + .025)
                await physical(h.stand, "button_released", 7)
                assert state().mode in ("game_menu", "root_menu")
            else:
                await physical(h.stand, "handset_up")
                assert state().handset == "up"
                placed = await physical(h.stand, "handset_down")
                assert placed["reason"] == "exhibition_reset"
            current = lambda: app.canonical_runtime.sessions.get("stand")
            assert current() is None or current().game_engine_state is None
            release.set()
            await asyncio.wait_for(task, 1.0)
            await advance(0.)
            now_lit = wire.snapshot()
            assert app._game_timer_scopes.get("stand") is None
            await advance(.9)
            assert current() is None or current().game_engine_state is None
            assert wire.snapshot() == now_lit
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            app.bounded_s2s.cancel_session = original


@pytest.mark.asyncio
@pytest.mark.parametrize("proto", ["legacy", "fill_color"])
@pytest.mark.parametrize("next_action", ["back", "retry"])
async def test_blocked_dark_write_returns_to_chooser_and_never_late_starts(proto, next_action):
    import threading
    async with phone(proto) as (h, wire, state, edge, advance, tap, silence):
        await tap(1)
        app = h.stand.application
        loop = asyncio.get_running_loop()
        original = wire.write
        entered, release = asyncio.Event(), threading.Event()

        def blocked_first(payload):
            if not release.is_set():
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(2.0), "test transport was not released"
            return original(payload)

        wire.write = blocked_first
        before = len(wire.lines)
        task = asyncio.create_task(physical(h.stand, "button_pressed", 3))
        try:
            await asyncio.wait_for(entered.wait(), .5)
            result = await asyncio.wait_for(task, 1.1)
            assert len(wire.lines) == before
            assert result['reason'] == 'quiet_sequence_output_unavailable'
            assert any(e.get('resolution') == 'quiet_sequence_dark_unconfirmed' for e in result['outputs'])
            assert not any(e.get('type') == 'game_started' for e in result['outputs'])
            assert result["canonical_state"]["mode"] == "game_menu"
            assert state().mode == "game_menu" and state().game_engine_state is None
            assert app._game_timer_scopes.get("stand") is None
            release.set()
            await advance(.9)
            assert state().mode == "game_menu" and state().game_engine_state is None
            after = wire.snapshot()
            assert after
            await advance(.8)
            assert after == wire.snapshot()
            await physical(h.stand, "button_released", 3)
            if next_action == 'back':
                await tap(7, .065)
                assert state().mode in ("root_menu", "menu_ready") and state().game_engine_state is None
            else:
                await tap(3)
                assert state().active_game_id == "repeat_pattern"
                assert state().game_engine_state.demonstration_index == -1
                assert wire.snapshot() == set()
                await advance(.451)
                assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[state().game_engine_state.pattern[0]]}
            await silence()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            wire.write = original


@pytest.mark.asyncio
@pytest.mark.parametrize("proto", ["legacy", "fill_color"])
async def test_releasing_selection_while_dark_write_is_pending_keeps_game_start(proto):
    import threading
    async with phone(proto) as (h,wire,state,edge,advance,tap,silence):
        await tap(1)
        loop = asyncio.get_running_loop()
        original = wire.write
        entered, release = asyncio.Event(), threading.Event()

        def blocked_first(payload):
            if not release.is_set():
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(2.)
            return original(payload)

        wire.write = blocked_first
        task = asyncio.create_task(physical(h.stand, 'button_pressed', 3))
        try:
            await asyncio.wait_for(entered.wait(), .5)
            run = state().game_engine_state.run_id
            h.clock.advance(.075)
            released = await asyncio.wait_for(physical(h.stand, 'button_released', 3), .4)
            assert released["reason"] == "game_released"
            assert state().game_engine_state.run_id == run
            release.set()
            await asyncio.wait_for(task, 1.)
            await advance(.510)
            assert state().game_engine_state.demonstration_index == 0
            assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[state().game_engine_state.pattern[0]]}
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            wire.write = original


@pytest.mark.asyncio
@pytest.mark.parametrize("proto", ["legacy", "fill_color"])
@pytest.mark.parametrize("handoff", ["back", "lift"])
async def test_pending_dark_writer_cannot_launch_in_wrong_view_and_can_yield_to_joined_handset(proto, handoff):
    import threading
    async with phone(proto) as (h, wire, state, edge, advance, tap, silence):
        await tap(1)
        app = h.stand.application
        loop = asyncio.get_running_loop()
        original = wire.write
        entered, release = asyncio.Event(), threading.Event()

        def blocked_first(payload):
            if not release.is_set():
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(2.)
            return original(payload)

        before = len(wire.lines)
        wire.write = blocked_first
        selecting = asyncio.create_task(physical(h.stand, 'button_pressed', 3))
        successor = None
        try:
            await asyncio.wait_for(entered.wait(), .5)
            run = state().game_engine_state.run_id
            if handoff == 'back':
                assert state().game_engine_state.held == (3,)
                released = await physical(h.stand, "button_released", 3)
                assert released['reason'] == 'game_released'
                assert state().game_engine_state.held == ()
                assert state().game_engine_state.waiting_quiet_first_frame
                assert app._game_timer_scopes.get('stand') is None
                await physical(h.stand, "button_pressed", 7)
                h.clock.advance(EXIT_READY_S + .025)
                await physical(h.stand, "button_released", 7)
                assert state().game_engine_state is None
            else:
                successor = asyncio.create_task(physical(h.stand, 'handset_up'))
                for _ in range(50):
                    if state().handset == 'up':
                        break
                    await asyncio.sleep(.002)
                assert state().handset == 'up' and state().game_engine_state.run_id == run
                h.clock.advance(.510)
                await app.flush_game_timers()
                assert state().game_engine_state.demonstration_index == -1
            assert len(wire.lines) == before
            release.set()
            await asyncio.wait_for(selecting, 1.)
            if successor is not None:
                await asyncio.wait_for(successor, 1.)
            await advance(0.)
            if handoff == 'back':
                after = wire.snapshot()
                await advance(.70)
                assert state().game_engine_state is None and wire.snapshot() == after
            else:
                assert wire.snapshot() == set()
                assert state().game_engine_state.run_id == run
                assert next_deadline(state().game_engine_state) - h.clock.now() == pytest.approx(.450)
                await advance(.451)
                assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[state().game_engine_state.pattern[0]]}
        finally:
            release.set()
            await asyncio.gather(selecting, *([successor] if successor else []), return_exceptions=True)
            wire.write = original


@pytest.mark.asyncio
@pytest.mark.parametrize("proto", ["legacy", "fill_color"])
async def test_timed_out_old_frame_cannot_close_same_run_with_new_dark_write(proto):
    import threading

    async with phone(proto) as (h, wire, state, edge, advance, tap, silence):
        await tap(1)
        app = h.stand.application
        output = h.stand.lighting_output
        loop = asyncio.get_running_loop()
        original_write = wire.write
        original_receive = app._receive_canonical_event
        first_written, second_written = threading.Event(), threading.Event()
        first_entered, second_entered = asyncio.Event(), asyncio.Event()
        fallback_entered, allow_fallback = asyncio.Event(), asyncio.Event()
        sends = []

        def block(entered, released):
            def write(payload):
                if not released.is_set():
                    loop.call_soon_threadsafe(entered.set)
                    assert released.wait(2.)
                return original_write(payload)
            return write

        async def pause_fallback(event, *args, **kwargs):
            if (event.event_type == "DialogueFallback" and event.source == "local_game_output"
                    and event.payload.get("reason") == "quiet_sequence_output_unavailable"):
                fallback_entered.set()
                await allow_fallback.wait()
            return await original_receive(event, *args, **kwargs)

        wire.write = block(first_entered, first_written)
        app._receive_canonical_event = pause_fallback
        try:
            start = asyncio.create_task(physical(h.stand, "button_pressed", 3))
            sends.append(start)
            await asyncio.wait_for(first_entered.wait(), .5)
            old_run = state().game_engine_state.run_id
            await asyncio.wait_for(fallback_entered.wait(), 1.1)
            assert state().mode == "game_active"
            assert state().game_engine_state.waiting_quiet_first_frame

            # An aborted quick Back on this game's actual hold-to-exit band
            # leaves the same run and handset in place but re-owns its frame.
            wire.write = block(second_entered, second_written)
            assert state().game_engine_state.held == (3,)
            released = await physical(h.stand, "button_released", 3)
            assert released['reason'] == 'game_released'
            assert state().game_engine_state.held == ()
            assert state().game_engine_state.waiting_quiet_first_frame
            assert app._game_timer_scopes.get('stand') is None
            await physical(h.stand, "button_pressed", 7)
            h.clock.advance(.065)
            successor = asyncio.create_task(physical(h.stand, "button_released", 7))
            sends.append(successor)
            async def wait_for_successor_batch():
                while output.diagnostics()["pending_batches"] == 0:
                    await asyncio.sleep(.002)
            await asyncio.wait_for(wait_for_successor_batch(), .4)
            first_written.set()
            await asyncio.wait_for(second_entered.wait(), .4)
            assert state().game_engine_state.run_id == old_run
            assert state().game_engine_state.waiting_quiet_first_frame
            assert state().game_engine_state.seven_exit_phase == "idle"
            assert state().handset == "down"
            allow_fallback.set()
            old = await asyncio.wait_for(start, .5)
            assert old["reason"] == "stale_session_generation"
            assert state().mode == "game_active" and state().game_engine_state.run_id == old_run
            assert app._game_timer_scopes.get("stand") is None
            second_written.set()
            await asyncio.wait_for(successor, 1.)
            await advance(.451)
            assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[state().game_engine_state.pattern[0]]}
            await silence()
        finally:
            first_written.set()
            second_written.set()
            allow_fallback.set()
            await asyncio.gather(*sends, return_exceptions=True)
            wire.write = original_write
            app._receive_canonical_event = original_receive


@pytest.mark.asyncio
async def test_public_ingress_cannot_claim_quiet_dark_write_failure():
    import threading
    from app.foundation.events import Event

    async with phone() as (h, wire, state, edge, advance, tap, silence):
        await tap(1)
        app = h.stand.application
        loop = asyncio.get_running_loop()
        original = wire.write
        entered, release = asyncio.Event(), threading.Event()

        def block(payload):
            if not release.is_set():
                loop.call_soon_threadsafe(entered.set)
                assert release.wait(2.)
            return original(payload)

        wire.write = block
        task = asyncio.create_task(physical(h.stand, "button_pressed", 3))
        try:
            await asyncio.wait_for(entered.wait(), .5)
            run = state().game_engine_state.run_id
            result = await app.receive_async(Event("DialogueFallback", "stand", 200,
                app.now(), "local_game_output",
                {"reason":"quiet_sequence_output_unavailable", "game_run_id":run}, "untrusted-lane", h.clock.now()))
            assert result["reason"] == "dialogue_fallback_untrusted"
            assert state().mode == "game_active" and state().game_engine_state.run_id == run
            release.set()
            await asyncio.wait_for(task, 1.)
            await advance(.451)
            assert wire.snapshot() == {BUTTON_FILL_ELEMENTS[state().game_engine_state.pattern[0]]}
            await silence()
        finally:
            release.set()
            await asyncio.gather(task, return_exceptions=True)
            wire.write = original


@pytest.mark.asyncio
@pytest.mark.parametrize("proto", ["legacy", "fill_color"])
async def test_current_dark_write_error_returns_to_chooser_once(proto):
    async with phone(proto) as (h, wire, state, edge, advance, tap, silence):
        await tap(1)
        original = wire.write
        failures = []

        def fail_first_batch(payload):
            if len(failures) < 2:
                failures.append("synthetic_only")
                raise OSError("synthetic short-lived native output failure")
            return original(payload)

        wire.write = fail_first_batch
        try:
            result = await physical(h.stand, 'button_pressed', 3)
            assert len(failures) == 2
            assert result['reason'] == 'quiet_sequence_output_unavailable'
            assert result["canonical_state"]["mode"] == "game_menu"
            assert not any(e.get("type") == "game_started" for e in result["outputs"])
            await advance(.75)
            assert state().mode == "game_menu" and state().game_engine_state is None
            assert wire.snapshot()
            await silence()
        finally:
            wire.write = original
