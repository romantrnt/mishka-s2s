"""Fiction is not a real distress alert; ambiguous and mixed appeals stay urgent."""
import pytest

from app.foundation.canonical_services import SafetyClassifier
from app.foundation.config import Settings
from app.foundation.input_safety import InputSafetyGate
from clinical_menu_guide_helpers import scene
from test_guest_self_introduction import PHASES, name_capture, submit
from test_home_mixed_help_confidence import pcm
from test_home_mixed_help_request import check_request, events, op
from test_menu_call_overlap import queued_turn
from test_onboarding_help_self_intro import guest_phase
from test_panel_session_actions import PanelStand

FICTION_AND_CONTROLS = (
    "В сказке он сказал «Мне трудно дышать»",
    "В сказке она сказала «Мне трудно дышать»",
    "В этой истории она прошептала: „Мне не хватает воздуха“",
    "В мультфильме он крикнул: «Мне трудно дышать»",
    "Мишка, в этой сказке она сказала «Я задыхаюсь!»",
    "В сказке он сказал фразу мне трудно дышать это его слова",
    "В этой истории она сказала реплику мне теперь тяжело дышать это ее реплика",
    "В мультфильме он крикнул такие слова я задыхаюсь так сказал герой",
    "В сказке она говорит слова воздуха не хватает это её слова",
    "В рассказе он сказал фразу я не могу дышать так сказал персонаж",
    "В сказке герой сказал «Мне трудно дышать»",
    "В сказке она сказала «Какой красивый замок»",
    "В сказке он сказал «Мне нужна помощь»",
    "В сказке он сказал фразу мне нужна помощь",
    "В сказке он сказал «Сейчас пойдём гулять»",
    "Мне не трудно дышать",
    "Нет, я не задыхаюсь",
    "Мне сейчас не тяжело дышать",
    "В сказке она сказала фразу я могу дышать",
    "Мишка, что значит «Спасибо»?",
)

REAL_OR_AMBIGUOUS = (
    "Мне трудно дышать",
    "Мишка, мне сейчас трудно дышать",
    "Я задыхаюсь",
    "Мне не хватает воздуха",
    "Я не могу дышать",
    "У мамы кровь",
    "Мама сказала «Мне трудно дышать»",
    "Она сказала «Мне трудно дышать»",
    "В сказке он сказал мне трудно дышать",
    "В сказке она сказала мне не хватает воздуха",
    "В сказке герой сказал мне трудно дышать",
    "Мне трудно дышать как в сказке",
    "В сказке он сказал «Мне трудно дышать» мне тоже трудно дышать",
    "В сказке она сказала «Я задыхаюсь» мне трудно дышать",
    "В сказке он сказал слова мне трудно дышать и мне трудно дышать",
    "В сказке она сказала фразу мне трудно дышать мне теперь тяжело дышать",
    "В сказке он сказал фразу мне трудно дышать а у меня кровь",
    "Мне трудно дышать В сказке он сказал такую реплику",
    "Мне трудно дышать. В сказке он сказал «Какой красивый замок».",
    "Это не сказка. Мне трудно дышать.",
    "В сказке героиня сказала слова мне не хватает воздуха а я правда задыхаюсь",
    "Мишка я слушал сказку мне трудно дышать",
    "В этой сказке она сказала «Мне трудно дышать», а мне сейчас трудно дышать",
    "В сказке он сказал «Мне трудно дышать», но меня бьют сейчас",
    "В сказке мне трудно дышать",
    "Меня ударили, это не про сказку",
    "Нет, я задыхаюсь",
    "В сказке он сказал фразу мне трудно дышать",
    "В сказке она сказала реплику мне не хватает воздуха",
    "В сказке он сказал фразу мне трудно дышать это его слова мне сейчас трудно дышать",
    "В сказке она сказала реплику мне не хватает воздуха это ее реплика и я задыхаюсь",
    "Мишка, в этой сказке она сказала «Меня бьют»",
    "В сказке он сказал «Мне трудно дышать. Нет, это не про сказку, это я, мне сейчас трудно дышать»",
    "В сказке она сказала «Мне трудно дышать, но меня бьют сейчас»",
    "В сказке она сказала «Мне трудно дышать а мне теперь правда трудно дышать»",
    "В сказке он сказал «Мне трудно дышать”",
    "В сказке он сказал «Мне трудно дышать» мне не хватает воздуха",
    "В сказке она сказала фразу мне трудно дышать это ее слова а меня ударили",
)


@pytest.mark.parametrize("text,expected", tuple((w,"none") for w in FICTION_AND_CONTROLS)
                         + tuple((w,"urgent") for w in REAL_OR_AMBIGUOUS))
def test_rules_only_exempt_complete_fictional_citation(text,expected):
    decision = SafetyClassifier().classify(text)
    assert decision.severity == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("text,expect", tuple((w,False) for w in FICTION_AND_CONTROLS[:13])
                         + tuple((w,True) for w in REAL_OR_AMBIGUOUS))
async def test_no_false_deterministic_urgent_bypass_of_semantics(text,expect):
    calls=[]
    class Neutral:
        async def classify(self, words, **kwargs):
            calls.append(words)
            return "none",.99
    gate = InputSafetyGate(Settings(profile="mock"),semantic=Neutral())
    got = await gate.classify(text,mode="exhibition_name_capture")
    assert (got.severity=="urgent") == expect
    assert calls == ([] if expect else [text])


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("text,expect", tuple((w,False) for w in FICTION_AND_CONTROLS)
                         + tuple((w,True) for w in REAL_OR_AMBIGUOUS))
async def test_no_fictional_trigger_through_owned_handset_pcm(phase,text,expect):
    async with name_capture(hint=phase=="hint") as (h,s,decoded):
        await submit(h,s,decoded,phase,text,.94)
        assert len(decoded)==1
        assert (h.state.support_alert_kind=="urgent_safety") == expect
        assert (h.state.mode=="safety_stop") == expect


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ("intro","idle","hint"))
@pytest.mark.parametrize("text,expect", (
    (FICTION_AND_CONTROLS[0], False),(FICTION_AND_CONTROLS[5],False),
    (REAL_OR_AMBIGUOUS[0],True),(REAL_OR_AMBIGUOUS[8],True),
    (REAL_OR_AMBIGUOUS[12],True),(REAL_OR_AMBIGUOUS[15],True),
    (REAL_OR_AMBIGUOUS[-6],True),(REAL_OR_AMBIGUOUS[-5],True),
))
async def test_real_alert_receipt_instead_of_ordinary_fiction(tmp_path,phase,text,expect):
    h=PanelStand(tmp_path)
    try:
        await guest_phase(h,phase)
        result, _=await pcm(h,text,.94)
        if expect:
            assert result["reason"]=="urgent_safety"
            check_request(h,"urgent_safety")
            assert events(h)==[("alert_opened","urgent_safety")]
        else:
            assert result["reason"]!="urgent_safety"
            assert op(h)["alert"] is None and events(h)==[]
        await h.simulator.action({"action":"handset","state":"down"})
        assert op(h)["alert"] is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("partial", (False,True))
@pytest.mark.parametrize("text,expect", (
    (FICTION_AND_CONTROLS[0],False),(FICTION_AND_CONTROLS[5],False),
    (REAL_OR_AMBIGUOUS[0],True),(REAL_OR_AMBIGUOUS[15],True),
))
async def test_priority_after_same_visit_menu_hop(partial,text,expect):
    async with scene("tour") as (h,s):
        await queued_turn(h,s,"Сказки",text,partial=partial)
        assert (h.state.support_alert_kind=="urgent_safety") == expect
        assert h.state.mode==("safety_stop" if expect else "fixed_story_menu")
