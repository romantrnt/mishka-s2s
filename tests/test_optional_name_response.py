"""Name-slot consent/deferral. Real Clinical path, synthetic recognizer, no live data."""
import asyncio
import numpy as np
import pytest

from app.foundation.canonical_contract import normalize_exhibition_name, onboarding_declined
from app.foundation.s2s import STTResult
from test_child_button_access import ChildHarness
from test_name_initial_quiet import bind, cursor, drain, empty, age, tick
from test_headless_capture_discontinuity import settled
from test_name_hint_capture_continuity import name_capture,frames,playback_started
from test_onboarding_voice_slots import speech

SKIP=(
    'Без имени', 'Без имени, пожалуйста!', 'Давай без имени.', 'Можно без имени?', 'Мишка, можно без имени?',
    'Потом', 'Я потом скажу.', 'Давай позже', 'Позже', 'Попозже', 'Не сейчас',
    'Дальше', 'Далее', 'Мишка, можно дальше?', 'Идём дальше', 'Вперёд', 'Продолжай',
    'Пропустим имя', 'Пропусти моё имя', 'Можно пропустить?', 'Можно мне без имени?', 'Я тебе потом скажу', 'Пусть будет без имени', 'Останемся без имени',
)
HOLD=('Сейчас','Я сейчас скажу','Щас','Минутку','Секунду','Подожди','Погоди, пожалуйста',
      'Секундочку, Мишка', 'Одну секунду','Минуту','Постой','Подожди, сейчас скажу')
VALID=(('Ира','Ира'),('Андрюша меня зовут','Андрюша'),('Меня зовут Ты','Ты'),('Меня зовут Позже','Позже'),
       ('Моё имя Потом','Потом'),('Зови меня Вперёд','Вперёд'),('Нет, меня зовут Нева','Нева'),
       ('Меня зовут Али-Муса','Али-Муса'),('Меня зовут МухӀаммад','МухӀаммад'),('Я Рома','Рома'))
SKIP_REASON='exhibition_name_skipped_to_age'
HOLD_REASON='guest_name_wait_requested'

@pytest.mark.parametrize('text',SKIP+HOLD+('Потом, подожди','Дальше, не сейчас','Сегодня','Вчера','Завтра'))
def test_name_claim_cannot_be_a_sequencing_word(text):
    assert normalize_exhibition_name(text) is None

@pytest.mark.parametrize('text,name',VALID)
def test_explicit_self_introduction_keeps_literal_names(text,name):
    assert not onboarding_declined(text)
    assert normalize_exhibition_name(text)==name

async def begin(h,p):
    h.app.name_audio_registry=None
    await h.name(hint=p in {'hint','after'})
    await playback_started(h)
    old=dict(h.app._active_audio[h.sid])
    if p not in {'hint','question'}:
        await h.complete()
        if p in {'candidate','confirmation'}:
            await speech(h,'recognized_pcm','Ира, наверное')
            assert h.state.pending_name=='Ира' and not h.state.display_name
            old=dict(h.app._active_audio[h.sid])
            if p=='candidate':await h.complete()
        elif p=='retry':
            await speech(h,'recognized_pcm','А как тебя зовут?')
            from app.foundation.canonical_contract import NAME_FRAGMENT_HINT
            assert h.state.active_audio_id=='NAME_BUTTON_HINT' and h.render.texts[-1]==NAME_FRAGMENT_HINT
            old=dict(h.app._active_audio[h.sid])
    return {**{k:old[k] for k in ('token','generation','playback_id','playback_lease')},
            'response_id':old['content_id']}

async def anonymous_age(h,old):
    age(h)
    assert not h.state.name_confirmation_ready
    assert {f'button_{i}' for i in range(1,8)} <= set(h.state.expected_inputs)
    version=h.state.state_version
    await h.send('AudioCompleted',old)
    assert h.state.state_version==version and h.state.active_audio_id=='PHRASE_108'
    await h.button(4);await h.release(4)
    empty(h)
    assert h.state.age_years==4 and h.state.active_audio_id=='PHRASE_107'
    assert not any(t.startswith('Рад знакомству,') for t in h.render.texts)
    await h.complete()
    assert h.state.mode=='exhibition_onboarding_complete'
    await tick(h,9.1)
    assert h.state.active_audio_id not in {'NAME_BUTTON_HINT','PHRASE_074','NAME_GREETING'}

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['question','idle','hint','after','retry','confirmation','candidate'])
@pytest.mark.parametrize('route',['recognized_pcm','typed'])
@pytest.mark.parametrize('text',['Дальше','Можно без имени?','Потом'])
async def test_real_name_slot_skips_to_age_without_accepting_an_alias(phase,route,text):
    h=ChildHarness()
    try:
        old=await begin(h,phase)
        r=await speech(h,route,text,.86)
        assert r['reason']==SKIP_REASON
        await anonymous_age(h,old)
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('text',SKIP)
async def test_short_responses_are_not_personalized_even_if_awake(text):
    h=ChildHarness()
    try:
        old=await begin(h,'idle')
        r=await speech(h,'recognized_pcm',text,.94)
        assert r['reason']==SKIP_REASON
        await anonymous_age(h,old)
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('text',HOLD)
@pytest.mark.parametrize('phase',['idle','after'])
async def test_actual_pause_preserves_one_new_quiet_window_and_accepts_real_reply(phase,text):
    h=ChildHarness()
    try:
        await begin(h,phase)
        dt=5.0 if phase=='idle' else 8.0
        await tick(h,dt-.02)
        version=h.state.state_version
        r=await speech(h,'recognized_pcm',text,.94)
        assert r['reason']==HOLD_REASON
        await tick(h,.04)
        empty(h)
        assert not h.state.active_audio_id and h.state.state_version==version
        await speech(h,'recognized_pcm','Андрюша меня зовут',.774)
        assert h.state.display_name=='Андрюша' and h.state.active_audio_id=='PHRASE_108'
        await h.button(5)
        assert h.state.active_audio_id=='NAME_GREETING' and h.render.texts[-1]=='Рад знакомству, Андрюша!'
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['idle','after'])
async def test_repeated_waits_are_bounded(phase):
    h=ChildHarness()
    try:
        await begin(h,phase)
        dt=5.0 if phase=='idle' else 8.0
        await tick(h,1.)
        assert (await speech(h,'recognized_pcm','Погоди'))['reason']==HOLD_REASON
        await tick(h,dt-.03)
        assert not h.state.active_audio_id
        assert (await speech(h,'recognized_pcm','Погоди'))['reason']==HOLD_REASON
        await tick(h,.04)
        assert h.state.active_audio_id=='NAME_BUTTON_HINT'
        assert (h.render.texts[-1]=='Давай без имени.')==(phase=='after')
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('line,name',VALID)
async def test_actual_explicit_name_wins_over_homographs(line,name):
    h=ChildHarness()
    try:
        await begin(h,'idle')
        await speech(h,'recognized_pcm',line,.94)
        assert h.state.display_name==name and h.state.active_audio_id=='PHRASE_108'
        await h.button(7)
        assert h.state.active_audio_id=='NAME_GREETING'
        assert h.render.texts[-1]==f'Рад знакомству, {name}!'
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('point',['during','across','after','queued'])
@pytest.mark.parametrize('hint',[True,False])
async def test_optional_skip_survives_the_physical_style_capture_boundary(point,hint):
    async with name_capture(hint=hint,worker=point!='queued') as (h,stand,recognized):
        worker=None
        bind(h,stand)
        class R:
            async def transcribe(self,audio,cancelled):
                recognized.append(audio.samples)
                return STTResult('Можно без имени?',.91,0.)
        h.app.s2s_audio.recognizer=R()
        old=dict(h.app._active_audio[h.sid])
        front=stand._headless_frame_owner()
        try:
            if point=='queued':
                for _ in range(4):stand._enqueue_headless_audio_frame(np.full(512,.125,np.float32),front)
            elif point!='after':await frames(stand,.125,4)
            cursor(h,stand)
            if point!='during':
                await h.complete()
                cursor(h,stand)
                if point=='queued':
                    worker=asyncio.create_task(stand._headless_audio_worker())
                    await settled(stand)
                if point=='after': await frames(stand,.125,4)
            await frames(stand,.25,12)
            await frames(stand,0.,20)
            await drain(h)
            assert len(recognized)==1
            expected=np.asarray([.125]*2048 + [.25]*6144, dtype='<f4').tobytes()
            assert np.asarray(recognized[0],dtype='<f4').tobytes().count(expected)==1
            cursor(h,stand)
            await anonymous_age(h,{**{k:old[k] for k in ('token','generation','playback_id','playback_lease')},
                                    'response_id':old['content_id']})
        finally:
            if worker:
                worker.cancel()
                await asyncio.gather(worker,return_exceptions=True)

@pytest.mark.asyncio
@pytest.mark.parametrize('first',['Дальше','Можно без имени?','Сейчас'])
@pytest.mark.parametrize('point',['endpoint','active','preroll'])
async def test_delayed_turn_cannot_retire_a_new_answer(first,point):
    from test_name_overlap_during_retry import run
    r,decoded,checked,dropped=await run(point,first)
    assert r[-1][1:5]==['exhibition_age_prompt','exhibition_age_question_started','PHRASE_108','Андрюша']
    assert len(decoded)==2 and checked==[first,'Андрюша'] and not dropped

@pytest.mark.asyncio
@pytest.mark.parametrize('first,second',[('Можно без имени?','Мне нужна помощь'),('Мне нужна помощь','Дальше')])
async def test_pending_help_or_late_skip_keeps_help(first,second):
    from test_name_overlap_during_retry import run
    r,_,_,_=await run('endpoint',first,second)
    assert (r[-1][2],r[-1][4])==('help_requested',None)

@pytest.mark.asyncio
@pytest.mark.parametrize('control',['button','hangup'])
async def test_new_press_or_hangup_revokes_pending_skip(control):
    from test_name_overlap_during_retry import run
    r,_,_,_=await run('endpoint','Дальше',control=control)
    if control=='button':
        assert r[-1][1:5]==['exhibition_age_prompt','exhibition_name_skipped_to_age','PHRASE_108',None]

@pytest.mark.asyncio
@pytest.mark.parametrize('s',['Дальше','Давай без имени','Потом','Сейчас'])
async def test_very_low_confidence_is_not_a_command(s):
    h=ChildHarness()
    try:
        await begin(h,'idle')
        r=await speech(h,'recognized_pcm',s,.02)
        assert r['reason'] not in {HOLD_REASON,SKIP_REASON}
        assert h.state.mode=='exhibition_name_capture'
        empty(h)
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('s',['Ира','Привет, Мишка, мне семь'])
async def test_current_age_selection_is_not_rewritten(s):
    h=ChildHarness()
    try:
        await begin(h,'idle')
        await h.button(4);await h.release(4);await h.complete()
        r=await speech(h,'recognized_pcm',s)
        assert r['reason']!=SKIP_REASON and h.state.display_name is None
        if s=='Ира':
            assert not h.state.reported_age
        else:
            assert h.state.reported_age==7 and h.state.active_audio_id=='PHRASE_107'
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('text,expected',[
    ('Позови взрослого, пожалуйста','help_requested'),
    ('Без имени, позови взрослого','help_requested'),
    ('Можно без имени? Позови взрослого','help_requested'),
    ('Потом, мне трудно дышать','urgent_safety'),
    ('Дальше, я задыхаюсь','urgent_safety'),
    ('Дальше, мне очень больно','concern_dialogue_empathy'),
    ('Мама, можно без имени?','speech_addressed_elsewhere'),
    ('Не буду называть имя','exhibition_onboarding_declined'),
    ('Пропусти','exhibition_onboarding_declined'),
])
async def test_real_priority_and_existing_refusal_survive(text,expected):
    h=ChildHarness()
    try:
        await begin(h,'idle')
        assert (await speech(h,'recognized_pcm',text,.94))['reason']==expected
        assert h.state.display_name is None and not h.state.pending_name and not h.state.reported_age
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('text',[
    'Можно без имени? Нет, я Вика', 'Не переходи дальше', 'Давай не будем дальше',
    'Саша, потом зайдём', 'Мама сказала: «Потом»', 'В сказке сказали «Дальше»',
    'Дальше, помоги мне', 'Мне нужна помощь. Можно без имени?', 'Дальше! Мне нужна помощь!',
    'Вопрос: можно без имени?', 'А дальше что?', 'Подожди, меня зовут Катя',
])
async def test_partial_or_mixed_request_is_never_consumed_as_slot_control(text):
    # Not a claim that the separate mixed-help engine approves every variant.
    h=ChildHarness()
    try:
        await begin(h,'idle')
        r=await speech(h,'recognized_pcm',text,.94)
        assert r['reason'] not in {HOLD_REASON,SKIP_REASON}
        assert h.state.display_name is None and not h.state.pending_name
    finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('point',['endpoint','active','preroll'])
@pytest.mark.parametrize('hint',[True,False])
@pytest.mark.parametrize('first,second,expected',[
    ('Дальше','Андрюша','exhibition_age_question_started'),
    ('Сейчас','Андрюша','exhibition_age_question_started'),
    ('Потом','Мне нужна помощь','help_requested'),
    ('Без имени','Мне трудно дышать','urgent_safety'),
    ('Дальше','Позови взрослого','help_requested'),
])
async def test_old_control_cannot_drop_a_second_turn_during_owned_audio(point,hint,first,second,expected):
    async with name_capture(hint=hint) as (h,stand,decoded):
        bind(h,stand)
        entered,release=asyncio.Event(),asyncio.Event()
        previous=h.app.safety_classifier.classify
        async def hold(*a,**kw):
            if not entered.is_set():entered.set();await release.wait()
            return await previous(*a,**kw)
        h.app.safety_classifier.classify=hold
        class Recognizer:
            async def transcribe(self,audio,cancelled):
                decoded.append(len(audio.samples))
                return STTResult(first if len(decoded)==1 else second, .94, 0.)
        h.app.s2s_audio.recognizer=Recognizer()
        try:
            await frames(stand,.125,12)
            await frames(stand,0.,20)
            await asyncio.wait_for(entered.wait(),3)
            assert h.state.active_audio_id==('NAME_BUTTON_HINT' if hint else 'PHRASE_099')
            await frames(stand,.125,4 if point=='preroll' else 12)
            if point=='endpoint': await frames(stand,0.,20)
            release.set()
            await drain(h)
            if point!='endpoint':
                await frames(stand,.25,12)
                await frames(stand,0.,20)
                await drain(h)
            assert len(decoded)==2
            assert h.state.substate==expected
            if second=='Андрюша':
                assert h.state.display_name==second and h.state.active_audio_id=='PHRASE_108'
            else:
                assert not h.state.display_name and h.state.mode=='safety_stop'
        finally:
            release.set()
            await drain(h)
