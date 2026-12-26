"""Measured PCM boundary in actual recorded-name renderer; synthetic audio only."""
from itertools import groupby
import pytest
from app.foundation.name_audio import VisitNameTTSProvider
from app.foundation.s2s import AudioChunk
from test_recorded_name_slot import Delegate,render
from test_demo_personalization import pack
from test_opening_subject import setup

RATE=24000
DAY='Привет! Как сегодня прошёл твой день?'
GREETING='Привет, Саша! Как сегодня прошёл твой день?'
ADDRESS='Привет, Саша, как сегодня прошёл твой день?'


def gaps(audio):
    # Near-digital internal quiet only, not the leading/trailing fades.
    runs=[(key,len(list(items))) for key,items in groupby(audio.samples,lambda x:abs(x)<=.001)]
    return [count for key,count in runs[1:-1] if key and count>=RATE*.020]


@pytest.mark.asyncio
@pytest.mark.parametrize('route',['full','chunk','native'])
async def test_exact_recorded_greeting_sentence_break_is_distinct_from_vocative_join(tmp_path,route):
    registry=pack(tmp_path); delegate=Delegate(); signals=[]
    provider=VisitNameTTSProvider(delegate,'Саша',registry,observe=signals.append)
    actual,=await render(provider,route,GREETING)
    measured=gaps(actual)
    assert len(measured)==2 and RATE*.034<=measured[0]<=RATE*.04
    assert RATE*140//1000<=measured[1]<=RATE*145//1000, measured
    assert signals==['recorded_name_spliced'] and actual.token==15 and actual.sample_rate==RATE
    assert len(delegate.requests)==2 and all('Саша' not in text for _,text in delegate.requests)
    ordinary,=await render(provider,route,ADDRESS)
    assert len(gaps(ordinary))==2 and all(RATE*.034<=n<=RATE*.04 for n in gaps(ordinary))


@pytest.mark.asyncio
async def test_existing_long_recording_pause_is_not_added_twice():
    class Registry:
        def resolve(self,name,*,case):
            assert name=='Саша' and case=='nominative'
            return AudioChunk((.1,)*2400+(0.,)*4800,RATE,0)
    d=Delegate(); provider=VisitNameTTSProvider(d,'Саша',Registry())
    actual,=await render(provider,'full',GREETING)
    ordinary,=await render(provider,'full',ADDRESS)
    assert len(actual.samples)==len(ordinary.samples)
    assert gaps(actual)==gaps(ordinary)  # Existing native silence already serves punctuation.
    assert gaps(actual)[1]>=RATE*.2


@pytest.mark.asyncio
async def test_actual_private_boltalka_entry_preserves_name_and_sentence_boundary(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,'4-5',warmup=False)
    sid=h.state.session_id
    monkeypatch.setattr('app.foundation.clinic_content.choice',lambda lines:lines[0])
    actual_greeting='Привет, Саша! Давай поболтаем. Я слушаю.'
    try:
        # Exact verified synthetic current identity, real private prompt path.
        h.state.display_name='Саша';h.state.onboarding_name_collected=True
        h.app.name_audio_registry=pack(tmp_path)
        delegate=Delegate();h.app.bounded_s2s.tts=delegate
        actual=[]; old=h.app.audio.play_pcm_owned
        def observed(handle,audio):
            actual.append((handle,audio))
            return old(handle,audio)
        h.app.audio.play_pcm_owned=observed
        await h.key(6)
        receipt=h.state.dialogue_memory.pending_spoken_prompt
        handle,audio=actual[-1]
        assert receipt.text==actual_greeting and receipt.playback_id==handle.playback_id
        assert handle.response_id=='DIALOGUE_INTRO' and audio.token==handle.token
        assert len(gaps(audio))==2 and RATE*140//1000<=gaps(audio)[1]<=RATE*145//1000
        assert len(delegate.requests)==2 and all('Саша' not in text for _,text in delegate.requests)
        await h.done()
        assert h.app.conversation_contexts[sid].history==[('',actual_greeting)]
    finally:await h.close()


@pytest.mark.asyncio
async def test_exact_new_authored_greeting_keeps_pause_not_unrelated_statement(tmp_path):
    registry=pack(tmp_path); delegate=Delegate()
    provider=VisitNameTTSProvider(delegate,'Саша',registry)
    actual,=await render(provider,'full','Привет, Саша! Давай поболтаем. Я слушаю.')
    unrelated,=await render(provider,'full','Привет, Саша! Солнце светит.')
    ordinary,=await render(provider,'full',ADDRESS)
    assert RATE*140//1000<=gaps(actual)[1]<=RATE*145//1000
    assert gaps(unrelated)==gaps(ordinary)  # No broad PCM/name change.
