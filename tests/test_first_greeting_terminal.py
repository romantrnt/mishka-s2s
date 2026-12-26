"""Actual completed vs unconfirmed authored greetings on the real app owner."""
import pytest
from test_dialogue_json_contract import wire
from test_dialogue_json_lifecycle import install
from test_conversation_focus import statement
from test_panel_session_actions import PanelStand
from test_handset_menu_refresh import silent_entry
from test_opening_subject_boundaries import drain
from test_home_mixed_help_confidence import pcm
from test_opening_subject import setup,hear

DAY='Привет! Давай поболтаем. Я слушаю.'
NO_GREETING='Я тебя слушаю. Рассказывай.'
CHILD='Привет, Мишка. Мы с папой сделали кормушку.'
GOOD='Теперь птицам будет где поесть.'


def select(monkeypatch, cue):
    if cue==NO_GREETING:
        from test_night_starter_feeder_acceptance import approved_fixture_cue
        approved_fixture_cue(monkeypatch,cue)
    else:
        monkeypatch.setattr('app.foundation.clinic_content.choice', lambda lines:cue if cue in lines else lines[0])


@pytest.mark.asyncio
async def test_real_quiet_pickup_delivered_greeting_not_repeated_in_answer(monkeypatch,tmp_path):
    select(monkeypatch,DAY)
    requests=wire(monkeypatch,statement('Привет! '+GOOD))
    h=PanelStand(tmp_path,identity=False)
    try:
        install(h)
        await silent_entry(h,identity=False)
        await h.key(6)
        assert h.state.mode=='awaiting_handset' and not h.state.dialogue_memory.greeting_exchanged
        await h.simulator.action({'action':'handset','state':'up'})
        await drain(h)
        assert h.state.mode=='bear_dialogue' and not requests
        sid='stand';ctx=h.app.conversation_contexts[sid]
        assert ctx.history==[('',DAY)]
        render=h.app.bounded_s2s.tts; start=len(render.texts)
        assert (await pcm(h,CHILD,.99))[0]['reason']=='dialogue_turn'
        assert len(requests)==1
        assert ' '.join(render.texts[start:])==GOOD
        assert h.app.conversation_contexts[sid].history[-1]==(CHILD,GOOD)
        assert 'CURRENT_GREETING_POLICY=repeat_greeting' in requests[0]['messages'][0]['content']
        assert h.state.dialogue_memory.greeting_exchanged
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('known',[False,True])
async def test_exact_owned_greeting_only_natural_terminal_marks_current_visit(monkeypatch,tmp_path,known):
    select(monkeypatch,DAY)
    h,_=await setup(monkeypatch,tmp_path,warmup=False);sid=h.state.session_id
    try:
        if known:
            h.state.display_name='Рома';h.state.onboarding_name_collected=True
        await h.key(6)
        lease=dict(h.app._active_audio[sid])
        assert not h.state.dialogue_memory.greeting_exchanged
        await h.send('AudioCompleted',{**lease,'response_id':'DIALOGUE_INTRO','playback_id':'stale'})
        assert not h.state.dialogue_memory.greeting_exchanged
        await h.done()
        assert h.state.dialogue_memory.greeting_exchanged
        assert h.app.conversation_contexts[sid].greeting_exchanged
        assert h.app.conversation_contexts[sid].history==[('', 'Привет, Рома! Давай поболтаем. Я слушаю.' if known else DAY)]
        # Explicit genuine terminal/reset, not a simulator hook event
        # which may remain unaccepted in this root-menu fixture.
        await h.send('SessionReset')
        assert not h.state.dialogue_memory.greeting_exchanged and sid not in h.app.conversation_contexts
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('cue,failed',[(DAY,True),(NO_GREETING,False)])
async def test_failed_or_non_greeting_prompt_does_not_mark_greeting(monkeypatch,tmp_path,cue,failed):
    select(monkeypatch,cue)
    h,_=await setup(monkeypatch,tmp_path,warmup=False);sid=h.state.session_id
    try:
        await h.key(6);lease=dict(h.app._active_audio[sid])
        if failed:
            await h.send('AudioFailed',{**lease,'response_id':'DIALOGUE_INTRO'})
            await h.send('AudioCompleted',{**lease,'response_id':'DIALOGUE_INTRO'})
        else:
            await h.done()
        assert not h.state.dialogue_memory.greeting_exchanged
        ctx=h.app.conversation_contexts.get(sid)
        assert ctx is None or not ctx.greeting_exchanged
    finally:await h.close()
