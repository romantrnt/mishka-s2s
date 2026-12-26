"""User's feeder example; real app and PCM owner, synthetic model/ASR/audio only.

DAY is one explicitly approved *test-only* authored cue, not the shipped
repertoire. EXISTING is the actual shipped public day-context invitation.
"""
import asyncio
import json
from dataclasses import replace

import pytest
from test_opening_subject import setup, hear
from test_dialogue_json_contract import wire

DAY='Как сегодня прошёл твой день?'
EXISTING='Что тебя сегодня удивило?'
CHILD='Привет, Мишка. Мы с папой сделали кормушку'
ACK='Здорово! Теперь птицам будет где поесть.'


def approved_fixture_cue(monkeypatch, cue):
    from app.foundation import clinic_content as content, owned_speech
    from app.foundation.voice_controls import _declared_topic
    # Deliberately inject a reviewed historical question in this owner/turn
    # regression fixture; production bare entry never selects that question.
    for attr in ('CHAT_OPEN','CHAT_YOUNG'):
        old=getattr(content,attr)
        if cue not in old:
            monkeypatch.setattr(content,attr,(*old,cue))
    monkeypatch.setattr(content,'_CHAT_INVITATIONS',content._CHAT_INVITATIONS|{cue})
    monkeypatch.setattr(content,'FREE_CHAT_INTROS',content.FREE_CHAT_INTROS|{cue})
    monkeypatch.setattr(owned_speech,'_PUBLIC_DIALOGUE_INTROS',owned_speech._PUBLIC_DIALOGUE_INTROS|{cue})
    original=content.ChatInvitations.select
    monkeypatch.setattr(content.ChatInvitations,'select',
        lambda self,state,request=None: original(self,state,request) if _declared_topic(request or '') else cue)


def responses(monkeypatch, cue, *, repeat):
    items=iter([cue,ACK] if repeat else [ACK])
    return wire(monkeypatch,lambda _:json.dumps({'type':'say','text':next(items)},ensure_ascii=False))


def capture_ports(h):
    typed,generated=[],[]
    play=h.app.audio.play_pcm_owned
    def owned(handle,audio):
        typed.append((handle,audio))
        return play(handle,audio)
    h.app.audio.play_pcm_owned=owned
    port=h.app.bounded_s2s.playback
    original=port.play
    async def actual_pcm(audio):
        generated.append(audio)
        return await original(audio)
    port.play=actual_pcm
    return typed,generated


def assert_actual_pcm(h,sid,generated,rendered):
    assert generated and all(a.session_id==sid and not h.app.bounded_s2s.cancel.cancelled(sid,a.token) and a.samples for a in generated)
    assert ' '.join(rendered)==ACK
    assert DAY not in ' '.join(rendered) and EXISTING not in ' '.join(rendered)
    assert not h.app.bounded_s2s.active_queues


def assert_messages(requests,cue,*,delivered,repeated):
    assert len(requests)==(2 if repeated else 1)
    exact=[{'role':'assistant','content':cue}] if delivered else []
    expected=exact+[{'role':'user','content':CHILD}]
    for request in requests:
        assert [m for m in request['messages'] if m['role']!='system']==expected


@pytest.mark.asyncio
@pytest.mark.parametrize('cue',[DAY,EXISTING])
async def test_feeder_reply_after_actual_complete_starter(monkeypatch,tmp_path,cue):
    h,_=await setup(monkeypatch,tmp_path,warmup=False);sid=h.state.session_id
    approved_fixture_cue(monkeypatch,cue)
    requests=responses(monkeypatch,cue,repeat=True)
    typed,generated=capture_ports(h);render=h.app.bounded_s2s.tts
    try:
        await h.key(6)
        owner=dict(h.app._active_audio[sid]);receipt=h.state.dialogue_memory.pending_spoken_prompt
        assert receipt.text==cue and receipt.playback_id==owner['playback_id']
        assert len(typed)==1 and typed[0][0].response_id=='DIALOGUE_INTRO'
        handle,audio=typed[0]
        assert (handle.playback_id,handle.playback_lease,handle.token,handle.generation)==(receipt.playback_id,receipt.playback_lease,receipt.token,receipt.generation)
        assert audio.session_id==sid and audio.token==handle.token and audio.samples
        assert not requests
        await h.done()
        assert h.app.conversation_contexts[sid].history==[('',cue)] and h.app.conversation_contexts[sid].turns==0
        await h.send('AudioCompleted',{**owner,'response_id':'DIALOGUE_INTRO'})
        start=len(render.texts)
        assert await hear(h,CHILD)=='dialogue_turn'
        assert_messages(requests,cue,delivered=True,repeated=True)
        assert_actual_pcm(h,sid,generated,render.texts[start:])
        assert h.app.conversation_contexts[sid].history==[('',cue),(CHILD,ACK)]
        assert h.app.conversation_contexts[sid].turns==1
    finally:await h.close()


@pytest.mark.asyncio
async def test_feeder_reply_after_dispatched_but_unconfirmed_starter(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,warmup=False);sid=h.state.session_id
    approved_fixture_cue(monkeypatch,DAY)
    requests=responses(monkeypatch,DAY,repeat=False)
    typed,generated=capture_ports(h);render=h.app.bounded_s2s.tts
    try:
        await h.key(6)
        old=dict(h.app._active_audio[sid]);assert len(typed)==1 and typed[0][1].samples
        assert h.state.dialogue_memory.pending_spoken_prompt.text==DAY
        # A PCM dispatch proves neither full natural completion nor audible
        # words. With no owned terminal the conservative history is empty.
        start=len(render.texts)
        assert await hear(h,CHILD)=='dialogue_turn'
        await h.send('AudioCompleted',{**old,'response_id':'DIALOGUE_INTRO'})
        assert_messages(requests,DAY,delivered=False,repeated=False)
        assert_actual_pcm(h,sid,generated,render.texts[start:])
        assert h.app.conversation_contexts[sid].history==[(CHILD,ACK)]
        assert h.state.dialogue_memory.pending_spoken_prompt is None
    finally:await h.close()


@pytest.mark.asyncio
async def test_feeder_turn_cancelled_starter_never_reaches_pcm_or_history(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,warmup=False);sid=h.state.session_id
    approved_fixture_cue(monkeypatch,DAY)
    requests=responses(monkeypatch,DAY,repeat=False)
    typed,generated=capture_ports(h);render=h.app.bounded_s2s.tts
    entered,release=asyncio.Event(),asyncio.Event()
    original=h.app._render_typed_audio
    async def hold_before_render(sid,text,effect,token,current):
        if effect['content_id']=='DIALOGUE_INTRO':
            entered.set();await release.wait()
        return await original(sid,text,effect,token,current)
    h.app._render_typed_audio=hold_before_render
    pending=asyncio.create_task(h.key(6))
    try:
        await asyncio.wait_for(entered.wait(),3)
        assert not typed and not requests and h.state.dialogue_memory.pending_spoken_prompt is None
        start=len(render.texts)
        assert await hear(h,CHILD)=='dialogue_turn'
        release.set()
        await asyncio.wait_for(asyncio.gather(pending,return_exceptions=True),3)
        assert not typed and h.state.dialogue_memory.pending_spoken_prompt is None
        assert_messages(requests,DAY,delivered=False,repeated=False)
        assert_actual_pcm(h,sid,generated,render.texts[start:])
        assert h.app.conversation_contexts[sid].history==[(CHILD,ACK)]
    finally:
        release.set();await asyncio.gather(pending,return_exceptions=True);await h.close()


@pytest.mark.asyncio
async def test_feeder_explicit_greeting_native_overlap_crosses_natural_question_terminal(monkeypatch):
    from clinical_menu_guide_helpers import scene,key,complete,playback_started,sync_sequence
    from test_open_chat_floor_pcm import recognize,speech,silence
    from test_dialogue_json_lifecycle import install
    async with scene('home') as (h,stand):
        approved_fixture_cue(monkeypatch,DAY)
        requests=responses(monkeypatch,DAY,repeat=True)
        install(h);render=h.app.bounded_s2s.tts
        typed,generated=capture_ports(h)
        await key(h,stand,6);await playback_started(h);sync_sequence(h,stand)
        old=dict(h.app._active_audio[h.sid]);receipt=h.state.dialogue_memory.pending_spoken_prompt
        assert receipt.text==DAY and receipt.playback_id==old['playback_id']
        h.app.s2s_audio.config=replace(h.app.s2s_audio.config,vad_silence_ms=250,min_speech_ms=200,max_speech_ms=12000,max_buffer_seconds=15)
        h.app.s2s_audio.close_capture(h.sid)
        calls,reasons=recognize(h,CHILD)
        await speech(stand,6)
        assert not calls and h.app._active_audio[h.sid]==old
        await complete(h,stand);sync_sequence(h,stand)
        assert h.app.conversation_contexts[h.sid].history==[('',DAY)]
        start=len(render.texts)
        await speech(stand,11,.25);await silence(h,stand)
        assert len(calls)==1 and .125 in calls[0] and .25 in calls[0]
        assert reasons==['dialogue_turn']
        assert_messages(requests,DAY,delivered=True,repeated=True)
        assert_actual_pcm(h,h.sid,generated,render.texts[start:])
        assert h.app.conversation_contexts[h.sid].history==[('',DAY),(CHILD,ACK)]


@pytest.mark.parametrize('text,allowed',[
    (CHILD,True),
    ('Привет Мишка мы с папой сделали кормушку',True),
    ('Здравствуй, Мишка. Я сегодня нарисовал дом',True),
    ('Приветик, Здоровяк! Мы гуляли в парке',True),
    ('Привет, Мишка',False),
    ('Привет, Мишка. Да',False),
    ('Привет, Мишка. Включи игру',False),
    ('Привет, Мишка. Я хочу играть',False),
    ('Привет, Мишка. Мы сделали кормушку включи игру',False),
    ('Привет, Мишка. Мы сделали кормушку, включи игру',False),
    ('Привет, Мишка. Мы сказали включи игру',False),
    ('Привет Мишка мы с папой сделали кормушку?',False),
    ('Привет, Мишка. Я нарисовал дом?',False),
    ('Привет, Мишка. Мы сделали кормушку теперь играть',False),
    ('Привет, Мишка. Я читал что кот умеет летать',False),
    ('Привет, Мишка. Я написал что кот летает',False),
    ('Привет, Мишка. Я сделал кормушку пожалуйста',False),
    ('Мама сказала: Привет, Мишка. Мы с папой сделали кормушку',False),
    ('Привет, Саша. Мы с папой сделали кормушку',False),
    ('«Привет, Мишка. Мы с папой сделали кормушку»',False),
    ('Привет, Мишка. Как сегодня прошёл твой день?',False),
])
def test_exact_greeted_answer_is_narrow_and_still_requires_finished_prompt(text,allowed):
    from app.foundation.voice_controls import resumed_public_chat_reply,mishka_addressed
    assert resumed_public_chat_reply(text,DAY) is allowed
    assert not resumed_public_chat_reply(text,None)
    # No new general pre-terminal wake authority.
    if text.startswith(('Привет','Здравствуй')):
        assert not mishka_addressed(text)


def test_echo_and_unknown_morphology_keep_conservative_fence(monkeypatch):
    from app.foundation.voice_controls import resumed_public_chat_reply
    from app.foundation import word_game
    assert not resumed_public_chat_reply(CHILD,CHILD)
    assert not resumed_public_chat_reply(CHILD,'Мы с папой сделали кормушку')
    monkeypatch.setattr(word_game,'_morphology',lambda:None)
    assert not resumed_public_chat_reply(CHILD,DAY)
    assert resumed_public_chat_reply('Мне нравятся динозавры',DAY)


@pytest.mark.asyncio
@pytest.mark.parametrize('text,natural,tail',[
    ('Привет, Мишка. Включи игру',True,True),
    ('Привет, Мишка. Мы сделали кормушку включи игру',True,True),
    ('Привет Мишка мы с папой сделали кормушку?',True,True),
    ('Привет, Мишка. Мы сделали кормушку теперь играть',True,True),
    ('Привет, Мишка. Я написал что кот летает',True,True),
    ('Мама сказала: Привет, Мишка. Мы с папой сделали кормушку',True,True),
    ('Привет, Саша. Мы с папой сделали кормушку',True,True),
    ('«Привет, Мишка. Мы с папой сделали кормушку»',True,True),
    ('Привет, Мишка. '+DAY,True,True),
    (CHILD,False,True),  # no natural owned terminal
    (CHILD,True,False),  # prompt seam but no continuing voiced endpoint
])
async def test_native_negative_greeting_overlap_cannot_take_floor(monkeypatch,text,natural,tail):
    from clinical_menu_guide_helpers import scene,key,complete,playback_started,sync_sequence
    from test_open_chat_floor_pcm import recognize,speech,silence
    from test_dialogue_json_lifecycle import install
    async with scene('home') as (h,stand):
        approved_fixture_cue(monkeypatch,DAY)
        requests=responses(monkeypatch,DAY,repeat=False)
        install(h)
        await key(h,stand,6);await playback_started(h);sync_sequence(h,stand)
        old=dict(h.app._active_audio[h.sid])
        h.app.s2s_audio.config=replace(h.app.s2s_audio.config,vad_silence_ms=250,min_speech_ms=200,max_speech_ms=12000,max_buffer_seconds=15)
        h.app.s2s_audio.close_capture(h.sid)
        calls,reasons=recognize(h,text)
        await speech(stand,6 if tail else 12)
        if natural:
            await complete(h,stand);sync_sequence(h,stand)
        if tail:await speech(stand,11,.25)
        await silence(h,stand)
        assert len(calls)==1 and reasons in (['chat_overlap_ignored'],['speech_addressed_elsewhere'])
        assert not requests
        assert h.state.mode=='bear_dialogue' and not h.state.support_alert_kind
        if natural:
            assert h.app.conversation_contexts[h.sid].history==[('',DAY)]
        else:
            assert h.app._active_audio[h.sid]==old
            context=h.app.conversation_contexts.get(h.sid)
            assert context is None or not context.history
