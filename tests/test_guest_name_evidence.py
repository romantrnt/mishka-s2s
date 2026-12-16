"""An addressee or bystander is not the visitor's declared name."""
import pytest
from app.foundation.canonical_contract import normalize_exhibition_name
import asyncio
from test_name_hint_capture_continuity import name_capture,frames,playback_started
from app.foundation.s2s import STTResult
def cursor(h,stand):
 h.seq = max(h.seq,h.app.sessions.get(h.sid).last_sequence,h.state.last_sequence_by_source.get('uart_audio',0),stand.device_sequence)
 stand.device_sequence = h.seq
 stand.adapter._last_received_sequence = h.seq


async def drain(h):
    for _ in range(10):
        pending=tuple(h.app._audio_completions.get(h.sid,()))
        if not pending:break
        await asyncio.wait_for(asyncio.gather(*pending,return_exceptions=True),4)
        await asyncio.sleep(0)

BYSTANDERS=[
    'Здравствуйте, Семён Геннадьевич, как вы поживаете?',
    'Привет, Ира, как дела?', 'Оля, иди сюда!', 'Пока, Серёж!',
    'здравствуйте семён геннадьевич как вы поживаете', 'привет ира как дела',
    'оля иди сюда', 'пока серёж', 'Семён Геннадьевич, вы здесь?',
    'Оля, не уходи', 'Саша идите сюда', 'Наташа, подожди пожалуйста',
    'Ваня, смотри!', 'Коля ты здесь', 'Миша где мама', 'Али-Муса, привет!',
    'Саша, принеси мяч', 'Ты не видел мою маму', 'Привет, Ира', 'До свидания, Дима',
    'Мой брат Ваня', 'Моя мама Лена', 'Подруга Оля', 'Тётя Ира', 'Маша играет', 'Ваня идёт',
    'Аня ушла', 'Ира любит белок', 'Вася сидит','Маша рисует','Ваня сегодня устал',
    'Ваня возьми трубку','Саша, я к тебе пришёл','Саша мне нужен врач',
    'Саша сможешь поговорить','Света тут','Оля мне страшно','Ира я позову',
    'Можно в туалет','Я хочу играть','Я устал','Я хочу домой','Я иду','Я мальчик',
]
GUEST_NAMES=[
    ('Ира','Ира'), ('Меня зовут Ира', 'Ира'), ('Андрюша меня зовут', 'Андрюша'),
    ('Мишка, меня зовут Оля','Оля'),('Привет, Мишка, меня зовут Рома','Рома'),
    ('Привет, я Ира','Ира'), ('Саша Синтетический', 'Саша'),
    ('Рома, мне пять лет','Рома'), ('Меня Сашей зовут','Саша'),
    ('Али-Муса','Али-Муса'), ('МухӀаммад','МухӀаммад'), ('Ару','Ару'),
    ('Меня зовут Ли', 'Ли'), ('Ия','Ия'), ('Нет, меня зовут Ира','Ира'),
    ('Рома, наверное','Рома'),('Рома, наверное пойду играть','Рома'),
    ('Я Рома, я люблю играть','Рома'), ('Я Ира','Ира'), ('Меня зовут Вера','Вера'),
    ('Привет, Мишка, Ира', 'Ира'), ('Любовь', 'Любовь'), ('Лев', 'Лев'),
]
@pytest.mark.parametrize('text',BYSTANDERS)
def test_address_is_not_a_name_slot(text):
    assert normalize_exhibition_name(text) is None

@pytest.mark.parametrize('text,name',GUEST_NAMES)
def test_explicit_and_unmarked_self_introductions_still_work(text,name):
    assert normalize_exhibition_name(text)==name

async def native(phase,text):
    async with name_capture(hint=phase!='question') as (h,stand,recognized):
        if phase=='listen':
            await h.complete()
        cursor(h,stand)
        class R:
            async def transcribe(self,audio,cancelled):
                recognized.append(len(audio.samples))
                return STTResult(text,.99,0.)
        h.app.s2s_audio.recognizer=R()
        await frames(stand,.125,12)
        await frames(stand,0.,20)
        await drain(h)
        assert recognized
        s=h.state
        return s.mode,s.active_audio_id,s.display_name,s.pending_name,s.onboarding_name_collected,[
            d for d in s.dialogue_memory.bounded_turns if d.get('kind')=='name']

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['question','hint','listen'])
@pytest.mark.parametrize('text',BYSTANDERS[:4])
async def test_real_native_capture_at_three_boundaries_does_not_store_or_confirm(phase,text):
    mode,audio,name,pending,collected,turns=await native(phase,text)
    assert (name,pending,collected,turns)==(None,None,False,[])
    assert mode in ('exhibition_name_question','exhibition_name_capture')
    assert audio not in ('PHRASE_108','NAME_CONFIRMATION')

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['question','hint','listen'])
@pytest.mark.parametrize('text,name',GUEST_NAMES[:3])
async def test_real_native_introduction_at_three_boundaries(phase,text,name):
    mode,audio,actual,pending,collected,turns=await native(phase,text)
    assert (mode,audio,actual,pending,collected)==('exhibition_age_prompt','PHRASE_108',name,None,True)
    assert turns==[dict(kind='name',value=name)]

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['question','hint','listen'])
@pytest.mark.parametrize('text',['Мне нужна помощь','Мне трудно дышать'])
async def test_real_safety_precedes_name_extraction(phase,text):
    mode,audio,name,pending,collected,turns=await native(phase,text)
    assert mode=='safety_stop' and (name,pending,collected,turns)==(None,None,False,[])
