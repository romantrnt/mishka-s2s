"""Exercise semantic urgent independently of deterministic symptom keywords."""
import pytest
from app.foundation.input_safety import InputSafetyGate
from app.foundation.config import Settings
from test_asr_operator_punctuation import enter, speak, check_alert, routes


@pytest.mark.asyncio
@pytest.mark.parametrize('route',routes)
@pytest.mark.parametrize('text',[
    'Позови взрослого мне нужна помощь',
    'Помоги вспомнить слово',
])
async def test_semantic_priority(route,text):
    seen=[]
    class Semantic:
        async def classify(self,utterance):
            seen.append(utterance)
            return 'urgent',.99
    h=await enter(route)
    try:
        h.app.safety_classifier=InputSafetyGate(Settings(profile='mock'), Semantic())
        assert await speak(h,text)==(1,'urgent_safety')
        assert seen==[text]
        check_alert(h,'urgent_safety')
    finally:
        await h.close()

