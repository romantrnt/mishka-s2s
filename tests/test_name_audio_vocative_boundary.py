import asyncio,json,tempfile,wave,struct,sys
from pathlib import Path
from app.foundation.name_audio import VisitNameTTSProvider,NameAudioRegistry,render_phrase_with_name
from app.foundation.s2s import AudioChunk
class TTS:
 provider_name='shtorm_ru'
 def __init__(self): self.calls=[]
 async def synthesize(self,text,token,cancelled):
  self.calls.append(('direct',text));return AudioChunk((.1,)*480,24000,token)
 async def synthesize_stream_chunk(self,text,token,cancelled,*,first_chunk):
  self.calls.append(('prestream',text));return AudioChunk((.1,)*480,24000,token)
 async def synthesize_audio_stream(self,text,token,cancelled,*,first_chunk):
  self.calls.append(('native',text));yield AudioChunk((.1,)*480,24000,token)
async def exercise():
 with tempfile.TemporaryDirectory() as d:
  p=Path(d)
  with wave.open(str(p/'synthetic.wav'),'wb') as f:
   f.setnchannels(1);f.setsampwidth(2);f.setframerate(24000)
   f.writeframes(struct.pack('<'+'h'*3000,*([8000]*3000)))
  (p/'names.json').write_text(json.dumps({'entries':[{'key':x,'file':'synthetic.wav','tier':'nominative','source':'synthetic'} for x in ('Лев','Лилия','Полина','Али-Муса','Анна Мария')]}))
  reg=NameAudioRegistry(p/'names.json')
  for key,name,text in [('lion_initial','Лев','Лев живёт в саванне'),('lion_inner','Лев','В саванне живёт лев'),('lily','Лилия','Лилия растёт у пруда'),('greeting','Полина','Привет, Полина!'),('address','Лев','Лев, хочешь узнать о саванне?'),('standalone','Лев','Лев!'),('hyphen','Али-Муса','Привет, Али‑Муса!'),('multitoken','Анна Мария','Привет, Анна Мария!'),('multitoken_subject','Анна Мария','Анна Мария рисует.'),('greeting_lower','Полина','Привет, полина!'),('colon_left','Полина','Привет: Полина!'),('colon_right','Полина','Полина: начнём?')]:
   flags=[]
   for phase in ('direct','prestream','native'):
    calls=TTS(); signals=[]; a=VisitNameTTSProvider(calls,name,reg,observe=signals.append)
    if phase=='direct': frames=[await a.synthesize(text,1,lambda:False)]
    elif phase=='prestream': frames=[await a.synthesize_stream_chunk(text,1,lambda:False)]
    else: frames=[x async for x in a.synthesize_audio_stream(text,1,lambda:False)]
    assert frames and all(x and x.token==1 for x in frames)
    flags.append((phase,bool(signals),bool(any(s==text for _,s in calls.calls)),sum(len(x.samples) for x in frames)))
   spliced=key in {'greeting','address','standalone','hyphen','multitoken','greeting_lower'}
   assert len(flags)==3 and all(splice==spliced for _,splice,_,_ in flags), (key,flags)
   if not spliced:
    assert all(length==480 for _,_,_,length in flags)
    assert calls.calls==[('native',a._prepare(text))]
  audio,kind=await render_phrase_with_name('Привет, {name}!','Полина',synthesize_fn=lambda text:TTS().synthesize(text,1,lambda:False),registry=reg)
  assert audio and kind=='recorded_name_spliced'
  colon,kind=await render_phrase_with_name('Привет: {name}!','Полина',synthesize_fn=lambda text:TTS().synthesize(text,1,lambda:False),registry=reg)
  assert colon and kind=='recorded_name_spliced'
def test_name_audio_routes():
 asyncio.run(exercise())
