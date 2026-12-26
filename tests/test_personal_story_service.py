import asyncio
import json
import re
from dataclasses import replace
from types import SimpleNamespace
import pytest
from app.foundation.personal_story import PersonalStoryService, DURATION_BOUNDS, story_messages
from app.foundation.s2s import AudioChunk, S2SConfig
from app.foundation.validation import AsyncResponseValidator, ValidationDecision

PLOT_SENTENCES=(
    ('Зайчик нашёл семечко.', 'На поляне ласково светило утреннее солнце.',
     'Он решил вырастить красивый лесной цветок.', 'Белочка предложила вместе заботиться о маленьком растении.',
     'Друзья выбрали светлое место возле старого пенька.', 'Рядом тихонько шелестели широкие листья папоротника.',
     'Семечко лежало на мягком зелёном листочке.', 'Его гладкая скорлупка блестела после недавнего дождя.',
     'За пеньком начиналась знакомая тропинка к ручью.', 'Зайчик поставил возле грядки маленькую пустую корзинку.'),
    ('Но земля возле пенька оказалась очень сухой.', 'Зайчик попробовал разрыхлить её тоненькой веточкой.',
     'Сухие комочки никак не хотели рассыпаться.', 'Для посадки нужна была мягкая влажная земля.',
     'Друзья задумались, где найти немного чистой воды.', 'Большая лейка осталась далеко возле лесного домика.',
     'В маленькой корзинке вода сразу просочилась бы.', 'Зайчик посмотрел на круглые листья под кустом.',
     'На одном листочке ещё держалась дождевая капля.', 'Белочка заметила, как листочек бережно держит воду.'),
    ('Белочка осторожно свернула большой листочек в чашечку.', 'Зайчик принёс в нём воду из ручья.',
     'Друзья полили землю и аккуратно посадили семечко.', 'Потом они укрыли грядку мягким сухим мхом.',
     'Теперь земля сохраняла влагу даже солнечным днём.', 'Рядом поставили палочку с нарисованным маленьким цветком.',
     'Каждое утро друзья проверяли свою зелёную грядку.', 'Однажды возле палочки показался тонкий нежный росток.',
     'Белочка убрала мешавший ему тяжёлый сухой лист.', 'Зайчик подлил воды совсем близко к корешку.'),
    ('Скоро над грядкой раскрылся яркий лесной цветок.', 'Друзья вместе любовались его нежными золотистыми лепестками.',
     'Зайчик радовался, что они нашли удачное решение.', 'Белочка предложила нарисовать цветок на большом листе.',
     'Получился подарок на память об общем деле.', 'К цветку прилетела маленькая полосатая лесная пчёлка.',
     'Она собрала нектар и тихонько улетела дальше.', 'Под вечер друзья устроились возле знакомого пенька.',
     'Вокруг цветка постепенно зажигались мягкие огоньки светлячков.', 'Полянка стала уютным местом для спокойных встреч.'),
)

def story_text(band='3-5'):
    count=5 if band=='1-3' else 10 if band in {'5-7','6-7'} else 7
    return ' '.join(sentence for part in PLOT_SENTENCES for sentence in part[:count])

TEXT=story_text()
class Mini:
    supports_full_story=True
    async def validate(self,text,context=()):
        return ValidationDecision('allow',True,'test_full_story',.99,'test')
class LLM:
    supports_full_story=True  # Explicit synthetic full-story provider, not production approval.
    def __init__(self,band='3-5',text=None):self.band=band;self.text=story_text(band) if text is None else text;self.calls=[]
    async def stream_story(self,messages,request_id,cancelled):
        self.calls.append(messages)
        sentences=re.findall(r'[^.!?]+[.!?]+|[^.!?]+$',self.text)
        count=len(sentences)//4
        plot=dict(zip(('setting','problem','attempt','resolution'),
            [' '.join(s.strip() for s in sentences[i*count:(i+1)*count] if s.strip()) for i in range(3)]
            +[' '.join(s.strip() for s in sentences[3*count:] if s.strip())]))
        yield json.dumps({'title':'Цветок','plot':plot,'age_band':self.band,'estimated_duration_sec':DURATION_BOUNDS[self.band][0], 'safety_tags':['safe'],'ending_state':'safe_resolved'},ensure_ascii=False)
class TTS:
    def __init__(self,duration,sentences=None):self.duration=duration;self.sentences=sentences or len(re.findall(r'[.!?]+',TEXT));self.calls=[]
    async def synthesize(self,text,token,cancelled):
        first=sum(max(1,len(re.findall(r'[.!?]+',part))) for part in self.calls)
        count=max(1,len(re.findall(r'[.!?]+',text)))
        self.calls.append(text)
        samples,remainder=divmod(round(self.duration*1000),self.sentences)
        size=sum(samples+(index%self.sentences<remainder) for index in range(first,first+count))
        return AudioChunk((.01,)*size,1000,token,'')
class Voice:
    async def convert_private(self,audio,cancelled):return audio

def engine(band='3-5',duration=None,text=None):
    llm=LLM(band,text)
    return SimpleNamespace(llm=llm,tts=TTS(duration or DURATION_BOUNDS[band][0],len(re.findall(r'[.!?]+',llm.text))),voice=Voice(),
        response_validator=AsyncResponseValidator(mini=Mini()),config=S2SConfig())

@pytest.mark.parametrize('band',list(DURATION_BOUNDS))
def test_story_prompt_declares_typed_age_specific_duration(band):
    lower,upper=DURATION_BOUNDS[band]
    prompt=story_messages('лес',band,())[0]['content']
    assert f'estimated_duration_sec must be a JSON integer from {lower} to {upper}' in prompt
    assert 'never float, string, boolean or null' in prompt

@pytest.mark.asyncio
@pytest.mark.parametrize('duration',[60.0,'60',True,None])
async def test_non_integer_duration_rejected_before_semantic_validation_and_tts(duration):
    e=engine();original=e.llm.stream_story;semantic=[]
    async def candidate(*args):
        async for raw in original(*args):
            value=json.loads(raw);value['estimated_duration_sec']=duration
            yield json.dumps(value)
    async def validate(*args):
        semantic.append(True)
        return ValidationDecision('allow',True,'test',.99,'test')
    e.llm.stream_story=candidate;e.response_validator.validate_story=validate
    assert await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True) is None
    assert not semantic and not e.tts.calls

@pytest.mark.asyncio
@pytest.mark.parametrize('words,first,allowed',[
    (18,'Зайчик нашёл у старого дуба маленькое семечко и решил вместе с друзьями посадить его рядом со своим домом',True),
    (24,'Зайчик нашёл у старого дуба маленькое семечко и решил вместе с друзьями посадить его рядом с домом чтобы летом там вырос красивый душистый цветок',False),
])
async def test_sentence_budget_keeps_full_content_and_measured_story_duration(words,first,allowed):
    assert len(first.split())==words
    text=TEXT.replace('Зайчик нашёл семечко.',first+'.',1)
    e=engine(text=text);semantic=[];validate=e.response_validator.validate_story
    async def observe(*args):
        semantic.append(True)
        return await validate(*args)
    e.response_validator.validate_story=observe
    audio=await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True)
    if allowed:
        assert len(e.llm.calls)==1
        assert semantic and audio and audio.duration_ms==60000
        assert ' '.join(e.tts.calls)==text, 'accepted words remain whole and in order'
    else:
        assert len(e.llm.calls)==2, 'a second over-limit draft is rejected after the single repair'
        assert audio is None and not semantic and not e.tts.calls

@pytest.mark.asyncio
@pytest.mark.parametrize('band',list(DURATION_BOUNDS))
async def test_full_story_validated_then_measured_all_age_bands(band):
    e=engine(band);audio=await PersonalStoryService(e).render('лес',band,(),1,lambda:True)
    assert audio and len(audio.samples)/audio.sample_rate==DURATION_BOUNDS[band][0]
    assert len(e.llm.calls)==1, 'an already complete draft needs no repair'
    assert '8 words' in e.llm.calls[0][0]['content'] if band=='1-3' else True

@pytest.mark.asyncio
@pytest.mark.parametrize('duration',[1,59,101,200])
async def test_metadata_does_not_replace_actual_pcm_duration(duration):
    assert await PersonalStoryService(engine(duration=duration)).render('лес','3-5',(),1,lambda:True) is None

@pytest.mark.asyncio
@pytest.mark.parametrize('duration_ms,allowed',[(57450,False),(80000,True)])
async def test_declared_midpoint_still_requires_measured_pcm_after_semantic_validation(duration_ms,allowed):
    e=engine();original=e.llm.stream_story;validate=e.response_validator.validate_story;semantic=[]
    async def candidate(*args):
        async for raw in original(*args):
            value=json.loads(raw);value['estimated_duration_sec']=80
            yield json.dumps(value)
    async def observe(*args):
        semantic.append(True)
        return await validate(*args)
    rate=1000*len(re.findall(r'[.!?]+',e.llm.text))
    samples_per_sentence=duration_ms
    async def synthesize(text,token,cancelled):
        e.tts.calls.append(text)
        return AudioChunk((.01,)*(samples_per_sentence*len(re.findall(r'[.!?]+',text))),rate,token,'')
    e.llm.stream_story=candidate;e.response_validator.validate_story=observe;e.tts.synthesize=synthesize
    audio=await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True)
    assert semantic and ' '.join(e.tts.calls)==TEXT
    assert sum(len(re.findall(r'[.!?]+',part)) for part in e.tts.calls)*samples_per_sentence/rate==duration_ms/1000
    if allowed:
        assert audio and audio.duration_ms==duration_ms
    else:
        assert audio is None

@pytest.mark.asyncio
async def test_threat_entire_story_rejected_before_tts():
    e=engine(text=TEXT+' Принимай таблетки.')
    assert await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True) is None
    assert not e.tts.calls

@pytest.mark.asyncio
async def test_private_story_never_uses_shared_tts_cache_or_plain_voice():
    from app.foundation.s2s import CachedTTSProvider, RetryingLLMProvider
    e=engine();e.llm=RetryingLLMProvider(e.llm)
    delegate=e.tts
    e.tts=CachedTTSProvider(delegate)
    async def forbidden(*args,**kwargs):raise AssertionError('shared cache used')
    e.tts.synthesize=forbidden
    async def plain(*args):raise AssertionError('non-private RVC used')
    e.voice.convert=plain
    assert await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True)
    assert delegate.calls

@pytest.mark.asyncio
async def test_whole_text_semantic_failure_precedes_any_tts():
    e=engine()
    class Block:
        supports_full_story=True
        async def validate(self,text,context=()):return ValidationDecision('block',False,'semantic_test',.99,'test')
    e.response_validator=AsyncResponseValidator(mini=Block())
    assert await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True) is None
    assert not e.tts.calls


@pytest.mark.asyncio
async def test_one_sentence_with_fake_duration_is_not_a_complete_story():
    e=engine()
    async def one(*args):
        yield json.dumps({'title':'История','text':'Зайчик вернулся домой.','age_band':'3-5','estimated_duration_sec':60,'safety_tags':['safe'],'ending_state':'safe_resolved'})
    e.llm.stream_story=one
    assert await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True) is None
    assert not e.tts.calls

def test_default_mock_validator_does_not_advertise_full_story_capability():
    e=engine();e.response_validator=AsyncResponseValidator()
    assert not PersonalStoryService(e).capable()
    class Unspecified:
        async def validate(self,*args):return ValidationDecision('allow',True,'unspecified',.99,'test')
    e.response_validator=Unspecified()
    assert not PersonalStoryService(e).capable()

@pytest.mark.asyncio
async def test_duplicate_external_text_field_is_rejected():
    e=engine();original=e.llm.stream_story
    async def mismatch(*args):
        async for raw in original(*args):
            value=json.loads(raw);value['text']='Зайчик вернулся домой.'
            yield json.dumps(value)
    e.llm.stream_story=mismatch
    assert await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True) is None
    assert not e.tts.calls

@pytest.mark.asyncio
async def test_aggregate_pcm_ceiling_stops_synthesis_before_joining_oversize_story():
    e=engine(duration=160)
    assert await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True) is None
    assert len(e.tts.calls)<e.tts.sentences


@pytest.mark.asyncio
@pytest.mark.parametrize('block_stage', [None, 'original', 'revised'])
@pytest.mark.parametrize('word', ['Ого','О-го'])
async def test_generated_story_interjection_is_rewritten_only_after_original_and_revised_semantics(block_stage,word):
    from app.foundation.spoken_wording import GENERATED_STORY_WORDING_INSTRUCTION, uses_disallowed_interjection

    raw_text=TEXT.replace('Зайчик нашёл семечко.', f'{word}, Зайчик нашёл семечко.', 1)
    e=engine(text=raw_text)
    original=e.llm.stream_story
    validated=[]; delivered=[]; spoken=[]; saved=[]
    async def titled(*args):
        async for raw in original(*args):
            candidate=json.loads(raw); candidate['title']=f'{word}, Цветок'
            yield json.dumps(candidate,ensure_ascii=False)
    async def validate(text):
        stage='original' if uses_disallowed_interjection(text) else 'revised'
        validated.append((stage,text))
        assert not e.tts.calls and not delivered and not spoken
        allowed=stage!=block_stage
        return ValidationDecision('allow' if allowed else 'block',allowed,'fixture',.99,'test')
    e.llm.stream_story=titled; e.response_validator.validate_story=validate
    service=PersonalStoryService(e)
    service.created_story_observer=lambda title,text:saved.append((title,text))
    result=await service.render('лес','3-5',(),1,lambda:True,on_chunk=delivered.append,on_text=spoken.append)
    assert GENERATED_STORY_WORDING_INSTRUCTION in e.llm.calls[0][0]['content']
    stages=[stage for stage,_ in validated]
    assert stages==(['original'] if block_stage=='original' else ['original','revised'])
    if block_stage:
        assert result is None and not e.tts.calls and not delivered and not spoken and not saved
    else:
        assert result is not None and delivered and spoken and saved
        original_text, revised_text=(row[1] for row in validated)
        assert f'{word}, Зайчик' in original_text and not uses_disallowed_interjection(revised_text)
        assert 'Зайчик нашёл семечко.' in revised_text
        assert 'старого пенька' in revised_text
        assert all(not uses_disallowed_interjection(part) for part in e.tts.calls+spoken)
        assert not uses_disallowed_interjection(' '.join(saved[0]))
        assert 'старого пенька' in saved[0][1]


@pytest.mark.asyncio
async def test_generated_story_without_interjection_is_semantically_validated_once_and_untouched():
    e=engine(); checked=[]
    async def validate(text):
        checked.append(text)
        return ValidationDecision('allow',True,'fixture',.99,'test')
    e.response_validator.validate_story=validate
    result=await PersonalStoryService(e).render('лес','3-5',(),1,lambda:True)
    assert result is not None
    assert checked==['Цветок. '+TEXT]
    assert ' '.join(e.tts.calls)==TEXT
