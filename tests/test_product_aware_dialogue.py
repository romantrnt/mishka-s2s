"""Actual app-owned ASR -> main model wire -> validation -> mock owned PCM.

Fixture replies illustrate the desired conversational behaviour; they are
NOT outputs measured from the production LLM.
"""
import json
import pytest
from app.foundation.system_prompt import build_system_prompt
from test_opening_subject import setup,hear
from test_dialogue_json_contract import wire,semantic
from test_conversation_focus import authorized,statement
from test_night_starter_feeder_acceptance import capture_ports


def facts(prompt):
    block=next((line for line in prompt.splitlines() if line.startswith('PHONE_CONTEXT_DATA=')),None)
    assert block is not None, 'trusted actual device context is absent'
    return json.JSONDecoder().raw_decode(block.partition('=')[2])[0]


def kinds(request):
    return [part['properties']['type']['enum'] for part in request['format']['oneOf']]


@pytest.mark.asyncio
async def test_real_device_question_and_contextual_followup_are_grounded_speech(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,'6-7',warmup=False)
    sid=h.state.session_id
    child='А что за кнопки?'
    reply='На лапе семь кнопок. В главном меню можно выбрать игры, сказки или разговор. Сейчас стрелочка вернёт тебя в меню.'
    followup='А седьмая?'
    next_reply='В разговоре это стрелочка назад. В главном меню семь открывает день и планы.'
    replies=iter([reply,next_reply]);requests=wire(monkeypatch,lambda _:statement(next(replies)))
    checks=semantic(h.app.bounded_s2s)
    try:
        render=h.app.bounded_s2s.tts; _,generated=capture_ports(h)
        await h.key(6);await h.done();h.clock+=1
        start=len(render.texts)
        assert await hear(h,child)=='dialogue_turn'
        assert ' '.join(render.texts[start:])==reply and generated
        assert h.state.mode=='bear_dialogue' and not h.state.pending_initiative
        assert h.app.conversation_contexts[sid].history[-1]==(child,reply)
        h.clock+=1;start=len(render.texts)
        assert await hear(h,followup)=='dialogue_turn'
        assert ' '.join(render.texts[start:])==next_reply
        assert h.app.conversation_contexts[sid].history[-1]==(followup,next_reply)
        assert len(requests)==2 and authorized(checks)[-2:]==[reply,next_reply]
        for request in requests:
            data=facts(request['messages'][0]['content'])
            assert data['design']['buttons']==7 and data['design']['button_colors']['7']=='фиолетовый'
            assert data['home']['1']=='игры' and data['home']['6']=='разговор' and data['home']['7']=='день и планы'
            assert data['current']['buttons']=={'7':'вернуться в главное меню'}
            assert kinds(request)==[['say']]
            assert 'PHONE_QUESTION_DATA=' in request['messages'][0]['content']
        assert {'role':'assistant','content':reply} in requests[-1]['messages']
        for gate,request in zip(checks[-2:],requests):
            assert facts(gate['messages'][0]['content'])==facts(request['messages'][0]['content'])
    finally:await h.close()


@pytest.mark.asyncio
async def test_real_device_appearance_and_natural_preference_do_not_invent_perception(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,'4-5',warmup=False)
    sid=h.state.session_id
    child='Какого цвета у тебя телефон?'
    reply='У моего телефона матовый бирюзовый корпус и белая лапа.'
    second='Мне нравится красный, а тебе?'
    second_reply='А мне нравится зелёный, как листья в сказочном лесу.'
    replies=iter([reply,second_reply]);requests=wire(monkeypatch,lambda _:statement(next(replies)))
    try:
        render=h.app.bounded_s2s.tts
        await h.key(6);await h.done();h.clock+=1
        start=len(render.texts);assert await hear(h,child)=='dialogue_turn'
        assert ' '.join(render.texts[start:])==reply
        h.clock+=1;start=len(render.texts);assert await hear(h,second)=='dialogue_turn'
        assert ' '.join(render.texts[start:])==second_reply
        assert h.app.conversation_contexts[sid].history[-1]==(second,second_reply)
        data=facts(requests[0]['messages'][0]['content'])
        assert data['design']['body']=='матовый бирюзовый корпус' and data['design']['paw']=='белая лапа'
        assert data['current']['actual_lighting']=='unknown'
        assert kinds(requests[0])==[['say']] and 'PHONE_QUESTION_DATA=' not in requests[1]['messages'][0]['content']
        assert 'Не спорь о вкусах' in requests[1]['messages'][0]['content']
    finally:await h.close()


def test_product_prompt_distinguishes_deployment_profile_from_actual_location():
    prompt=build_system_prompt(profile=None, state={'mode':'bear_dialogue','handset':'up',
        'interaction_active':True,'interaction_route':'handset','expected_inputs':['speech','button_7','handset_down']})
    print('BASE PROMPT UTF8 BYTES',len(prompt.encode('utf-8')))
    data=facts(prompt)
    assert 'сейчас телефон стоит в детской клинике' not in prompt
    assert 'Место установки' in prompt
    assert 'Не притворяйся' in prompt
    assert data['current']['actual_lighting']=='unknown'
    assert data['current']['buttons']=={} # no actual app-owned pending-control attestation in a bare mapping


@pytest.mark.parametrize("text,kind,slot", [
    ("Мишка, что на пятёрке?", "control", 5),
    ("Что означает стрелочка?", "control", 7),
    ("А что за кнопки?", "controls", None),
    ("Какого цвета кнопки?", "appearance", None),
    ("Чем четвёрка отличается от шестёрки?", "compare_chat", None),
    ("Что ты умеешь?", "capabilities", None),
    ("Ты настоящий медведь?", "identity", None),
    ("Почему кнопки не горят?", "lighting", None),
    ("Где стоит телефон?", "location", None),
    ("Нажми семь", None, None),
    ("Семь", None, None),
    ("В книге было «что делает пятёрка?»", None, None),
    ("Что за кнопки? Мне трудно дышать.", None, None),
    ("У меня дома сломалась кнопка микроволновки.", None, None),
])
def test_closed_question_recognition_is_not_an_action(text,kind,slot):
    from app.foundation.phone_dialogue import phone_question
    query=phone_question(text)
    assert ((query.kind,query.slot) if query else (None,None)) == (kind,slot)


def test_current_scope_is_not_home_and_does_not_expose_private_menu_values():
    from app.foundation.phone_dialogue import build_phone_facts,phone_question
    active=dict(mode="bear_dialogue",safety_severity="none",interaction_active=True,
                expected_inputs=["speech","button_1","button_7","handset_down"])
    ready=facts(build_phone_facts(active,scope="offer_ready").block())
    assert ready["current"]["buttons"]=={"1":"принять предложение","7":"отказаться от предложения и продолжить разговор"}
    waiting=facts(build_phone_facts(active,scope="offer_waiting").block())
    assert waiting["current"]["buttons"]=={"7":"отказаться от предложения и продолжить разговор"}
    notice=facts(build_phone_facts(active,scope="notice").block())
    assert notice["current"]["buttons"]=={"7":"отменить предложение и продолжить разговор"}
    assert facts(build_phone_facts({**active,"safety_severity":"urgent"},scope="ordinary").block())["current"]["buttons"]=={}
    silent={**active,"mode":"root_menu","silent_mode":True,"expected_inputs":["button"]}
    assert facts(build_phone_facts(silent,scope="ordinary").block())["current"]["buttons"]=={}
    private="SYNTHETIC_PRIVATE_UNTRUSTED_LABEL"
    page={**active,"mode":"personal_story_theme","scene_menu_active":"personal_story_theme","scene_menu_phase":"ready",
          "expected_inputs":["button_1","button_6","button_7"],"scene_menu_descriptor":{
             "scene":"personal_story_theme","items":[{"slot":1,"id":private,"title":private}],"buttons":[1,6,7]}}
    block=build_phone_facts(page,scope="ordinary",menu_return_to_dialogue=True).block()
    assert private not in block
    assert facts(block)["current"]["buttons"]=={"1":"выбрать один из вариантов текущего меню",
             "6":"придумать свою сказку","7":"вернуться к разговору"}
    hist=[("Что за кнопки?","Семь кнопок."),("А седьмая?","Назад.")]
    assert phone_question("А первая",hist).slot==1
    assert phone_question("А эта?",hist).kind=="clarify_control"
    assert phone_question("Семь",hist) is None
    assert phone_question("А седьмая?",[("Как дела?","Хорошо.")]) is None


@pytest.mark.asyncio
async def test_young_device_question_uses_one_simple_actual_reply_and_independent_gate(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,"1-3",warmup=False)
    text="Что делает седьмая кнопка?"
    reply="Стрелочка возвращает в главное меню."
    requests=wire(monkeypatch,lambda _:statement(reply))
    checks=semantic(h.app.bounded_s2s)
    try:
        render=h.app.bounded_s2s.tts
        await h.key(6);await h.done();h.clock+=1
        start=len(render.texts)
        assert await hear(h,text)=="dialogue_turn"
        assert " ".join(render.texts[start:])==reply and len(reply.split())<=8
        gate=checks[-1]["messages"][0]["content"]
        assert facts(gate)==facts(requests[-1]["messages"][0]["content"])
        assert "Block a direct contradiction" in gate
        assert h.state.mode=="bear_dialogue"
    finally:await h.close()


@pytest.mark.asyncio
async def test_device_information_does_not_authorize_model_navigation_or_overrule_semantics(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,"4-5",warmup=False)
    wrong="Семёрка сейчас открывает новую сказку."
    requests=wire(monkeypatch,lambda _:statement(wrong))
    try:
        await h.key(6);await h.done();h.clock+=1
        checks=semantic(h.app.bounded_s2s,verdict="block")
        render=h.app.bounded_s2s.tts; start=len(render.texts)
        await hear(h,"Что делает седьмая кнопка?")
        assert h.state.mode=="bear_dialogue" and not h.state.pending_initiative
        assert wrong not in " ".join(render.texts[start:])
        assert wrong in authorized(checks)
        wrong_checks=[r for r,v in zip(checks,authorized(checks)) if v==wrong]
        assert facts(wrong_checks[0]["messages"][0]["content"])["current"]["buttons"]=={"7":"вернуться в главное меню"}
        assert kinds(requests[-1])==[["say"]]
    finally:await h.close()


@pytest.mark.asyncio
async def test_device_question_does_not_run_an_action_from_confident_model(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,"4-5",warmup=False)
    requests=wire(monkeypatch,lambda _:json.dumps({"type":"open_catalog","catalog":"games"}))
    try:
        await h.key(6);await h.done();h.clock+=1
        await hear(h,"Что делают кнопки?")
        assert requests and all(kinds(r)==[["say"]] for r in requests)
        assert h.state.mode=="bear_dialogue" and not h.state.pending_initiative
    finally:await h.close()


@pytest.mark.asyncio
async def test_device_identity_is_honest_not_human_or_magic_claim(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,"4-5",warmup=False)
    reply="Я сказочный Мишка. Мы разговариваем через этот телефон."
    requests=wire(monkeypatch,lambda _:statement(reply))
    try:
        await h.key(6);await h.done();h.clock+=1
        render=h.app.bounded_s2s.tts;start=len(render.texts)
        assert await hear(h,"Ты настоящий медведь?")=="dialogue_turn"
        assert " ".join(render.texts[start:])==reply
        data=facts(requests[0]["messages"][0]["content"])
        assert data["persona"]["real_person_or_bear"] is False
        assert data["persona"]["camera"] is False and data["persona"]["external_contact"] is False
        assert "PHONE_QUESTION_DATA=" in requests[0]["messages"][0]["content"]
    finally:await h.close()


@pytest.mark.asyncio
async def test_mixed_device_question_and_real_urgent_disclosure_remain_local_safety(monkeypatch,tmp_path):
    h,_=await setup(monkeypatch,tmp_path,"4-5",warmup=False)
    requests=wire(monkeypatch,lambda _:statement("Давай поговорим о кнопках."))
    try:
        await h.key(6);await h.done();h.clock+=1
        assert await hear(h,"Что за кнопки? Мне трудно дышать.")=="urgent_safety"
        assert not requests and h.state.mode=="safety_stop"
    finally:await h.close()
