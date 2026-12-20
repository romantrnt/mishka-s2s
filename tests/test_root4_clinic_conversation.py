"""Root4 is a public chooser into one guarded conversation, with real App leases."""
import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import pytest

from app.foundation.clinic_content import ASK_INTRO, CLINIC_INTRO, SUPPORT_MENU_TEXT, TELL_INTRO
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from test_handset_menu_refresh import buffered_stand


def render_guide(panel):
    node=shutil.which('node')
    if not node:pytest.skip('Node required for actual console guide functions')
    source=Path('app/foundation/console/console.js').read_text()
    functions=(source[source.index('function interactionActive('):source.index('function sessionActionIsCurrent(')]
        +source[source.index('function interactionGuide('):source.index('\nfunction enqueuePCM(')])
    script=('const mic=null,micStarting=false,audioRetry=null; const microphoneAccepting=()=>false; '
        'const elements={}; const $=id=>elements[id]??=({dataset:{}}); const document={querySelector:()=>null}; '
        'const buttonLegendSummary=()=>"root";\n'+functions+'\nupdateGuide('+json.dumps(panel)+
        ',{}); console.log(JSON.stringify(elements));')
    return json.loads(subprocess.check_output([node,'-e',script],text=True,timeout=4))


@pytest.mark.asyncio
async def test_root4_opens_three_current_choices_without_a_questionnaire_or_model_turn():
    h=Harness(mode='root_menu');render=quick_public_audio(h)
    try:
        await h.key(4)
        assert h.state.mode=='support_menu'
        assert [(item['slot'],item['id']) for item in h.state.scene_menu_descriptor['items']]==[(1,'clinic'),(2,'tell'),(3,'ask')]
        assert h.state.active_audio_id=='MENU_SUPPORT' and render.texts==[SUPPORT_MENU_TEXT]
        assert h.app._active_audio[h.state.session_id]['content_id']=='MENU_SUPPORT'
        assert not h.model.calls and h.state.safety_severity=='none'
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('button,content,text',[(1,'CLINIC_INTRO',CLINIC_INTRO),(2,'DIALOGUE_INTRO',TELL_INTRO),(3,'DIALOGUE_INTRO',ASK_INTRO)])
async def test_each_root4_choice_enters_the_same_ordinary_conversation(button,content,text):
    h=Harness(mode='root_menu');render=quick_public_audio(h)
    try:
        await h.key(4);await h.key(button)
        assert h.state.mode=='bear_dialogue' and h.state.safety_severity=='none'
        assert h.state.active_audio_id==content and render.texts[-1]==text
        assert h.app._active_audio[h.state.session_id]['content_id']==content
        assert not h.model.calls
        await h.done()
        assert h.state.mode=='bear_dialogue' and h.state.active_audio_id is None and 'speech' in h.state.expected_inputs
    finally:await h.close()


@pytest.mark.asyncio
async def test_direct_question_uses_approved_public_facts_and_tell_ask_keep_committed_history():
    h=Harness('<say>В нашей клинике есть бассейн.</say>','<say>Я слушаю тебя.</say>',mode='root_menu')
    quick_public_audio(h)
    try:
        await h.send('SpeechReceived',text='У вас есть бассейн?')
        assert h.state.mode=='bear_dialogue' and len(h.model.calls)==1
        assert 'APPROVED_PUBLIC_CLINIC_DATA' in h.model.calls[0][0]['content']
        context=h.app.conversation_contexts[h.state.session_id];history=list(context.history)
        await h.send('SpeechReceived',text='Я хочу кое-что рассказать')
        assert h.state.mode=='bear_dialogue' and h.app.conversation_contexts[h.state.session_id] is context
        assert h.app.conversation_contexts[h.state.session_id].history==history
        assert h.state.active_audio_id=='DIALOGUE_INTRO'
        await h.done()
        await h.send('SpeechReceived',text='У меня живёт кот')
        assert len(h.model.calls)==2
        assert h.app.conversation_contexts[h.state.session_id].history[:len(history)]==history
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text',['Мама сказала «я хочу кое-что рассказать»','Не открывай меню вопросов'])
async def test_reported_or_refused_navigation_does_not_open_a_conversation(text):
    h=Harness(mode='root_menu');quick_public_audio(h)
    try:
        await h.send('SpeechReceived',text=text)
        assert h.state.mode=='root_menu' and not h.model.calls
    finally:await h.close()


@pytest.mark.asyncio
async def test_support_first_full_repeat_short_and_explicit_listing_owns_current_page():
    h=Harness(mode='root_menu');render=quick_public_audio(h)
    try:
        await h.key(4)
        assert h.state.active_audio_id=='MENU_SUPPORT' and render.texts[-1]==SUPPORT_MENU_TEXT
        await h.done();await h.done()
        await h.send('SpeechReceived',text='Нет')
        assert h.state.scene_menu_phase=='ready' and h.state.active_audio_id is None
        await h.key(7);await h.key(4)
        assert h.state.mode=='support_menu' and h.state.active_audio_id=='SECTION_SUPPORT'
        assert render.texts[-1]=='Клиника и полезные фразы.'
        await h.send('SpeechReceived',text='Повтори меню')
        assert h.state.active_audio_id=='MENU_SUPPORT' and render.texts[-1]==SUPPORT_MENU_TEXT
        assert render.texts.count(SUPPORT_MENU_TEXT)==2
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('identity,up',[(False,False),(False,True),(True,False),(True,True)])
async def test_root4_all_entry_combinations_keep_hook_identity_and_current_chooser(tmp_path,identity,up):
    h=buffered_stand(tmp_path,identity=identity)
    try:
        if identity:await h.ready()
        if up:await h.simulator.action({'action':'handset','state':'up'})
        await h.control('start');await h.menu()
        await h.key(4)
        if not up:
            assert h.state.mode=='awaiting_handset' and h.state.pending_mode=='support_menu'
            assert h.state.active_audio_id=='RINGTONE' and h.state.handset_invitation['button']==4
            await h.simulator.action({'action':'handset','state':'up'})
            assert h.state.active_audio_id=='RINGTONE' and h.state.mode=='awaiting_handset'
            await h.done()
        assert h.state.mode=='support_menu' and h.state.active_audio_id=='MENU_SUPPORT'
        assert h.state.pending_mode is None and h.state.handset=='up'
        assert h.state.profile_status==('identified' if identity else 'anonymous')
        panel=h.stand.panel_snapshot()
        assert panel['session']['enabled_buttons']==[1,2,3,7]
        assert panel['canonical_state']['scene_menu_descriptor']=={'scene':'support_menu','items':[
            {'slot':1,'title':'О клинике'},{'slot':2,'title':'Как сказать, что нужно'},
            {'slot':3,'title':'Как задать вопрос'}],'buttons':[1,2,3,7]}
        guide=render_guide(panel)
        assert guide['guide-title']['textContent']=='Клиника и полезные фразы'
        assert guide['guide-text']['textContent']==('1 — О клинике; 2 — Как сказать, что нужно; '
            '3 — Как задать вопрос; Чтобы вернуться, нажми стрелочку.')
        old=dict(h.app._active_audio['stand'])
        await h.key(2)
        assert h.state.mode=='bear_dialogue' and h.state.active_audio_id=='DIALOGUE_INTRO'
        current=dict(h.app._active_audio['stand'])
        await h.done(old)
        assert h.app._active_audio['stand']==current
        await h.done()
        assert h.state.mode=='bear_dialogue' and h.state.active_audio_id is None
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,content',[('О клинике','CLINIC_INTRO'),('Я хочу кое-что рассказать','DIALOGUE_INTRO'),('Спросить Мишку','DIALOGUE_INTRO')])
async def test_current_submenu_supports_its_named_voice_choices(text,content):
    h=Harness(mode='root_menu');quick_public_audio(h)
    try:
        await h.key(4)
        await h.send('SpeechReceived',text=text)
        assert h.state.mode=='bear_dialogue' and h.state.active_audio_id==content and not h.model.calls
    finally:await h.close()


@pytest.mark.asyncio
async def test_support_chooser_keeps_existing_safety_priority():
    h=Harness(mode='root_menu');quick_public_audio(h)
    try:
        await h.key(4)
        await h.send('SpeechReceived',text='Мне больно')
        assert h.state.mode=='bear_dialogue' and h.state.active_audio_id=='PAIN_CLARIFY'
        assert h.state.non_critical_alert_kind=='ambiguous_distress'
        assert not h.model.calls
    finally:await h.close()


@pytest.mark.asyncio
async def test_guest_card_adoption_during_public_clinic_intro_keeps_exact_owner(tmp_path):
    h=buffered_stand(tmp_path,identity=True);pending=None
    render=h.app.bounded_s2s.tts
    try:
        await h.simulator.action({'action':'handset','state':'up'})
        await h.control('start');await h.menu();await h.key(4)
        render.entered.clear();render.block=asyncio.Event()
        pending=asyncio.create_task(h.key(1))
        await asyncio.wait_for(render.entered.wait(),2)
        lease=h.state.playback_lease;state=h.state
        assert h.state.active_audio_id=='CLINIC_INTRO'
        assert (await h.ready())['reason']=='profile_adopted'
        render.block.set()
        result=await asyncio.wait_for(pending,2)
        assert result['reason']=='support_conversation_started'
        assert h.state is state and h.state.playback_lease==lease
        assert h.app._active_audio['stand']['content_id']=='CLINIC_INTRO'
        await h.done()
        assert h.state.mode=='bear_dialogue' and h.state.active_audio_id is None
    finally:
        if render.block:render.block.set()
        if pending:await asyncio.gather(pending,return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('open_menu',[False,True])
async def test_direct_private_clinic_question_still_uses_existing_typed_guest_denial(open_menu):
    h=Harness(mode='root_menu');quick_public_audio(h)
    try:
        if open_menu:await h.key(4)
        result=await h.send('SpeechReceived',text='Кто мой врач?')
        assert h.state.mode=='bear_dialogue' and not h.model.calls
        assert h.state.active_audio_id=='PHRASE_101'
        assert any(effect.get('type')=='typed_info_request' and effect.get('kind')=='card_doctors'
                   for effect in result['outputs'])
    finally:await h.close()
