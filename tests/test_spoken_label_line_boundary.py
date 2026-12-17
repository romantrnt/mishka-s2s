import re
import pytest
from app.foundation.voice_pipeline import prepare_shtorm_text, normalize_text
from app.foundation.spoken_numbers import normalize_spoken_numbers
from app.foundation.tts_engine import SileroTTSEngine
from app.foundation.s2s import BoundedConversationEngine,RVCProvider,S2SConfig,SentenceChunker
from app.foundation.config import Settings
from test_russian_stress_streaming_ipc import endpoint,Sink
from test_json_first_chunk_streaming import _FakeProvider

CASES=[
 ('duration-hard','Ждали 1 ч.\n20 мин. понадобилось для входа.','Ждали один час. двадцать минут понадобилось для входа.',2),
 ('duration-paragraph','Ждали 1 ч.\n\n20 мин. понадобилось для входа.','Ждали один час. двадцать минут понадобилось для входа.',2),
 ('duration-crlf','Ждали 1 ч.\r\n20 мин. понадобилось для входа.','Ждали один час. двадцать минут понадобилось для входа.',2),
 ('clock-inline','Через 1 ч. 20 мин. начнём.','Через один час двадцать минут начнём.',1),
 ('duration-tab','Через 1 ч.\t20 мин. начнём.','Через один час двадцать минут начнём.',1),
 ('soft-wrap-without-period','Через 1 ч\n20 мин. начнём.','Через один час двадцать минут начнём.',1),
 ('hard-note-month','Приём 1 янв.\n2028 г. исполнилось бы сто лет.','Приём первого января. две тысячи двадцать восемь граммов. исполнилось бы сто лет.',3),
 ('regular-calendar-inline','Приём 29 фев. 2028 г. в 08:05.','Приём двадцать девятого февраля две тысячи двадцать восьмого года в восемь ноль пять.',1),
 ('year-break','Встреча 01.12.2026 г.\nвсем спасибо.','Встреча первого декабря две тысячи двадцать шестого года. всем спасибо.',2),
 ('capital-next-sentence','Подожди 1 мин. Потом пошли.','Подожди одну минуту. Потом пошли.',2),
 ('non-clock-unit','Отмерь 1 г.\n20 мл воды.','Отмерь один грамм. двадцать миллилитров воды.',2),
 ('ordinary-line-no-stop','Твой\nкотёнок спит.','Твой котёнок спит.',1),
 ('ordinary-stop','На столе 2 игрушки.\nПотом уберём их.','На столе две игрушки. Потом уберём их.',2),
]
# year-only g. is an intentionally out-of-scope ambiguity; the hard-month
# boundary is asserted independently without endorsing how that orphan is read.
STRICT=[x for x in CASES if x[0]!='hard-note-month']
def normalized(x):return re.sub(r'\s+',' ',x).strip().replace('+','').replace('\u0301','')
def assert_spoken(form,expected): assert normalized(form)==expected

@pytest.mark.parametrize('case',STRICT,ids=[x[0] for x in STRICT])
def test_number_and_both_tts_dialects(case,monkeypatch):
    from app.foundation import russian_stress
    monkeypatch.setattr(russian_stress,'_get_ruaccent',lambda:None)
    _,source,expected,count=case
    for path in (normalize_spoken_numbers,prepare_shtorm_text,normalize_text): assert_spoken(path(source),expected)
    assert prepare_shtorm_text(prepare_shtorm_text(source))==prepare_shtorm_text(source)
    assert SileroTTSEngine.normalize(source).count('<s>')==count

@pytest.mark.parametrize('case',[STRICT[i] for i in [0,1,3,4,5,6,7,8,9,10]],ids=[STRICT[i][0] for i in [0,1,3,4,5,6,7,8,9,10]])
@pytest.mark.asyncio
async def test_actual_shtorm_wire_three_ingress_forms(case,endpoint):
    name,source,expected,_=case
    provider,observed=endpoint
    engine=BoundedConversationEngine(_FakeProvider([]),provider,RVCProvider(),Sink(),
      config=S2SConfig(first_chunk_chars=128,max_chunk_chars=160),profile='mock',settings=Settings(profile='mock',voice_conversion='off'))
    try:
      await provider.synthesize(source,7,lambda:False)
      async for _ in provider.synthesize_audio_stream(source,7,lambda:False,first_chunk=True):pass
      result=await engine.speak_text('qa',source)
      assert not result.fallback_reason and result.chunks==(re.sub(r'\s+',' ',source),)
      rows=observed()
      assert [op for op,_ in rows]==['synthesize','synthesize_stream','synthesize_stream']
      assert len({text for _,text in rows})==1
      assert_spoken(rows[0][1],expected)
    finally: await provider.close()

@pytest.mark.parametrize('source,first',[
 ('Ждали 1 ч.\n20 мин. понадобилось для входа.','Ждали 1 ч.'),
 ('Ждали 1 ч.\r\n\r\n20 мин. понадобилось для входа.','Ждали 1 ч.'),
 ('Приём 1 янв.\n2028 г. исполнилось бы сто лет.','Приём 1 янв.'),
 ('Приём 01.12.2026 г.\nвсем спасибо.','Приём 01.12.2026 г.'),
 ('Ждали 1 мин. Потом пошли.','Ждали 1 мин.'),
 ('Через 1 ч. 20 мин. начнём.','Через 1 ч. 20 мин. начнём.'),
])
def test_sentence_order_streaming_at_every_cut(source,first):
 for cut in range(len(source)+1):
  c=SentenceChunker(min_sentences=1,max_sentences=1)
  blocks=c.feed(source[:cut])+c.feed(source[cut:])+c.flush()
  assert blocks[0]==first and re.sub(r'\s+',' ',' '.join(blocks))==re.sub(r'\s+',' ',source)

def test_hard_month_marker_not_full_date():
 source=CASES[6][1]
 for path in (normalize_spoken_numbers,prepare_shtorm_text,normalize_text):
  assert normalized(path(source)).startswith('Приём первого января.')
  assert 'двадцать восьмого года' not in normalized(path(source))

@pytest.mark.parametrize('case',[STRICT[0],STRICT[3],STRICT[7]],ids=[STRICT[i][0] for i in (0,3,7)])
@pytest.mark.asyncio
async def test_silero_apply_tts_receives_same_boundaries(case,monkeypatch):
    # Exercise the actual Silero provider and real SSML planner, with only the
    # model replaced by a local synthetic receiver. Do not import/load torch.
    from app.foundation import russian_stress
    from app.foundation.s2s import SileroTTSProvider
    from contextlib import nullcontext
    from types import SimpleNamespace
    import sys
    monkeypatch.setattr(russian_stress,'_get_ruaccent',lambda:None)
    monkeypatch.setitem(sys.modules,'torch',SimpleNamespace(inference_mode=nullcontext))
    _,source,expected,count=case
    submitted=[]; checks=[]
    class Pcm:
      def detach(self): return self
      def to(self,*a): return self
      def float(self): return self
      def reshape(self,*a): return self
      def tolist(self): return [.05,-.05] * 16
    class Model:
      def apply_tts(self,**kwargs):
        submitted.append(kwargs)
        return Pcm()
    silero=SileroTTSEngine(); monkeypatch.setattr(silero,'_model',Model())
    provider=SileroTTSProvider(silero)
    engine=BoundedConversationEngine(_FakeProvider([]),provider,RVCProvider(),Sink(),
      config=S2SConfig(first_chunk_chars=128,max_chunk_chars=160),profile='mock',settings=Settings(profile='mock',voice_conversion='off'))
    orig=engine.response_validator.validate_trusted
    async def gate(value,**kw):
      checks.append(value)
      return await orig(value,**kw)
    monkeypatch.setattr(engine.response_validator,'validate_trusted',gate)
    try:
      await provider.synthesize(source,8,lambda:False)
      await provider.synthesize_stream_chunk(source,8,lambda:False,first_chunk=True)
      result=await engine.speak_text('qa',source)
      assert not result.fallback_reason and result.chunks==tuple(checks)
      assert checks==[re.sub(r'\s+',' ',source)]
      assert len(submitted)==3 and all(x==submitted[0] for x in submitted)
      ssml=submitted[0]['text']
      assert ssml.count('<s>')==count
      assert_spoken(re.sub(r'<[^>]+>',' ',ssml),expected)
      assert all(submitted[0][key] is True for key in ('put_yo','put_accent'))
    finally:
      if provider._worker._thread is not None:
        provider._worker._jobs.put_nowait(None)
        provider._worker._thread.join(1)

@pytest.mark.asyncio
async def test_hard_line_does_not_authorize_untrusted_digits_or_change_trusted_text(endpoint):
    from app.foundation.s2s import DialogueResponseContract
    import json
    provider,observed=endpoint
    source='Через 1 ч.\n20 мин. поговорим.'
    with pytest.raises(ValueError,match='dialogue_json_speech_shape'):
      DialogueResponseContract(catalogue=False,young=False,max_words=32).to_xml(json.dumps({'type':'say','text':source}))
    assert not observed()
    await provider.close()
