"""Owned timers/audio drive the actual stable-menu pattern game."""
import pytest
import pytest_asyncio
from app.foundation.api import build_application
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.game_engine import game_answer_buttons
from app.foundation.lighting import BUTTON_FILL_ELEMENTS


@pytest_asyncio.fixture
async def sequence_game():
    clock=[100.]
    app,*_=build_application(settings=Settings(profile='mock',runtime_mode='clinical'),
                            monotonic_now=lambda:clock[0],background_scheduler=False)
    import asyncio
    from app.foundation.s2s import AudioChunk, MockTTSProvider
    class CheapMockTTS(MockTTSProvider):
        async def synthesize(self,text,token,cancelled):
            await asyncio.sleep(0)
            if cancelled():
                raise asyncio.CancelledError
            return AudioChunk((.05,-.05)*1200,24000,token)
    # Control tests exercise the real owned renderer, not waveform generation cost.
    app.bounded_s2s.tts.delegate=CheapMockTTS()
    seq=0
    async def send(kind,button=None,text=None,**payload):
        nonlocal seq
        seq+=1
        if button is not None:payload['button_id']=button
        return await app.receive_async(Event(kind,'sequence',seq,clock[0],'test',payload,
            f'seq:{seq}',clock[0]),text)
    async def choose(up=False,seed=None):
        if up:await send('HandsetLifted')
        await send('ButtonPressed',1);await send('ButtonReleased',1)
        if seed is not None:
            # Pin only the generated menu entropy; use the real action to
            # create the game, its pattern and LED/audio owners.
            app.canonical_runtime.sessions['sequence'].game_entry_seed=seed
        await send('ButtonPressed',3);await send('ButtonReleased',3)
        assert app.canonical_runtime.sessions['sequence'].active_game_id=='repeat_pattern'
    def frame(buttons):
        ids={BUTTON_FILL_ELEMENTS[b] for b in buttons}
        assert app.led.output.snapshot()=={str(i):int(i in ids) for i in range(18)}
    async def tick():
        scope=app._game_timer_scopes['sequence']
        clock[0]=scope[-1]
        results=await app.flush_game_timers()
        assert len(results)==1
        return results[0]
    async def terminal(kind='AudioCompleted',owner=None):
        owner=owner or dict(app._active_audio['sequence'])
        return await send(kind,**owner,response_id=owner['content_id'])
    try:yield app,clock,send,choose,frame,tick,terminal
    finally:await app._cleanup_session_resources('sequence')


@pytest.mark.asyncio
async def test_actual_demo_frames_then_input_and_endless_progress(sequence_game):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    await choose()
    state=app.canonical_runtime.sessions['sequence']
    previous=()
    for level in range(5):
        assert state.game_engine_state.phase=='demonstrate'
        pattern=state.game_engine_state.pattern
        # Quiet mode teaches by adding one cue to the same learned phrase,
        # then starts a fresh two-light phrase after the age-specific cap.
        assert len(pattern)==2+level%4
        if level%4:
            assert pattern[:len(previous)]==previous
        previous=pattern
        if not level:frame([])
        await tick()
        for button in pattern:
            frame([button])
            deadline=app._game_timer_scopes['sequence'][-1]
            clock[0]=deadline-.001
            assert await app.flush_game_timers()==[]
            await tick();frame([]);await tick()
        assert state.game_engine_state.phase=='playing'
        frame(game_answer_buttons(state.game_engine_state))
        for button in pattern:
            pressed=await send('ButtonPressed',button)
            clock[0]+=.06
            released=await send('ButtonReleased',button)
            result=released if button==7 else pressed
            assert state.game_engine_state.held==()
        assert result['reason']=='game_progress'
        assert state.game_level==level+1 and state.game_progress['repeat_pattern']==level+1
    assert state.mode=='game_active' and 'sequence' in app._game_timer_scopes
    assert 'sequence' not in app._active_audio


@pytest.mark.asyncio
async def test_wrong_answer_replays_and_demo_held_key_cannot_score(sequence_game):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    await choose();state=app.canonical_runtime.sessions['sequence']
    first=state.game_engine_state.pattern[0]
    held=next(button for button in state.game_engine_state.pattern if button!=7)
    await send('ButtonReleased',held);await send('ButtonPressed',held)
    for _ in range(1+2*len(state.game_engine_state.pattern)):await tick()
    assert state.game_engine_state.phase=='playing'
    assert (await send('ButtonPressed',held))['reason']=='button_held'
    assert state.game_engine_state.answer_index==0
    await send('ButtonReleased',held)
    await send('ButtonReleased',first);await send('ButtonPressed',first)
    if first==7:await send('ButtonReleased',first)
    assert state.game_engine_state.answer_index==1
    expected=state.game_engine_state.pattern[1]
    wrong=next(b for b in game_answer_buttons(state.game_engine_state) if b!=expected and b!=7)
    await send('ButtonReleased',wrong)
    assert (await send('ButtonPressed',wrong))['reason']=='game_sequence_retry'
    assert state.game_engine_state.phase=='demonstrate' and state.game_engine_state.round==0
    frame([]);await tick();frame([state.game_engine_state.pattern[0]])


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal_kind',['AudioCompleted','AudioFailed'])
async def test_owned_start_and_prompt_terminal_start_one_demo(sequence_game,terminal_kind):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    await choose(up=True);state=app.canonical_runtime.sessions['sequence']
    assert state.game_engine_state.phase=='instruction' and 'sequence' not in app._game_timer_scopes
    start=dict(app._active_audio['sequence']);assert start['content_id']=='PHRASE_020'
    await terminal(terminal_kind,start)
    prompt=dict(app._active_audio['sequence']);assert prompt['content_id']=='GAME_PROMPT'
    assert 'sequence' not in app._game_timer_scopes
    # A failed complete question exits; a failed optional start phrase still
    # proceeds to this valid owned prompt.
    await terminal('AudioCompleted',prompt)
    frame([]);await tick();frame([state.game_engine_state.pattern[0]])
    scope=app._game_timer_scopes['sequence']
    await terminal(terminal_kind,start);await terminal('AudioCompleted',prompt)
    assert app._game_timer_scopes['sequence']==scope
    for _ in range(2*len(state.game_engine_state.pattern)):await tick()
    assert state.game_engine_state.phase=='playing'
    assert app._active_audio['sequence']['content_id']=='PHRASE_042'


@pytest.mark.asyncio
@pytest.mark.parametrize('seed,expected',[(0,(7,4)),(20,(6,7))])
async def test_clinical_hangup_during_prompt_starts_silent_demo(sequence_game,seed,expected):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    await choose(up=True,seed=seed);await terminal()
    old=dict(app._active_audio['sequence'])
    await send('HandsetPlaced');state=app.canonical_runtime.sessions['sequence']
    frame([]);await tick();frame([state.game_engine_state.pattern[0]])
    assert 'sequence' not in app._active_audio
    for _ in range(2*len(state.game_engine_state.pattern)):await tick()
    frame(game_answer_buttons(state.game_engine_state));assert 'sequence' not in app._active_audio
    await terminal('AudioFailed',old)
    frame(game_answer_buttons(state.game_engine_state))
    pattern=state.game_engine_state.pattern
    assert pattern==expected
    for index,button in enumerate(pattern):
        before=state.game_engine_state.round
        pressed=await send('ButtonPressed',button)
        if button==7:
            assert pressed['reason']=='game_exit_pending'
            assert state.game_engine_state.round==before and state.game_engine_state.answer_index==index
        clock[0]+=.06
        released=await send('ButtonReleased',button)
        result=released if button==7 else pressed
        assert result['reason']==('game_progress' if index+1==len(pattern) else 'game_sequence_partial')
        assert state.game_engine_state.held==()
    assert state.game_level==1


@pytest.mark.asyncio
@pytest.mark.parametrize('action',['help','exit','reset','disconnect'])
async def test_late_demo_step_does_not_overwrite_new_owner(sequence_game,action):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    await choose();old=app._game_timer_scopes['sequence']
    if action=='help':
        await send('HandsetLifted')
        await send('SpeechReceived',text='Позови взрослого')
    elif action=='exit':
        await send('ButtonPressed',7)
        for _ in range(6):await tick()
        assert app.canonical_runtime.sessions['sequence'].game_engine_state.seven_exit_phase=='progress'
        await tick()
        assert app.canonical_runtime.sessions['sequence'].mode in {'game_menu','root_menu'}
        assert app.canonical_runtime.sessions['sequence'].game_engine_state is None
    elif action=='reset':await send('SessionReset')
    else:await send('HardwareDisconnected')
    assert app.canonical_runtime.sessions['sequence'].mode!='game_active'
    before=dict(app.led.output.snapshot());clock[0]=1000.
    assert await app._fire_game_timer('sequence',old) is None
    assert app.led.output.snapshot()==before


@pytest.mark.asyncio
async def test_sequence_hint_replays_are_bounded_by_existing_age_policy(sequence_game):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    await choose();state=app.canonical_runtime.sessions['sequence']
    for _ in range(1+2*len(state.game_engine_state.pattern)):await tick()
    for count in (1,2):
        await tick()
        assert state.game_engine_state.phase=='demonstrate'
        assert state.game_engine_state.hints_emitted==count
        for _ in range(1+2*len(state.game_engine_state.pattern)):await tick()
        assert state.game_engine_state.hints_emitted==count and state.game_engine_state.round==0
    await tick()
    assert 'sequence' not in app._game_timer_scopes
    assert state.game_engine_state.phase=='playing' and state.game_engine_state.round==0


@pytest.mark.asyncio
async def test_start_recording_dispatch_failure_still_owns_a_valid_pattern_prompt(sequence_game):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    def fail(*args,**kwargs):raise OSError('speaker unavailable')
    app.audio.play_owned=fail
    await choose(up=True);state=app.canonical_runtime.sessions['sequence']
    assert state.game_engine_state.phase=='instruction'
    assert app._active_audio['sequence']['content_id']=='GAME_PROMPT'
    await terminal()
    frame([]);await tick();frame([state.game_engine_state.pattern[0]])
    await tick();frame([])


@pytest.mark.asyncio
async def test_exhibition_full_path_hangup_cancels_demo():
    from test_profile_onboarding import Harness,card
    h=Harness(card(age=4))
    try:
        await h.ready();await h.lift();await h.complete();await h.complete()
        # The first root tap opens games; the next chooses its third slot.
        for b in (1,3):
            await h.send('ButtonPressed',{'button_id':b});await h.send('ButtonReleased',{'button_id':b})
        assert h.state.active_game_id=='repeat_pattern'
        assert h.state.game_engine_state.phase=='instruction'
        await h.complete();assert h.state.active_audio_id=='GAME_PROMPT'
        await h.complete();sid=h.boundary.session_id
        scope=h.app._game_timer_scopes[sid]
        assert h.state.game_engine_state.phase=='demonstrate'
        await h.send('HandsetPlaced')
        assert sid not in h.app._game_timer_scopes
        assert not any(h.app.led.output.snapshot().values())
        h.clock[0]=scope[-1]
        assert await h.app._fire_game_timer(sid,scope) is None
        assert not any(h.app.led.output.snapshot().values())
    finally:await h.close()


@pytest.mark.asyncio
async def test_spoken_repeat_hint_waits_for_owned_prompt_before_flashing(sequence_game):
    app,clock,send,choose,frame,tick,terminal=sequence_game
    await choose(up=True);await terminal();await terminal()
    state=app.canonical_runtime.sessions['sequence']
    for _ in range(1+2*len(state.game_engine_state.pattern)):await tick()
    await terminal();await tick()
    assert state.game_engine_state.phase=='instruction' and 'sequence' not in app._game_timer_scopes
    frame([])
    owner=dict(app._active_audio['sequence']);assert owner['content_id']=='PHRASE_041'
    await terminal('AudioCompleted',owner)
    assert state.game_engine_state.phase=='demonstrate'
    frame([]);await tick();frame([state.game_engine_state.pattern[0]])


@pytest.mark.asyncio
@pytest.mark.parametrize('proto',['legacy','fill_color'])
@pytest.mark.parametrize('seed,expected',[(0,(7,4)),(20,(6,7)),(5,(5,3))])
async def test_actual_uart_success_lands_on_next_pattern_before_demo_deadline(sequence_game,proto,seed,expected):
    from app.foundation.lighting import PhysicalLightingOutput,SerialLightingAdapter
    from app.foundation.stand import UARTLEDController
    from test_lighting_scenario_wire import Wire
    app,clock,send,choose,frame,tick,terminal=sequence_game
    old_led=app.led
    wire=Wire()
    transport=SerialLightingAdapter('/synthetic-only',transport=wire,digit_mode=proto)
    transport.open()
    output=PhysicalLightingOutput(transport)
    app.led=UARTLEDController(None,output=output,
        monotonic_now=lambda:clock[0],background_scheduler=False)

    def written_frame(buttons):
        output.flush()
        frame(buttons)
        assert wire.snapshot()=={BUTTON_FILL_ELEMENTS[b] for b in buttons}

    try:
        await choose(seed=seed)
        state=app.canonical_runtime.sessions['sequence']
        pattern=state.game_engine_state.pattern
        assert pattern==expected
        written_frame([])
        for _ in range(1+2*len(pattern)):await tick()
        assert state.game_engine_state.phase=='playing'
        written_frame(game_answer_buttons(state.game_engine_state))
        scored_at=None
        for index,button in enumerate(pattern):
            before=state.game_engine_state.round
            pressed=await send('ButtonPressed',button)
            if button==7:
                assert pressed['reason']=='game_exit_pending'
                assert state.game_engine_state.round==before and state.game_engine_state.answer_index==index
            if button!=7 and index+1==len(pattern):
                scored_at=clock[0]
            clock[0]+=.06
            # Reproduce the exact formerly random failure: seven is pressed
            # while the previous six is still physically held. No score or
            # exit is allowed, even if the overlapping seven is held long.
            if seed==20 and index==0:
                assert pressed['reason']=='game_sequence_partial'
                overlap=await send('ButtonPressed',7)
                assert overlap['reason']=='game_held' and state.game_engine_state.seven_exit_phase=='idle'
                clock[0]+=1.6
                await app.flush_game_timers()
                assert state.mode=='game_active' and state.game_engine_state.round==0
                assert state.game_engine_state.answer_index==1
                assert (await send('ButtonReleased',7))['reason']=='game_released'
            released=await send('ButtonReleased',button)
            result=released if button==7 else pressed
            assert result['reason']==('game_progress' if index+1==len(pattern) else 'game_sequence_partial')
            if button==7 and index+1==len(pattern):
                scored_at=clock[0]
            assert state.game_engine_state.held==()
        assert state.game_level==1 and scored_at is not None
        next_engine=state.game_engine_state
        assert next_engine.phase=='demonstrate' and not next_engine.demonstration_on
        assert next_engine.demonstration_deadline==pytest.approx(scored_at+.35+.45)
        # Any 4x80ms feedback must finish before the first 700ms demo dwell;
        # measure from the edge that actually scored (press or seven release).
        clock[0]=scored_at+.321
        app.led.advance_effects(clock[0])
        assert app.led.exhibition_effects.effect=='idle'
        assert clock[0]<app._game_timer_scopes['sequence'][-1]
        written_frame([])
        clock[0]=scored_at+.799
        assert await app.flush_game_timers()==[]
        written_frame([])
        await tick()
        written_frame([next_engine.pattern[0]])
        assert app._game_timer_scopes['sequence'][-1]==pytest.approx(clock[0]+.7)
        old_scope=app._game_timer_scopes['sequence']
        # A new solo long seven during the next demonstration still exits.
        assert (await send('ButtonPressed',7))['reason']=='game_exit_pending'
        clock[0]+=1.6
        await app.flush_game_timers()
        assert state.mode in {'game_menu','root_menu'} and state.game_engine_state is None
        await send('ButtonReleased',7)
        output.flush()
        after=wire.snapshot()
        assert await app._fire_game_timer('sequence',old_scope) is None
        output.flush()
        assert wire.snapshot()==after
    finally:
        app.led=old_led
        output.close()
        transport.close()


@pytest.mark.asyncio
async def test_spoken_reminder_keeps_partial_sequence_across_owned_instruction(sequence_game):
    from app.foundation.game_engine import next_deadline
    app, clock, send, choose, frame, tick, terminal = sequence_game
    await choose(up=True)
    await terminal(); await terminal()
    state = app.canonical_runtime.sessions['sequence']
    pattern = state.game_engine_state.pattern
    for _ in range(1 + 2 * len(pattern)):
        await tick()
    assert state.game_engine_state.phase == 'playing'
    await terminal()  # PHRASE_042 handoff
    old = app._game_timer_scopes['sequence']
    clock[0] = old[-1] - .2
    await send('ButtonPressed', pattern[0]); clock[0] += .06
    await send('ButtonReleased', pattern[0])
    assert state.game_engine_state.answer_index == 1
    assert next_deadline(state.game_engine_state) > old[-1] + 1.
    clock[0] = old[-1] + .1
    assert await app._fire_game_timer('sequence', old) is None
    await tick()  # delayed automatic reminder, not a mistake
    assert state.game_engine_state.phase == 'instruction'
    assert state.game_engine_state.answer_index == 1
    assert 'sequence' not in app._game_timer_scopes
    owner = dict(app._active_audio['sequence'])
    assert owner['content_id'] == 'PHRASE_041'
    await terminal(owner=owner)
    assert state.game_engine_state.phase == 'demonstrate'
    assert state.game_engine_state.answer_index == 1
    frame([])
    for button in pattern[1:]:
        await tick(); frame([button])
        await tick(); frame([])
    await tick()
    assert state.game_engine_state.phase == 'playing' and state.game_engine_state.answer_index == 1
    await terminal()  # PHRASE_042 for remaining cues
    await send('ButtonPressed', pattern[1]); clock[0] += .06
    result = await send('ButtonReleased', pattern[1])
    assert state.game_engine_state.round == 1 and state.game_engine_state.answer_index == 0
    assert state.mode == 'game_active'
