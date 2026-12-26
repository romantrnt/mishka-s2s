"""Actual menu/name/PCM ownership with synthetic adult utterances and model."""
import json
import pytest

from test_dialogue_json_contract import wire
from test_dialogue_json_lifecycle import install
from test_name_hint_capture_continuity import name_capture, playback_started
from test_name_greeting_sentence_boundary import native_turn
from clinical_menu_guide_helpers import key, complete, decline, sync_sequence
from test_night_starter_feeder_acceptance import CHILD, ACK, capture_ports, approved_fixture_cue
from test_panel_session_actions import PanelStand
from test_handset_menu_refresh import silent_entry
from test_opening_subject_boundaries import drain
from test_home_mixed_help_confidence import pcm

DAY = 'Привет! Как сегодня прошёл твой день?'
NAMED = 'Привет, Рома! Как сегодня прошёл твой день?'
YOUNG = 'Привет! Во что любишь играть?'
REPEAT = 'А как прошёл твой день?'


def choose_day(monkeypatch, cue=DAY):
    # Explicit historical question fixture, not current ordinary entry.
    approved_fixture_cue(monkeypatch,cue)


@pytest.mark.asyncio
async def test_real_name_age_menu_starter_and_answer(monkeypatch):
    # The actual earlier welcome already greeted this visit; do not address
    # the same known name again or turn the introduction into a questionnaire.
    monkeypatch.setattr('app.foundation.clinic_content.choice',lambda lines:lines[0])
    intro='Давай поболтаем. Я слушаю.'
    answers = iter([ACK])
    requests = wire(monkeypatch, lambda _: json.dumps({'type':'say','text':next(answers)},ensure_ascii=False))
    async with name_capture(hint=False) as (h, stand, _):
        await complete(h, stand)
        assert await native_turn(h, stand, 'Меня зовут Рома') == ['exhibition_age_question_started']
        assert h.state.display_name == 'Рома' and h.state.onboarding_name_collected
        await complete(h, stand)
        await key(h, stand, 5)
        await complete(h, stand)
        await h.send('ExhibitionOnboardingComplete')
        if h.state.active_audio_id == 'SECTION_ROOT':
            await playback_started(h)
            await complete(h,stand)
        assert h.state.active_audio_id == 'PHRASE_008'
        await playback_started(h)
        await decline(h, stand)
        if h.state.active_audio_id == 'SECTION_ROOT':
            await playback_started(h)
            await complete(h, stand)
        install(h)
        render = h.app.bounded_s2s.tts  # install() replaces the original fixture render port
        typed, generated = capture_ports(h)
        assert h.state.dialogue_memory.greeting_exchanged
        await key(h, stand, 6)
        receipt = h.state.dialogue_memory.pending_spoken_prompt
        assert h.state.active_audio_id == 'DIALOGUE_INTRO'
        assert receipt.text == intro
        assert typed and typed[-1][0].response_id == 'DIALOGUE_INTRO' and typed[-1][1].samples
        assert 'Рома' not in json.dumps(h.app.last_canonical_effects, ensure_ascii=False)
        # Continuous native ingress: the child begins just before the owned
        # introduction naturally ends. Use the existing native-chat VAD fixture
        # rather than the previous onboarding intake-specific capture setup.
        from dataclasses import replace
        from test_open_chat_floor_pcm import recognize,speech,silence
        await playback_started(h)
        sync_sequence(h,stand)
        h.app.s2s_audio.config=replace(h.app.s2s_audio.config,vad_silence_ms=250,min_speech_ms=200,max_speech_ms=12000,max_buffer_seconds=15)
        h.app.s2s_audio.close_capture(h.sid)
        calls,reasons=recognize(h,CHILD)
        await speech(stand,6)
        assert not calls
        await complete(h, stand)
        sync_sequence(h,stand)
        assert h.app.conversation_contexts[h.sid].history == [('', intro)]
        start = len(render.texts)
        await speech(stand,11,.25);await silence(h,stand)
        assert len(calls)==1 and .125 in calls[0] and .25 in calls[0]
        assert reasons==['dialogue_turn'] and len(requests)==1
        for request in requests:
            assert [m for m in request['messages'] if m['role'] != 'system']==[
                {'role':'assistant','content':intro},{'role':'user','content':CHILD}]
        assert ' '.join(render.texts[start:]) == ACK
        assert generated and all(a.samples for a in generated)
        assert h.app.conversation_contexts[h.sid].profile.display_name=='Рома'
        assert h.app.conversation_contexts[h.sid].history==[('',intro),(CHILD,ACK)]


@pytest.mark.asyncio
@pytest.mark.parametrize('entry',['lift_then6','quiet6_then_lift'])
async def test_real_stand_public_entry_remembers_delivered_day(monkeypatch,tmp_path,entry):
    choose_day(monkeypatch)
    responses=iter([REPEAT,ACK])
    requests=wire(monkeypatch,lambda _:json.dumps({'type':'say','text':next(responses)},ensure_ascii=False))
    h=PanelStand(tmp_path,identity=False)
    try:
        install(h)
        await silent_entry(h,identity=False)
        if entry=='quiet6_then_lift':
            await h.key(6)
            assert h.state.mode=='awaiting_handset'
        await h.simulator.action({'action':'handset','state':'up'})
        await drain(h)
        if entry=='lift_then6':
            await h.key(6)
            await drain(h)
        assert h.state.mode=='bear_dialogue' and not requests
        assert h.app.conversation_contexts['stand'].history==[('',DAY)]
        assert h.state.display_name is None
        result,_=await pcm(h,CHILD,.99)
        assert result['reason']=='dialogue_turn' and len(requests)==2
        for request in requests:
            assert [m for m in request['messages'] if m['role']!='system']==[
                {'role':'assistant','content':DAY},{'role':'user','content':CHILD}]
        assert h.app.conversation_contexts['stand'].history==[('',DAY),(CHILD,ACK)]
    finally:await h.close()


def test_first_pool_is_a_small_age_appropriate_invitation_not_a_quiz():
    from app.foundation.clinic_content import CHAT_OPEN,CHAT_YOUNG,CHAT_REENTER,CHAT_RESUME
    assert len(set(CHAT_OPEN))>=5 and len(set(CHAT_YOUNG))>=5
    for line in (*CHAT_OPEN,*CHAT_YOUNG,*CHAT_REENTER,*CHAT_RESUME):
        assert len(line.split())<=8 and "?" not in line
    assert DAY not in CHAT_OPEN and YOUNG not in CHAT_YOUNG


@pytest.mark.parametrize('reply,blocked',[
    ('А как прошёл твой день?',True),
    ('Как твой день сегодня прошёл?',True),
    ('Привет, Рома! Как сегодня прошёл твой день?',True),
    ('Что сегодня понравилось?',False),
    ('Кто помог сделать кормушку?',False),
    ('Здорово! Как устроена кормушка?',False),
    ('Вы сделали кормушку! Как прошёл день?',False),  # substantive reply, not question-only
])
def test_greeting_question_core_does_not_repeat(reply,blocked):
    from app.foundation.system_prompt import repeated_spoken_starter
    assert repeated_spoken_starter(NAMED,CHILD,reply,'Рома') is blocked
    assert not repeated_spoken_starter(NAMED,'Повтори вопрос, пожалуйста',reply,'Рома')


@pytest.mark.asyncio
async def test_new_public_greeting_actual_contiguous_native_answer(monkeypatch):
    from dataclasses import replace
    from clinical_menu_guide_helpers import scene,sync_sequence
    from test_open_chat_floor_pcm import recognize,speech,silence
    from app.foundation.clinic_content import CHAT_OPEN
    intro=next(line for line in CHAT_OPEN if not line.startswith("Привет!"))
    monkeypatch.setattr('app.foundation.clinic_content.choice',lambda lines:lines[0])
    answers=iter([ACK])
    requests=wire(monkeypatch,lambda _:json.dumps({'type':'say','text':next(answers)},ensure_ascii=False))
    async with scene('home') as (h,stand):
        install(h)
        await key(h,stand,6)
        await playback_started(h)
        sync_sequence(h,stand)
        old=dict(h.app._active_audio[h.sid])
        assert h.state.dialogue_memory.pending_spoken_prompt.text==intro
        h.app.s2s_audio.config=replace(h.app.s2s_audio.config,vad_silence_ms=250,min_speech_ms=200,max_speech_ms=12000,max_buffer_seconds=15)
        h.app.s2s_audio.close_capture(h.sid)
        calls,reasons=recognize(h,CHILD)
        await speech(stand,6)
        assert not calls and h.app._active_audio[h.sid]==old
        await complete(h,stand);sync_sequence(h,stand)
        await speech(stand,11,.25);await silence(h,stand)
        assert len(calls)==1 and .125 in calls[0] and .25 in calls[0]
        assert reasons==['dialogue_turn'] and len(requests)==1
        assert h.app.conversation_contexts[h.sid].history==[('',intro),(CHILD,ACK)]
