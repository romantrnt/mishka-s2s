"""The real playback lease, not an unsent scene effect, seeds model history."""
import json
import pytest
from test_opening_subject import setup, hear


@pytest.mark.asyncio
async def test_exact_spoken_invitation_is_an_assistant_turn(monkeypatch, tmp_path):
    h, requests = await setup(monkeypatch, tmp_path, warmup=False)
    sid = h.state.session_id
    try:
        monkeypatch.setattr('app.foundation.clinic_content.choice', lambda lines: lines[0])
        await h.key(6)
        lease = dict(h.app._active_audio[sid])
        assert not requests
        await h.done()
        assert h.app.conversation_contexts[sid].history == [('', 'Привет! Давай поболтаем. Я слушаю.')]
        assert h.app.conversation_contexts[sid].turns == 0
        await h.send('AudioCompleted', {**lease, 'response_id': 'DIALOGUE_INTRO'})
        await hear(h, 'Я люблю динозавров!')
        assert len(requests) == 1
        spoken = [m for m in requests[0]['messages'] if m['role'] != 'system']
        assert spoken == [{'role':'assistant', 'content':'Привет! Давай поболтаем. Я слушаю.'}, {'role':'user','content':'Я люблю динозавров!'}]
        h.clock += 1
        await hear(h, 'Расскажи еще!')
        spoken = [m for m in requests[1]['messages'] if m['role'] != 'system']
        assert spoken[0] == {'role':'assistant','content':'Привет! Давай поболтаем. Я слушаю.'}
        assert sum(m['content']=='Привет! Давай поболтаем. Я слушаю.' for m in spoken) == 1
        assert all(m['content'] for m in spoken)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('bad', ['Что тебе нравится?', 'Что ты любишь?', 'Здорово! Что тебе нравится?'])
async def test_repeated_starter_retries_before_tts(monkeypatch, bad):
    from test_dialogue_json_contract import wire, engine, context
    replies = iter([bad, 'Динозавры бывают огромными.'])
    requests = wire(monkeypatch, lambda _: json.dumps({'type':'say','text':next(replies)}, ensure_ascii=False))
    e, c = engine(), context(band='4-5')
    c.history = [('', 'Что тебе нравится?')]
    result = await e.run_text_turn('Мне нравятся динозавры!', c)
    assert result.chunks == ('Динозавры бывают огромными.',)
    assert len(requests) == 2 and not result.fallback_reason
    for request in requests:
        spoken = [m for m in request['messages'] if m['role'] != 'system']
        assert spoken == [{'role':'assistant','content':'Что тебе нравится?'}, {'role':'user','content':'Мне нравятся динозавры!'}]
    assert 'already spoken' in requests[0]['messages'][0]['content']
    assert c.history[-1] == ('Мне нравятся динозавры!', 'Динозавры бывают огромными.')
    assert c.turns == 1 and len(e.playback.played) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('known', [True, False])
async def test_verified_name_only_private_delivery(monkeypatch, tmp_path, known):
    h, requests = await setup(monkeypatch, tmp_path, warmup=False)
    sid = h.state.session_id
    journals = []
    try:
        h.state.display_name = 'Рома'
        h.state.onboarding_name_collected = known
        monkeypatch.setattr('app.foundation.clinic_content.choice', lambda lines: lines[0])
        h.app._journal_audio_plan = lambda sid, content, text, source, **kw: journals.append((content,text,kw))
        result, _ = await h.key(6)
        text = 'Привет, Рома! Давай поболтаем. Я слушаю.' if known else 'Привет! Давай поболтаем. Я слушаю.'
        receipt = h.state.dialogue_memory.pending_spoken_prompt
        assert receipt.text == text
        assert 'Рома' not in json.dumps(h.state.snapshot(),ensure_ascii=False)
        assert 'Рома' not in json.dumps(result,ensure_ascii=False)
        assert 'Рома' not in json.dumps(h.app._active_audio[sid],ensure_ascii=False)
        assert journals[-1] == ('DIALOGUE_INTRO', None if known else text, {'private':known})
        assert not known or getattr(h.state, '_native_chat_public_prompt',None) is None
        await h.done()
        assert h.app.conversation_contexts[sid].history == [('',text)]
        assert h.state.dialogue_memory.pending_spoken_prompt is None
        await hear(h,'Расскажи про динозавров!')
        assert {'role':'assistant','content':text} in requests[0]['messages']
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('terminal',['AudioFailed','ButtonPressed','SessionReset'])
async def test_no_unheard_starter_or_stale_completion(monkeypatch,tmp_path,terminal):
    h, requests = await setup(monkeypatch,tmp_path,warmup=False)
    sid = h.state.session_id
    try:
        await h.key(6)
        lease=dict(h.app._active_audio[sid])
        assert h.state.dialogue_memory.pending_spoken_prompt is not None
        await h.send(terminal, {**lease,'response_id':'DIALOGUE_INTRO'} if terminal=='AudioFailed' else {'button_id':7})
        await h.send('AudioCompleted',{**lease,'response_id':'DIALOGUE_INTRO'})
        c=h.app.conversation_contexts.get(sid)
        assert c is None or not c.history
        assert h.state.dialogue_memory.pending_spoken_prompt is None
        assert not requests
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('utterance,expect',[('Космос','dialogue_turn'),('echo','chat_overlap_ignored'),('Лев','chat_overlap_ignored')])
async def test_private_starter_native_seam_same_echo_fence(monkeypatch,utterance,expect):
    from dataclasses import replace
    from clinical_menu_guide_helpers import scene,key,complete,playback_started,sync_sequence
    from test_open_chat_floor_pcm import recognize,speech,silence
    async with scene('home') as (h,stand):
        # Synthetic private first-address fixture for the actual native echo
        # gate. The silent first-pickup route independently proves eligibility
        # without an earlier welcome; the ordinary home fixture is greeted.
        h.state.display_name='Лев';h.state.onboarding_name_collected=True
        h.state.dialogue_memory.greeting_exchanged=False
        monkeypatch.setattr('app.foundation.clinic_content.choice',lambda lines:lines[0])
        await key(h,stand,6)
        await playback_started(h)
        sync_sequence(h,stand)
        assert h.state.dialogue_memory.pending_spoken_prompt.text == 'Привет, Лев! Давай поболтаем. Я слушаю.'
        # The real name registry may splice a recorded name onto the TTS tail.
        assert h.render.texts[-1].endswith('Давай поболтаем. Я слушаю.')
        h.app.s2s_audio.config=replace(h.app.s2s_audio.config,vad_silence_ms=250,min_speech_ms=200,max_speech_ms=12000,max_buffer_seconds=15)
        h.app.s2s_audio.close_capture(h.sid)
        calls,reasons=recognize(h,'Привет, Лев! Давай поболтаем. Я слушаю.' if utterance=='echo' else utterance)
        await speech(stand,6)
        assert not calls and h.state.active_audio_id=='DIALOGUE_INTRO'
        await complete(h,stand);sync_sequence(h,stand)
        await speech(stand,11,.25)
        await silence(h,stand)
        assert len(calls)==1 and .125 in calls[0] and .25 in calls[0]
        assert reasons==[expect]


@pytest.mark.asyncio
async def test_clinical_hangup_never_retains_starter_only_as_a_child_exchange(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,warmup=False)
    sid=h.state.session_id
    try:
        h.app.canonical_runtime.exhibition_mode=False
        await h.key(6);await h.done()
        assert h.app.conversation_contexts[sid].history and h.app.conversation_contexts[sid].turns==0
        await h.send('HandsetPlaced')
        assert sid not in h.app.conversation_contexts
        assert h.state.dialogue_memory.pending_spoken_prompt is None
    finally:await h.close()


@pytest.mark.asyncio
async def test_repair_checks_final_spoken_replacement_not_only_raw_model(monkeypatch):
    from test_dialogue_json_contract import wire,engine,context
    from app.foundation.public_chat_topics import spoken_topic_opening
    responses=iter(['Давай поговорим про капибар!', 'Капибары любят воду.'])
    requests=wire(monkeypatch,lambda _:json.dumps({'type':'say','text':next(responses)},ensure_ascii=False))
    e,c=engine(),context(band='4-5');c.history=[('',spoken_topic_opening('капибара'))]
    result=await e.run_text_turn('Давай поговорим про капибар',c)
    assert result.chunks==('Капибары любят воду.',) and len(requests)==2
    assert c.turns==1 and len(e.playback.played)==1


@pytest.mark.asyncio
async def test_child_explicitly_requests_repeat_not_a_fault(monkeypatch):
    from test_dialogue_json_contract import wire,engine,context
    text='Что тебе нравится?';requests=wire(monkeypatch,json.dumps({'type':'say','text':text},ensure_ascii=False))
    e,c=engine(),context(band='4-5');c.history=[('',text)]
    out=await e.run_text_turn('Я не расслышал, повтори, пожалуйста!',c)
    assert out.chunks==(text,) and len(requests)==1
