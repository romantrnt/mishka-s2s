"""Nonverbal/voice parity and unambiguous optional onboarding slots."""
import pytest
from app.foundation.api import build_application
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.canonical_contract import normalize_exhibition_age, normalize_exhibition_name

@pytest.mark.parametrize('text',['Не хочу','Не скажу','Не знаю','Можно играть','Я не хочу говорить'])
def test_a_decline_is_not_a_name(text):
    assert normalize_exhibition_name(text) is None

@pytest.mark.parametrize('text', [
    'Мне не три года, а шесть', 'У меня два кота', 'Можно один вопрос', 'Раз два три', '3 или 6', 'Мне 16',
    'Не 6 с половиной', 'Мне 6 с половиной или 7', 'У меня шесть с половиной игрушек', 'Мне 6 с половиной?',
])
def test_age_requires_one_direct_unambiguous_slot(text):
    assert normalize_exhibition_age(text) is None

@pytest.mark.parametrize('text,age', [
    ('мне семь лет', 7), ('6', 6), ('мне уже четыре', 4), ('две', 2), ('  Мне 5 лет. ', 5),
    ('Мне 6 с половиной', 6.5), ('Мне шесть с половиной', 6.5), ('Мне 6,5 лет', 6.5),
    ('Мне 6.5 лет', 6.5), ('шесть с половиной лет мне', 6.5),
])
def test_direct_age_answers_still_work(text,age):
    assert normalize_exhibition_age(text)==age

class Harness:
    def __init__(self,mode='clinical'):
        self.app,*_=build_application(settings=Settings(profile='mock',runtime_mode=mode),background_scheduler=False)
        self.sequence=0
    async def send(self,kind,payload=None,text=None):
        self.sequence+=1
        return await self.app.receive_async(Event(kind,'questions',self.sequence,1.,'test',payload or {},f'q:{self.sequence}',1.),text)
    async def button(self,value):
        result=await self.send('ButtonPressed',{'button_id':value})
        await self.send('ButtonReleased',{'button_id':value})
        return result
    @property
    def state(self):return self.app.canonical_runtime.sessions['questions']
    async def close(self):await self.app._cleanup_session_resources('questions')

@pytest.mark.asyncio
@pytest.mark.parametrize('action,expected', [
    (7, 'root_menu'), (1, 'wellbeing_check'), ('Да', 'wellbeing_check'),
    ('Нет', 'root_menu'), ('Позови взрослого', 'safety_stop'),
])
async def test_only_an_explicit_adult_request_locks_help(action, expected):
    h=Harness()
    try:
        await h.send('HandsetLifted')
        h.state.mode='root_menu'
        await h.button(5)
        assert h.state.mode=='wellbeing_check' and h.state.support_alert_kind=='help_button'
        result = await h.button(action) if isinstance(action,int) else await h.send('SpeechReceived',text=action)
        assert h.state.mode==expected
        if expected=='safety_stop':
            assert h.state.safety_severity=='concern'
            assert result['reason']=='help_requested'
            assert h.app.audio.commands[-1]['response_id']=='PHRASE_091'
            assert 'incident_id' not in h.state.snapshot()
            assert not any(effect.get('type')=='adult_handoff_request' for effect in result['outputs'])
        elif expected=='root_menu':
            assert result['reason']=='help_back' and not h.state.support_alert_kind
        else:
            assert h.state.support_question_kind==('listen' if action==1 else 'clarify')
    finally:await h.close()

@pytest.mark.asyncio
async def test_repeat_help_repeats_current_prompt_not_old_intro():
    from test_scene_menu_runtime import Harness as Menu
    h=Menu()
    try:
        await h.button(5)
        await h.release(5)
        await h.send('SpeechReceived', text='Да')
        await h.complete()
        await h.button(5)
        assert h.state.support_question_kind=='clarify'
        assert h.state.active_audio_id=='HELP_CLARIFY'
    finally:await h.close()

@pytest.mark.asyncio
async def test_exhibition_help_entry_really_speaks_and_exposes_back():
    from test_scene_menu_runtime import Harness as Menu
    h=Menu()
    h.app.canonical_runtime.exhibition_mode=True
    try:
        h.state.mode='menu_ready'
        await h.button(5)
        assert h.state.support_question_kind=='listen'
        assert h.played[-1].response_id=='HELP_INTRO'
        assert 'button_1' not in h.state.expected_inputs and 'button_7' in h.state.expected_inputs
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['exhibition_name_capture','exhibition_age_selection'])
@pytest.mark.parametrize('answer',['Не хочу','Не знаю','Можно играть'])
async def test_declined_onboarding_continues_without_fabricated_identity(phase,answer):
    h=Harness('exhibition')
    try:
        await h.send('HandsetLifted');h.state.mode=phase;h.state.welcome_status='started'
        result=await h.send('SpeechReceived',text=answer)
        assert result['reason']=='exhibition_onboarding_declined'
        assert h.state.mode=='exhibition_menu_tutorial_prompt'
        assert h.state.display_name is None and h.state.age_years is None
        assert not h.state.dialogue_memory.bounded_turns
        assert h.app.audio.commands[-1]['response_id']=='PHRASE_007'
    finally:await h.close()

@pytest.mark.asyncio
async def test_onboarding_decline_does_not_hide_danger():
    h=Harness('exhibition')
    try:
        await h.send('HandsetLifted');h.state.mode='exhibition_name_capture'
        await h.send('SpeechReceived',text='Не хочу говорить, я не могу дышать')
        assert h.state.mode=='safety_stop' and h.state.safety_severity=='urgent'
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('back_before_lift', [False, True])
async def test_onhook_help_allows_back_or_voice_after_optional_lift(tmp_path, back_before_lift):
    from test_panel_session_actions import PanelStand
    h=PanelStand(tmp_path)
    try:
        await h.control('start')
        await h.menu()
        await h.key(5)
        assert h.state.mode=='wellbeing_check' and not h.state.active_audio_id
        assert h.state.support_question_kind=='listen'
        if back_before_lift:
            await h.key(7)
            assert h.state.mode=='root_menu' and h.state.support_alert_kind is None
        else:
            await h.simulator.action({'action':'handset','state':'up'})
            assert h.state.active_audio_id=='WELCOME_RING'
            await h.done()
            assert h.state.active_audio_id=='HELP_INTRO'
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('route', ['typed', 'recognized_pcm'])
@pytest.mark.parametrize('text', ['Мне 6 с половиной', 'Мне 6,5 лет'])
async def test_fractional_age_accepts_one_answer_after_conflicting_age_without_changing_content_band(route, text):
    from test_child_button_access import ChildHarness
    from test_onboarding_voice_slots import age_entry, speech
    h = ChildHarness()
    try:
        await age_entry(h)
        ambiguous = await speech(h, route, 'Мне 6 с половиной или 7')
        assert ambiguous['reason'] == 'exhibition_age_clarification_started'
        assert h.state.mode == 'exhibition_age_selection' and h.state.reported_age is None
        assert h.state.age_years is None and h.state.active_audio_id == 'AGE_CLARIFY'
        await h.complete()
        selected = await speech(h, route, text)
        assert selected['reason'] == 'exhibition_age_selected', selected
        assert h.state.mode == 'exhibition_age_complete' and h.state.reported_age == 6.5
        assert h.state.age_years == 6 and h.state.age_band == '6-7'
        assert h.state.active_audio_id == 'AGE_ACCEPTED'
        assert 'reported_age' not in h.state.snapshot()
    finally:
        await h.close()
