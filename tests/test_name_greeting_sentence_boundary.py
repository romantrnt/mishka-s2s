"""Synthetic actual native ASR/name owner path; no real visitor data."""
import asyncio
import json

import pytest

from app.foundation.canonical_contract import normalize_exhibition_name
from app.foundation.config import Settings
from app.foundation.s2s import STTResult
from test_asr_natural_completion_races import key
from test_headless_capture_discontinuity import frames
from test_name_hint_capture_continuity import name_capture
from test_game_prompt_capture_continuity import complete
from test_name_initial_quiet import cursor

ROMA = "Рома"
INTRO = "Привет, Мишка. Меня зовут Рома"
POSITIVE = (
    (INTRO, ROMA),
    ("Привет! Мишка, меня зовут Рома", ROMA),
    ("Здравствуй, Мишка! Я Рома", ROMA),
    ("Привет. Меня зовут Полина. Я пришла с мамой", "Полина"),
    ("Привет, Мишка. Меня зовут Рома. Мы с папой сделали кормушку", ROMA),
    ("Привет Мишка меня зовут Рома", ROMA),
    ("Меня зовут Рома", ROMA),
)
NEGATIVE = (
    "Привет, Мишка. «Меня зовут Рома»",
    "Привет, Мишка. Мама сказала: меня зовут Рома",
    "Привет, Мишка. Не меня зовут Рома",
    "Привет, Мишка. Меня зовут Рома или Петя",
    "Привет, Мишка. Я не Рома",
    "Привет, Мишка. Рома",
    "Привет, Мишка. Как меня зовут?",
    "Привет, Мишка. Меня зовут Рома, а меня Дима",
    "Привет, Мишка. Я Рома, а меня Дима",
    "Привет, Мишка. Я Рома. Я не Рома",
    "Привет, Мишка. Я Рома. Я Петя",
)

@pytest.mark.parametrize('text,name', POSITIVE)
def test_complete_greeting_sentence_preserves_literal_self_declaration(text,name):
    assert normalize_exhibition_name(text)==name

@pytest.mark.parametrize('text',NEGATIVE)
def test_greeting_punctuation_never_promotes_other_quoted_or_uncertain_name(text):
    assert normalize_exhibition_name(text) is None

async def native_turn(h,stand,text,confidence=.99,unknown=False):
    """Await the exact admitted native decoder, not a drained frame queue."""
    entered,release=asyncio.Event(),asyncio.Event()
    calls,reasons=[],[]
    class ASR:
        async def transcribe(self,audio,cancelled):
            assert not cancelled()
            entered.set()
            await release.wait()
            assert not cancelled()
            calls.append(audio.samples)
            return STTResult(text,confidence,0.,unknown)
    async def updated(_sid,result):
        reasons.append(result.get('reason'))
    h.app.s2s_audio.recognizer=ASR()
    h.app.audio_update_hook=updated
    cursor(h,stand)
    try:
        assert stand._headless_audio_accepting()
        await frames(stand,.125,12)
        await frames(stand,0.,20)
        owner,=h.app._audio_completions[h.sid]
        await asyncio.wait_for(entered.wait(),5)
        assert not calls and not owner.done()
    finally:
        release.set()
    done,_=await asyncio.wait({owner},timeout=5)
    assert owner in done,'owned recognition did not complete'
    await owner
    assert len(calls)==1 and calls[0][:6144]==(.125,)*6144
    cursor(h,stand)
    await asyncio.gather(*tuple(h.app._journal_jobs))
    return reasons

def journal_name(h):
    snap=h.app._journal_snapshot(h.sid)
    changes=snap.get('addressing',{}).get('changes',[])
    return changes[-1].get('name') if changes else None

def exact_name(h,name):
    assert h.state.display_name==name and h.state.onboarding_name_collected
    assert h.state.pending_name is None
    assert h.state.dialogue_memory.bounded_turns==[{'kind':'name','value':name}]
    assert journal_name(h)==name

async def start(h,stand):
    h.app._init_session_journal(Settings(profile='mock',session_journal_mode='session'))
    old=dict(h.app._active_audio[h.sid])
    await complete(h,stand)
    assert h.state.mode=='exhibition_name_capture' and h.state.active_audio_id is None
    return old

@pytest.mark.asyncio
@pytest.mark.parametrize('text,name', POSITIVE[:5])
async def test_high_confidence_actual_native_name_age_and_address_owner(text,name):
    async with name_capture(hint=False) as (h,stand,_):
        old=await start(h,stand)
        reasons=await native_turn(h,stand,text)
        assert reasons==['exhibition_age_question_started']
        exact_name(h,name)
        assert h.state.mode=='exhibition_age_prompt' and h.state.active_audio_id=='PHRASE_108'
        age=dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted',{**old,'response_id':'PHRASE_099'})
        assert h.app._active_audio[h.sid]==age
        await complete(h,stand)
        resolved,spoken_pcm=[],[]
        registry=h.app.name_audio_registry
        original_resolve=registry.resolve
        original_play=h.app.audio.play_pcm_owned
        def observe_name(value,*,case='nominative'):
            audio=original_resolve(value,case=case)
            resolved.append((value,case,bool(audio and audio.samples)))
            return audio
        def observe_play(handle,audio):
            spoken_pcm.append((handle,audio))
            return original_play(handle,audio)
        registry.resolve=observe_name
        h.app.audio.play_pcm_owned=observe_play
        index=len(h.render.texts)
        await key(h,stand,5)
        assert h.state.mode=='exhibition_age_complete' and h.state.active_audio_id=='NAME_GREETING'
        # Known names may be genuinely spliced from the existing authorized
        # registry rather than synthesized by the delegate. Verify that real
        # selection or literal TTS path, plus actual current nonempty PCM.
        assert (name in ' '.join(h.render.texts[index:])
                or (name,'nominative',True) in resolved)
        handle,audio=spoken_pcm[-1]
        assert handle.response_id==h.played[-1].response_id=='NAME_GREETING'
        assert audio.samples and audio.token==handle.token and audio.session_id==h.sid
        private=h.app._active_audio[h.sid]
        assert private['playback_lease']==handle.playback_lease==h.played[-1].playback_lease
        assert name not in json.dumps(h.app.last_canonical_effects,ensure_ascii=False)

@pytest.mark.asyncio
@pytest.mark.parametrize('confidence',[.25,.60,.749,.75])
async def test_new_greeting_form_respects_existing_name_threshold_and_real_confirmation(confidence):
    async with name_capture(hint=False) as (h,stand,_):
        old=await start(h,stand)
        reasons=await native_turn(h,stand,INTRO,confidence)
        if confidence>=.75:
            assert reasons==['exhibition_age_question_started']
            exact_name(h,ROMA)
            return
        assert reasons==['exhibition_name_confirmation_started']
        assert h.state.pending_name==ROMA and not h.state.name_confirmation_ready
        assert h.state.display_name is None and not h.state.onboarding_name_collected
        assert journal_name(h) is None
        assert h.state.active_audio_id=='NAME_CONFIRMATION'
        candidate=dict(h.app._active_audio[h.sid])
        assert h.played[-1].response_id=='NAME_CONFIRMATION'
        assert ROMA in h.render.texts[-1]
        assert ROMA not in json.dumps(h.app.last_canonical_effects,ensure_ascii=False)
        await h.send('AudioCompleted',{**old,'response_id':'PHRASE_099'})
        assert h.app._active_audio[h.sid]==candidate and not h.state.name_confirmation_ready
        await complete(h,stand)
        assert h.state.name_confirmation_ready and h.state.display_name is None
        assert await native_turn(h,stand,'Да')==['exhibition_age_question_started']
        exact_name(h,ROMA)
        age=dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted',{**candidate,'response_id':'NAME_CONFIRMATION'})
        assert h.app._active_audio[h.sid]==age

@pytest.mark.asyncio
@pytest.mark.parametrize('confidence,unknown',[(.24,False),(.99,True)])
async def test_untrusted_recognized_text_is_not_an_identity(confidence,unknown):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert h.app.s2s_audio.config.stt_confidence_threshold==.25
        await native_turn(h,stand,INTRO,confidence,unknown)
        assert h.state.display_name is None and h.state.pending_name is None
        assert not h.state.onboarding_name_collected and journal_name(h) is None

@pytest.mark.asyncio
@pytest.mark.parametrize('text',(*NEGATIVE[:4],*NEGATIVE[-3:]))
async def test_actual_native_rejected_greeting_never_assigns_or_confirms(text):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        await native_turn(h,stand,text)
        assert h.state.display_name is None and h.state.pending_name is None
        assert not h.state.onboarding_name_collected and journal_name(h) is None

@pytest.mark.asyncio
async def test_safety_disclosure_in_same_greeting_wins_over_name():
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        reasons=await native_turn(h,stand,INTRO+'. Мне трудно дышать.')
        assert reasons==['urgent_safety']
        assert h.state.mode=='safety_stop' and h.state.active_audio_id=='PHRASE_091'
        assert h.state.display_name is None and h.state.pending_name is None
        assert journal_name(h) is None

@pytest.mark.asyncio
@pytest.mark.parametrize('confidence',[.99,.60])
async def test_actual_name_question_overlap_retains_exact_name_authority(confidence):
    async with name_capture(hint=False) as (h,stand,_):
        h.app._init_session_journal(Settings(profile='mock',session_journal_mode='session'))
        old=dict(h.app._active_audio[h.sid])
        assert h.state.mode=='exhibition_name_question' and old['content_id']=='PHRASE_099'
        reasons=await native_turn(h,stand,INTRO,confidence)
        if confidence>=.75:
            assert reasons==['exhibition_age_question_started']
            exact_name(h,ROMA)
            assert h.state.active_audio_id=='PHRASE_108'
        else:
            assert reasons==['exhibition_name_confirmation_started']
            assert h.state.display_name is None and h.state.pending_name==ROMA
            assert h.state.active_audio_id=='NAME_CONFIRMATION' and journal_name(h) is None
        new=dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted',{**old,'response_id':'PHRASE_099'})
        assert h.app._active_audio[h.sid]==new

@pytest.mark.asyncio
async def test_plain_direct_name_preserves_existing_medium_confidence_policy():
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert await native_turn(h,stand,'Меня зовут Рома',.60)==['exhibition_age_question_started']
        exact_name(h,ROMA)

@pytest.mark.asyncio
async def test_recognized_clipped_name_after_greeting_uses_existing_truthful_fragment_cue():
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        reasons=await native_turn(h,stand,'Привет, Мишка. Меня зовут')
        assert reasons==['exhibition_name_fragment_clarification']
        assert h.state.display_name is None and h.state.pending_name is None
        assert h.state.active_audio_id=='NAME_BUTTON_HINT' and journal_name(h) is None
        assert h.played[-1].response_id=='NAME_BUTTON_HINT'
        assert h.render.texts[-1]=='Назови только имя. Или нажми любую кнопку.'
