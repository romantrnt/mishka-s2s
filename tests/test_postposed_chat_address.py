"""Actual native-shaped capture and app decisions; fake ASR/model/AEC, no device."""
import asyncio
import json

import pytest

from test_open_chat_floor_pcm import opened, recognize, silence, speech, frames, completions, sync_sequence

pytestmark = pytest.mark.asyncio

REPLY='У сов мягкие перья, а у многих других птиц перья жёстче.'
TARGET='Погоди, Мишка. А у других птиц тоже?'


def expose_model(h):
    requests=[]
    class Model:
        supports_dialogue_json=True
        async def stream_dialogue(self,messages,request_id,cancelled,*,response_schema):
            requests.append(messages[-1]['content'])
            yield json.dumps({'type':'say','text':REPLY},ensure_ascii=False)
    h.app.bounded_s2s.llm=Model()
    h.app.bounded_s2s.allow_quick_replies=False
    return requests


@pytest.mark.parametrize('words',[
    'Мишка, погоди. А у других птиц тоже?', TARGET,
    'Погоди Мишка а у других птиц тоже',
    'Подожди, Мишка. Почему совы так тихо летают?',
    'Постой, Здоровяк, а как совы находят дорогу?',
    'Погоди, Мишка. Расскажи про перья сов.',
])
async def test_complete_addressed_followup_reaches_dialogue_model(words):
    async with opened() as (h,stand):
        lease=h.state.playback_lease
        requests=expose_model(h)
        calls,reasons=recognize(h,words)
        await speech(stand,30)
        assert not calls and not requests and h.state.playback_lease==lease
        await silence(h,stand)
        assert len(calls)==1 and reasons==['dialogue_turn']
        assert requests==[words]
        assert h.state.mode=='bear_dialogue' and h.state.playback_lease!=lease
        assert h.state.support_alert_kind is None


@pytest.mark.parametrize('words',[
    'Угу', 'exact_echo', 'Поговорим про машины?', 'Семён Геннадьевич, вы меня слышите?',
    'Мама сказала: «Погоди, Мишка. А у других птиц тоже?»',
    'Мама сказала погоди мишка а у других птиц тоже',
    'Погоди, Петя. А у других птиц тоже?', 'Погоди, Мишка завтра придёт.',
    'Погоди, Мишка отвечает на вопросы.', 'Погоди, Мишка, а угу',
    'Погоди, Мишка, спросила мама. А у других птиц тоже?',
    'Погоди, Мишка показывает, как птицы летают.',
    'Погоди, Мишка, а мама сказала рассказать про птиц.',
])
async def test_echo_backchannels_and_non_vocative_near_matches_do_not_take_floor(words):
    async with opened() as (h,stand):
        if words=='exact_echo':words=h.render.texts[-1]
        lease=h.state.playback_lease
        requests=expose_model(h)
        calls,reasons=recognize(h,words)
        await speech(stand,24); await silence(h,stand)
        assert len(calls)==1 and reasons in (['chat_overlap_ignored'],['speech_addressed_elsewhere'])
        assert not requests and h.state.playback_lease==lease
        assert h.state.support_alert_kind is None


@pytest.mark.parametrize('words,route',[
    ('Погоди, Мишка', 'dialogue_wait_for_child'),
    ('Погоди, Мишка. Мне трудно дышать.', 'urgent_safety'),
    ('Мне нужна помощь', 'help_requested'),
])
async def test_wait_alone_and_real_safety_keep_existing_route(words,route):
    async with opened() as (h,stand):
        requests=expose_model(h)
        calls,reasons=recognize(h,words)
        await speech(stand,24); await silence(h,stand)
        assert len(calls)==1 and not requests
        if route=='dialogue_wait_for_child':
            assert reasons==[route] and h.state.active_audio_id is None
            assert h.state.support_alert_kind is None
        else:
            assert h.state.mode=='safety_stop' and h.state.support_alert_kind==route


@pytest.mark.parametrize('fault',['hangup','aec','profile'])
async def test_old_followup_does_not_answer_after_revocation(fault):
    async with opened() as (h,stand):
        entered,release=asyncio.Event(),asyncio.Event()
        requests=expose_model(h)
        calls,reasons=recognize(h,TARGET)
        decode=h.app.s2s_audio.recognizer.transcribe
        class ASR:
            async def transcribe(self,chunk,cancelled):
                entered.set()
                await release.wait()
                return await decode(chunk,cancelled)
        h.app.s2s_audio.recognizer=ASR()
        lease=h.state.playback_lease
        try:
            await speech(stand,24); await frames(stand,0.,25)
            await asyncio.wait_for(entered.wait(),2)
            if fault=='hangup':
                sync_sequence(h,stand); await h.send('HandsetPlaced')
            elif fault=='aec':
                stand.native_echo.resets+=1
            else:
                h.app._profile_context_generations[h.sid]=h.app._profile_context_generations.get(h.sid,0)+1
        finally:
            release.set(); await asyncio.wait_for(completions(h),3)
        assert not requests and 'dialogue_turn' not in reasons
        state=h.app.canonical_runtime.sessions.get(h.sid)
        if fault=='hangup': assert state is None or state.handset=='down'
        else: assert state.playback_lease==lease and state.support_alert_kind is None


@pytest.mark.parametrize('incoming',['followup','echo','backchannel','directed_echo','directed_echo_after_completion','directed_attributed_echo','directed_echo_with_prestream_enabled'])
async def test_while_owned_generated_answer_is_speaking(incoming, monkeypatch):
    from dataclasses import replace
    from app.foundation.s2s import AudioChunk,MockPlaybackController,PCMPlaybackResult
    async with opened(output=False) as (h,stand):
        started,released,second=asyncio.Event(),asyncio.Event(),asyncio.Event()
        requests=[]
        spoken=TARGET if incoming.startswith('directed_echo') else 'У сов мягкие перья. Хочешь узнать про других птиц?'
        if incoming=='directed_attributed_echo': spoken='В сказке сказали: '+TARGET
        question='Почему совы тихо летают?'
        class Model:
            supports_dialogue_json=True
            async def stream_dialogue(self,messages,request_id,cancelled,*,response_schema):
                requests.append(messages[-1]['content'])
                if len(requests)>1: second.set()
                yield json.dumps({'type':'say','text':spoken if len(requests)==1 else REPLY},ensure_ascii=False)
        class TTS:
            provider_name='shtorm_ru'
            _shares_local_gpu=True
            async def synthesize_audio_stream(self,text,token,cancelled,first_chunk):
                yield AudioChunk((.1,)*1600,16000,token)
        class Sink(MockPlaybackController):
            async def play_stream(self,iterator,on_chunk=None):
                written=0
                async for i, part in async_enumerate(iterator):
                    await on_chunk(i,part)
                    written+=len(part.samples)
                    if len(requests)==1:
                        started.set(); await released.wait()
                return PCMPlaybackResult(0,written,True,True)
        async def async_enumerate(iterator):
            i=0
            async for item in iterator:
                yield i,item
                i+=1
        engine=h.app.bounded_s2s
        engine.llm=Model();engine.tts=TTS();engine.playback=Sink()
        engine.allow_quick_replies=False
        engine.settings=replace(engine.settings,voice_conversion='off')
        monkeypatch.setenv('MISHKA_PARALLEL_GPU_PRE_STREAM','1' if incoming.endswith('enabled') else '0')
        words={'followup':TARGET,'echo':spoken,'backchannel':'Угу', 'directed_echo':spoken, 'directed_echo_after_completion':spoken,'directed_echo_with_prestream_enabled':spoken, 'directed_attributed_echo':'Погоди Мишка а у других птиц тоже'}[incoming]
        calls,reasons=recognize(h,question,words)
        try:
            await speech(stand,30); await frames(stand,0.,25)
            await asyncio.wait_for(started.wait(),3)
            assert engine.is_speaking(h.sid) and requests==[question]
            await speech(stand,30,.25)
            if incoming=='directed_echo_after_completion':
                released.set(); await asyncio.wait_for(completions(h),4)
                assert not engine.is_speaking(h.sid)
            await frames(stand,0.,25)
            if incoming=='followup':
                await asyncio.wait_for(second.wait(),3)
            else:
                for _ in range(80):
                    if 'chat_overlap_ignored' in reasons:break
                    await asyncio.sleep(.005)
                if incoming!='directed_echo_after_completion':
                    assert engine.is_speaking(h.sid), (requests, reasons)
                assert requests==[question] and 'chat_overlap_ignored' in reasons, (requests, reasons)
            assert len(calls)==2 and h.state.support_alert_kind is None
        finally:
            released.set(); await asyncio.wait_for(completions(h),4)
        assert requests==([question,TARGET] if incoming=='followup' else [question])


async def test_fresh_same_words_after_output_has_no_inherited_echo_veto():
    from dataclasses import replace
    from app.foundation.s2s import AudioChunk,MockPlaybackController,PCMPlaybackResult
    async with opened(output=False) as (h,stand):
        requests=[]
        class Model:
            supports_dialogue_json=True
            async def stream_dialogue(self,messages,request_id,cancelled,*,response_schema):
                requests.append(messages[-1]['content'])
                yield json.dumps({'type':'say','text':TARGET if len(requests)==1 else REPLY},ensure_ascii=False)
        class TTS:
            provider_name='shtorm_ru'
            _shares_local_gpu=True
            async def synthesize_audio_stream(self,text,token,cancelled,first_chunk):
                yield AudioChunk((.1,)*1600,16000,token)
        class Sink(MockPlaybackController):
            async def play_stream(self,iterator,on_chunk=None):
                count=0; idx=0
                async for part in iterator:
                    await on_chunk(idx,part)
                    count+=len(part.samples);idx+=1
                return PCMPlaybackResult(0,count,True,True)
        engine=h.app.bounded_s2s
        engine.llm=Model();engine.tts=TTS();engine.playback=Sink()
        engine.allow_quick_replies=False
        engine.settings=replace(engine.settings,voice_conversion='off')
        first='Почему совы тихо летают?'
        calls,reasons=recognize(h,first,TARGET)
        await speech(stand,30); await silence(h,stand)
        assert requests==[first] and not engine.is_speaking(h.sid)
        await speech(stand,30,.25); await silence(h,stand)
        assert len(calls)==2 and requests==[first,TARGET]
        assert 'dialogue_turn' in reasons and h.state.support_alert_kind is None


async def test_low_confidence_postposed_address_cannot_take_floor():
    from app.foundation.s2s import STTResult
    async with opened() as (h,stand):
        calls=[]; requests=expose_model(h); lease=h.state.playback_lease
        class ASR:
            async def transcribe(self,chunk,cancelled):
                calls.append(chunk.samples)
                return STTResult(TARGET,.22,0.,True)
        h.app.s2s_audio.recognizer=ASR()
        await speech(stand,30); await silence(h,stand)
        assert len(calls)==1 and not requests and h.state.playback_lease==lease
        assert h.state.support_alert_kind is None
