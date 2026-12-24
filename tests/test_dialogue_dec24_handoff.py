"""Conversation acceptance: real app callbacks with synthetic ASR/HID/PCM fixtures."""
import pytest
from test_voice_goodbye import phone, dialogue, talk, sink, finish

@pytest.mark.asyncio
@pytest.mark.parametrize('offer', [False, True])
async def test_goodbye_after_turn_or_during_unfinished_offer(tmp_path, offer):
    async with phone(tmp_path, card=False) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        sink(h)
        if offer:
            # Race: the game offer has been reserved but its prompt has not completed.
            h.state.pending_game_offer = 'catch_light'
            h.state.game_offer_id = 'synthetic-offer'
            h.state.game_offer_ready = False
        result = await talk(h, 'Ну всё, пока, Мишка!')
        assert result['reason'] == 'dialogue_goodbye'
        assert h.state.pending_game_offer is None
        await finish(h,adv,first_home=True)
        assert not h.state.root_menu_heard
        await talk(h, 'Мишка, повтори меню.')
        if h.state.active_audio_id == 'SECTION_ROOT': await h.done()
        assert h.state.active_audio_id == 'PHRASE_008'
        await h.done()
        assert h.state.root_menu_heard

@pytest.mark.asyncio
@pytest.mark.parametrize('restart', [False, True])
async def test_quiet_pickup_chat_real_home_then_second_deadline(tmp_path, restart):
    async with phone(tmp_path, card=False) as (h,tap,edge,adv,_):
        await dialogue(h,tap,edge,adv)
        sid='stand'; clock=h.harness.clock
        owner=h.app._engagement_owners[sid]
        assert owner['stage']=='chat'
        epoch=h.app._session_epochs.get(sid,0)
        clock.advance(owner['deadline']-clock.now())
        result=(await h.app.expire_engagement_sessions())[0]
        assert result['reason']=='dialogue_idle_menu' and h.state.mode=='root_menu'
        assert h.app._session_epochs.get(sid,0)==epoch and h.state.interaction_open
        assert h.app._engagement_owners[sid]['stage']=='home'
        assert h.state.active_audio_id == 'SECTION_ROOT'
        await h.done()
        assert not h.state.active_audio_id and not h.state.root_menu_heard
        await adv(1.25)
        assert not h.state.interaction_idle
        assert any(h.qaoutput.snapshot().values())
        deadline=h.app._engagement_owners[sid]['deadline']
        clock.advance(deadline-clock.now()-.3)
        if restart:
            await tap(6)
            assert h.state.mode=='bear_dialogue'
        clock.advance(.31)
        results=await h.app.expire_engagement_sessions()
        if restart:
            assert not results and h.state.mode=='bear_dialogue'
        else:
            assert results[0]['reason']=='interaction_idle'
            assert h.state.interaction_idle and h.app._session_epochs.get(sid,0)==epoch+1
            assert not any(h.qaoutput.snapshot().values())

@pytest.mark.parametrize('text,result',[
    ('Давай поиграем в света.', 'Давай поиграем со светом.'),
    ('Поиграем в света?', 'Поиграем со светом?'),
    ('Света играет с тенью. Много света.', 'Света играет с тенью. Много света.'),
    ('Давай поиграем в цвета.', 'Давай поиграем в цвета.'),
    ('«Поиграем в света» — название.', '«Поиграем в света» — название.'),
    ('Ого! Поиграем в света?', 'Поиграем со светом?')])
def test_spoken_invitations_not_names_or_colour_games(text,result):
    from app.foundation.spoken_wording import dialogue_wording
    assert dialogue_wording(text)==result

@pytest.mark.asyncio
async def test_observed_chat_reports_first_real_native_write(monkeypatch):
    from test_stream_pcm_worker_loop import install_native
    from test_session_journal_s2s_observer import engine, context, NativeTTS
    from app.foundation.s2s import SoundDevicePlaybackController
    states=[]
    writes=[]
    class Stream:
        def start(self): pass
        def stop(self): pass
        def abort(self): pass
        def close(self): pass
        def write(self, values): writes.append(len(values))
    install_native(monkeypatch, Stream())
    def observe(e):
        states.append(e['state'])
        if e['state']=='started': assert sum(writes)>0 and 'operator_pcm_written' not in e
    e=engine(observe,tts=NativeTTS())
    e.playback=SoundDevicePlaybackController()
    await e.run_text_turn('Расскажи о лесе.',context())
    assert states==['planned','dispatch_started','started','completed']

@pytest.mark.asyncio
@pytest.mark.parametrize('structured',[True,False])
@pytest.mark.parametrize('node',['bear_dialogue','game_active'])
async def test_corrected_generated_invitation_crosses_original_safety_gate(structured,node):
    from test_generated_bear_wording import SplitModel, context, engine, TTS
    from app.foundation.validation import ValidationDecision
    model=SplitModel(structured, 'Ого! Давай поиграем в света.')
    e=engine(model); e.tts=render=TTS()
    calls=[]
    async def verify(text,**options):
        calls.append(text); return ValidationDecision('allow',True,'fixture',1.,'fixture')
    e.response_validator.validate=verify
    ctx=context()
    ctx.node_id=node
    result=await e.run_text_turn('Мне нравится свет от фонарика.',ctx)
    assert 'Ого! Давай поиграем в света.' in calls
    if node=='bear_dialogue':
        # Better wording cannot bypass the existing ban on an unrequested game offer.
        assert result.fallback_reason and not render.texts
        return
    assert 'Давай поиграем со светом.' in calls
    assert result.chunks==('Давай поиграем со светом.',)
    assert render.texts==list(result.chunks)


@pytest.mark.asyncio
async def test_real_path_exposes_only_technical_stages_of_structured_answer():
    import json
    from test_bear_dialogue_failure_recovery import context, engine

    class Model:
        supports_dialogue_json = True

        async def stream(self, _messages, *_args, **_kwargs):
            yield '{"type":"say",'
            yield '"text":"Белки живут в дуплах."}'

        stream_dialogue = stream

    e, ctx = engine(Model()), context()
    try:
        result = await e.run_text_turn('Где живут белки?', ctx)
        assert not result.fallback_reason
        report = e.metrics.completed_voice_turns[-1]
        assert report['outcome'] == 'completed'
        durations = report['durations_ms']
        keys = ('llm_request_to_dispatch_ms', 'dispatch_to_first_token_ms',
                'first_token_to_clean_terminal_ms', 'spoken_validation_ms')
        assert all(durations[k] is not None and durations[k] >= 0 for k in keys)
        assert all(needle not in json.dumps(report,ensure_ascii=False)
                   for needle in ('белки', 'Белки', 'дуплах', 'Где живут'))
    finally:
        await e.cancel_session(ctx.session_id)
