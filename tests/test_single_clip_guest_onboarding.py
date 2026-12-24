"""One owned public intro; synthetic profiles/providers, no real device/audio claim."""
import pytest
from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime
from test_child_button_access import ChildHarness


class Entry:
    def __init__(self, *, exhibition=True, identity=True):
        self.runtime=CanonicalRuntime(exhibition_mode=exhibition,optional_identity=identity,
                                      monotonic_now=lambda:10.)
        self.sequence=0

    @property
    def state(self):return self.runtime.sessions['single-intro']

    def send(self, kind, payload=None, **authority):
        self.sequence+=1
        current=self.runtime.sessions.get('single-intro')
        return self.runtime.handle(CanonicalEvent(kind,'single-intro',self.sequence,
            current.state_version if current else 0,'single-intro-test',payload or {},
            str(self.sequence),100.,10. if kind=='HandsetLifted' else 15.),**authority)

    def profile(self, kind):
        state=self.state
        if kind=='guest':return
        state.profile_status='pending' if kind=='pending' else 'identified'
        state.profile_ref=None if kind=='missing_reference' else 'synthetic-profile'
        state.identity_request_id=None if kind=='missing_request' else 'synthetic-request'
        state.identity_capabilities=['schedule'] if kind=='no_personalize' else ['personalize']
        state.identity_expires_monotonic=15. if kind=='expired' else 100.


def spoken(result):return [e['phrase_id']for e in result['effects']if e.get('type')=='speak']


@pytest.mark.parametrize('profile',['guest','pending','expired','no_personalize','missing_reference','missing_request'])
def test_guest_timer_starts_one_complete_intro_in_the_existing_name_phase(profile):
    h=Entry();h.send('HandsetLifted');h.profile(profile)
    result=h.send('WelcomeTimerFired')
    assert result['reason']=='exhibition_name_question_started'
    assert h.state.mode=='exhibition_name_question' and h.state.active_audio_id=='PHRASE_099'
    assert spoken(result)==['PHRASE_099']
    assert any(e.get('preset')=='NAME_LISTENING'for e in result['effects'])
    assert any(e.get('type')=='welcome_ring_stop'for e in result['effects'])
    assert {f'button_{i}'for i in range(1,8)}<=set(h.state.expected_inputs)
    assert h.state.playback_lease and h.state.welcome_status=='completed'


@pytest.mark.parametrize('private',[False,True])
def test_valid_identified_welcome_keeps_its_existing_route(private):
    h=Entry();h.send('HandsetLifted');h.profile('identified')
    result=h.send('WelcomeTimerFired',private_welcome_ready=private)
    assert h.state.mode=='voice_welcome'
    if private:
        assert result['reason']=='personal_welcome_started'
        assert not spoken(result)
        assert any(e.get('type')=='play_private_welcome'for e in result['effects'])
    else:
        assert result['reason']=='welcome_started' and spoken(result)==['PHRASE_001']
        finished=h.send('AudioCompleted',{'response_id':'PHRASE_001','playback_lease':h.state.playback_lease})
        assert finished['reason']=='authorized_profile_menu_started'
        assert h.state.mode=='exhibition_menu_tutorial_prompt' and spoken(finished)==['PHRASE_007']


def test_clinical_welcome_stays_one_old_greeting_and_silent_start_has_no_interview():
    h=Entry(exhibition=False);h.send('HandsetLifted')
    assert spoken(h.send('WelcomeTimerFired'))==['PHRASE_001']
    silent=Entry()
    result=silent.send('SessionStarted',session_action_authorized=True)
    assert result['reason']=='panel_silent_session_started'
    assert silent.state.handset=='down' and not spoken(result)
    assert silent.state.mode=='menu_ready' and silent.state.active_audio_id is None


async def start_question(h):
    await h.send('HandsetLifted');h.clock[0]+=5
    result=await h.send('WelcomeTimerFired')
    assert h.state.mode=='exhibition_name_question' and h.state.active_audio_id=='PHRASE_099'
    assert [e['phrase_id']for e in result['outputs']if e.get('type')=='speak']==['PHRASE_099']
    return dict(h.app._active_audio[h.sid])


@pytest.mark.asyncio
@pytest.mark.parametrize('ending',['completed','failed'])
async def test_whole_intro_greeting_memory_requires_current_successful_completion(ending):
    h=ChildHarness()
    try:
        await start_question(h)
        assert not h.state.dialogue_memory.greeting_exchanged
        await h.complete(failed=ending=='failed')
        assert h.state.dialogue_memory.greeting_exchanged is (ending=='completed')
        assert h.state.mode=='exhibition_name_capture'
        assert not h.state.active_audio_id
        h.clock[0]+=5.
        await h.app.flush_dialogue_hints()
        assert h.state.active_audio_id==('NAME_BUTTON_HINT'if ending=='completed'else None)
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,name',[
    ('Привет!',None),
    ('Привет! Я Мишка. Скажи, как тебя зовут?',None),
    ('Меня зовут Рома','Рома'),
])
async def test_real_vad_early_reply_preserves_utterance_and_never_adopts_greeting_as_name(text,name):
    from test_speech_interruption_native_guards import question_stand, audio
    from test_game_audio_reminder_race import SPEECH, SILENCE

    async with question_stand(text=text) as (h,stand,captured):
        owner=dict(h.app._active_audio[h.sid])
        _,guard=stand._headless_frame_owner()
        onset=await audio(h,SPEECH,guard)
        # Native VAD alone is background-only in EXPO. It never interrupts
        # the greeting or fabricates a child response (including echo).
        assert onset['reason']=='collecting' and not onset['barge_in']
        assert h.state.mode=='exhibition_name_question' and guard()
        assert h.app._active_audio[h.sid]==owner
        assert not h.state.dialogue_memory.greeting_exchanged
        await audio(h,SILENCE,guard)
        assert len(captured)==1 and captured[0].samples==SPEECH+SILENCE
        assert h.state.display_name==name
        if name:
            assert h.state.mode=='exhibition_age_prompt'
            assert not guard() and h.app._active_audio[h.sid]['playback_lease']!=owner['playback_lease']
            assert (await h.send('AudioCompleted',{**owner,'response_id':'PHRASE_099'}))['reason']=='stale_exhibition_audio_completion'
            assert not h.state.dialogue_memory.greeting_exchanged
        else:
            assert h.state.mode=='exhibition_name_question'
            assert h.app._active_audio[h.sid]==owner and not h.state.pending_name
            assert not h.state.dialogue_memory.bounded_turns
            assert (await h.send('AudioCompleted',{**owner,'response_id':'PHRASE_099'}))['reason']=='exhibition_name_capture_started'
            assert h.state.mode=='exhibition_name_capture'
            assert h.state.dialogue_memory.greeting_exchanged


@pytest.mark.asyncio
async def test_old_intro_completions_and_duplicate_timer_cannot_replay_or_finish_new_intro():
    h=ChildHarness()
    try:
        owner=await start_question(h);version=h.state.state_version
        for phrase in ('PHRASE_001','PHRASE_078'):
            result=await h.send('AudioCompleted',{**owner,'response_id':phrase})
            assert result['reason']=='stale_exhibition_audio_completion'
            assert h.state.state_version==version and h.app._active_audio[h.sid]==owner
        assert (await h.send('WelcomeTimerFired'))['reason']=='welcome_timer_not_pending'
        assert h.app._active_audio[h.sid]==owner
        assert not h.state.dialogue_memory.greeting_exchanged
        await h.complete()
        assert not h.state.active_audio_id
        h.clock[0]+=5.
        await h.app.flush_dialogue_hints()
        assert h.state.active_audio_id=='NAME_BUTTON_HINT'
    finally:await h.close()


@pytest.mark.asyncio
async def test_fresh_skip_cancels_the_whole_intro_and_old_terminal_cannot_select_age():
    h=ChildHarness()
    try:
        owner=await start_question(h)
        result=await h.button(2)
        assert result['reason']=='exhibition_name_skipped_to_age'
        assert h.state.active_audio_id=='PHRASE_108' and h.state.age_years is None
        assert (await h.send('AudioCompleted',{**owner,'response_id':'PHRASE_099'}))['reason']=='stale_exhibition_audio_completion'
        await h.release(2)
        assert h.state.age_years is None and not h.state.dialogue_memory.greeting_exchanged
    finally:await h.close()


@pytest.mark.asyncio
async def test_hangup_during_whole_intro_and_a_fresh_visit_have_separate_owners():
    h=ChildHarness()
    try:
        old=await start_question(h)
        await h.send('HandsetPlaced')
        assert h.sid not in h.app._active_audio
        assert (await h.send('AudioCompleted',{**old,'response_id':'PHRASE_099'}))['reason']=='stale_exhibition_audio_completion'
        current=await start_question(h)
        assert current['playback_lease']!=old['playback_lease']
        assert (await h.send('AudioCompleted',{**old,'response_id':'PHRASE_099'}))['reason']=='stale_exhibition_audio_completion'
        assert h.app._active_audio[h.sid]==current
        await h.complete()
        assert h.state.dialogue_memory.greeting_exchanged
    finally:await h.close()
