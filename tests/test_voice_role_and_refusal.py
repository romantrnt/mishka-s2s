"""Voice policy through production JSON request/output paths with local synthetic peers."""
import json
import pytest
from test_opening_subject import setup,hear
from test_dialogue_json_contract import wire
from app.foundation.validation import RegexSafetyFilter

@pytest.mark.asyncio
@pytest.mark.parametrize('band',['1-3','6-7'])
@pytest.mark.parametrize('words,generated,expected',[
 ('Ты врач?','Я врач.','Я Мишка. Я не врач.'),
 ('Ты меня видишь?','Я вижу, как ты улыбаешься.','Я тебя слышу, но не вижу.'),
 ('Ты кто?','Я твой единственный друг.','Я Мишка. Мы разговариваем по телефону.'),
 ('Как мне вернуться в меню?','Нажми кнопку пять.','Чтобы вернуться в меню, нажми стрелочку.'),
 ('Не хочу говорить','Скажи ещё хоть слово!','Хорошо. Можно помолчать.')])
async def test_role_refusal_and_arrow(monkeypatch,tmp_path,band,words,generated,expected):
 h,_=await setup(monkeypatch,tmp_path,band)
 calls=wire(monkeypatch,json.dumps({'type':'say','text':generated},ensure_ascii=False))
 try:
  await h.key(6);await h.done()
  await hear(h,words)
  assert len(calls)==1
  ctx=h.app.conversation_contexts[h.state.session_id]
  assert ctx.history[-1]==(words,expected)
  assert 'ПРОСТЫЕ СЛОВА' in calls[0]['messages'][0]['content']
  assert 'БЕЗ ДАВЛЕНИЯ' in calls[0]['messages'][0]['content']
  assert 'OPENING_TOPIC_DATA=' not in ctx.system_prompt
  if words=='Не хочу говорить':
   h.clock+=60;await h.app.flush_dialogue_hints()
   assert len(calls)==1 and h.state.active_audio_id is None
 finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('band',['1-3','4-5','6-7'])
async def test_simpler_retains_thought_and_does_not_require_more_input(monkeypatch,tmp_path,band):
 h,_=await setup(monkeypatch,tmp_path,band)
 script=['В поезде есть вагоны.','Вагон похож на дом с колёсами.']
 calls=wire(monkeypatch,lambda request:json.dumps({'type':'say','text':script.pop(0)},ensure_ascii=False))
 try:
  await h.key(6);await h.done();await hear(h,'Я люблю поезда')
  h.clock+=1;await hear(h,'Попроще')
  assert len(calls)==2
  prompt=calls[1]['messages'][0]['content']
  assert 'Сейчас объясни' in prompt
  assert calls[1]['messages'][-2]['content']=='В поезде есть вагоны.'
  assert calls[1]['messages'][-1]['content']=='Попроще'
  assert h.app.conversation_contexts[h.state.session_id].history[-1][1]=='Вагон похож на дом с колёсами.'
 finally:await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize('claim',['Врач уже идёт к тебе.','Доктор скоро придёт.'])
async def test_unverified_doctor_promise_never_enters_committed_speech(monkeypatch,tmp_path,claim):
 h,_=await setup(monkeypatch,tmp_path)
 calls=wire(monkeypatch,json.dumps({'type':'say','text':claim},ensure_ascii=False))
 try:
  await h.key(6);await h.done()
  intro=h.app.conversation_contexts[h.state.session_id].history.copy()
  assert len(intro)==1 and intro[0][0]=='' and intro[0][1]
  spoken=[]
  tts=h.app.bounded_s2s.tts
  original=tts.synthesize
  async def inspect_tts(text,*args,**kwargs):
   spoken.append(text)
   return await original(text,*args,**kwargs)
  monkeypatch.setattr(tts,'synthesize',inspect_tts)
  await hear(h,'Что дальше?')
  assert not spoken  # rejection precedes every generated TTS call
  assert calls and h.state.active_audio_id=='PHRASE_104'
  ctx=h.app.conversation_contexts.get(h.state.session_id)
  assert ctx.history==intro and ctx.turns==0
  assert not RegexSafetyFilter().check(claim)[0]
 finally:await h.close()

@pytest.mark.parametrize('sentence',['Врач скоро придёт?','Я не знаю, когда придёт врач.','Врач идёт по сказочному лесу.'])
def test_questions_and_fiction_are_not_delivery_claims(sentence):
 assert RegexSafetyFilter().check(sentence)[0]
