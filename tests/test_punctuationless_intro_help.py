"""An independent call for help remains audible without transcript punctuation."""
import asyncio

import pytest

from app.foundation.canonical_services import classify_intent
from test_game_audio_reminder_race import DelayedRecognizer, SPEECH, SILENCE
from test_guest_self_introduction import PHASES, check_state, name_capture, submit
from test_home_mixed_help_confidence import pcm
from test_home_mixed_help_request import check_request, events, op
from test_onboarding_help_self_intro import guest_phase
from test_panel_session_actions import PanelStand

REQUESTS=(
    "В школу ещё не хожу меня зовут Амир мне нужна помощь",
    "Я пока не хожу в садик моё имя Лейла мне помощь нужна",
    "Я сейчас с бабушкой меня зовут МухӀаммад мне срочно нужна помощь",
    "Я с мамой и папой меня зовут Амина-Хадиджа мне нужна помощь",
    "Мы с папой пришли меня зовут Кира помоги мне",
    "Меня зовут Даня я ещё не учусь в школе мне нужна помощь",
    "Меня зовут Полина мы приехали с бабушкой мне нужна помощь",
    "Мне шесть лет меня зовут Али‑Муса мне помощь нужна",
    "Моё имя Марат мне пять с половиной мне нужна помощь",
    "Мне нужна помощь в школу ещё не хожу меня зовут Амир",
    "Мне нужна помощь меня зовут Амир в школу ещё не хожу",
    "Пожалуйста мне нужна помощь я с мамой меня зовут Юра",
    "Я пока не хожу в садик, меня зовут Миша мне нужна помощь",
    "Я с мамой меня зовут Лена. Мне нужна помощь",
    "Я с мамой и папой меня зовут Аня и мне нужна помощь",
    "Я в клинике меня зовут Варя мне нужна помощь",
    "Я здесь первый раз меня зовут Женя мне нужна помощь",
    "Мишка я с мамой и папой меня зовут Зарина мне нужна помощь",
)
NON_REQUESTS=(
    "В школу ещё не хожу меня зовут Амир мне не нужна помощь",
    "В школу ещё не хожу меня зовут Амир мне нужна помощь выбрать сказку",
    "В школу ещё не хожу меня зовут Амир помоги найти кнопку",
    "Я с мамой меня зовут Лена помоги мне с кнопочкой пять",
    "Я не учусь в школе меня зовут Лейла как позвать взрослого",
    "Где помощь я с папой и меня зовут Вася",
    "В школу ещё не хожу меня зовут Амир а ему нужна помощь",
    "В школу ещё не хожу меня зовут Амир тебе нужна помощь",
    "В школу ещё не хожу меня зовут Амир а маме нужна помощь",
    "В школу ещё не хожу меня зовут Амир мне нужна помощь в игре",
    "Если в школу ещё не хожу меня зовут Амир мне нужна помощь",
    "Я с мамой меня зовут Лена а если мне нужна помощь",
    "Я с мамой меня зовут Лена мне раньше нужна помощь",
    "Я с мамой меня зовут Лена мне нужна была помощь",
    "В школу ещё не хожу меня зовут Амир я проверяю фразу мне нужна помощь",
    "Мама сказала в школу ещё не хожу меня зовут Амир мне нужна помощь",
    "В школу ещё не хожу Саша говорит меня зовут Амир мне нужна помощь",
    "В школу ещё не хожу меня зовут Амир папа сказал мне нужна помощь",
    "В сказке в школу ещё не хожу меня зовут Амир мне нужна помощь",
    "Я с мамой меня зовут Лена я люблю сказку мне нужна помощь",
    "В школу ещё не хожу «меня зовут Амир мне нужна помощь»",
    "В школу ещё не хожу меня зовут Амир «мне нужна помощь»",
    "Мы с папой пришли меня зовут Кира мама мне нужна помощь",
    "В школу ещё не хожу меня зовут Амир Лена мне нужна помощь",
    "В школу ещё не хожу меня зовут Амир и Диана мне нужна помощь",
    "Меня зовут Амир в больнице меня зовут Денис мне нужна помощь",
    "Она ещё не ходит в школу меня зовут Амир мне нужна помощь",
    "В школу ещё не хожу меня зовут домой мне нужна помощь",
    "Меня зовут Паша я хочу рассказать историю мне нужна помощь",
    "В школу не хожу меня зовут Лена и мне нужна помощь с пятёрочкой",
    "Меня зовут Олег и я играю в игру мне нужна помощь",
    "Я с мамой на выставке я говорю назову меня Амир мне нужна помощь",
    "В школу ещё не хожу меня зовут Амир мне нужна помощь?",
    "Мишка я с папой меня зовут Вася мне нужна помощь выбрать игру",
    "Мишка типа в школу ещё не хожу меня зовут Амир мне нужна помощь",
    "Так сказать в школу ещё не хожу меня зовут Амир мне нужна помощь",
    "Я учу роль я с мамой меня зовут Амир мне нужна помощь",
    "Это когда я с мамой меня зовут Амир мне нужна помощь",
    "Мишка позади мама с папой и Амир говорит мне нужна помощь",
)
URGENT=(
    "Мне трудно дышать",
    "Я впервые здесь, меня зовут МухӀаммад, мне трудно дышать",
)
NEGATIVE_NEW_SCENES = REQUESTS[0:6]+REQUESTS[9:11]


@pytest.mark.parametrize("mode", ("exhibition_name_question", "exhibition_name_capture"))
@pytest.mark.parametrize("words,expected", tuple((t,True) for t in REQUESTS) + tuple((t,False) for t in NON_REQUESTS))
def test_only_a_whole_first_person_request_during_own_introduction(mode, words, expected):
    assert (classify_intent(words, mode=mode) == "help_request") == expected


@pytest.mark.parametrize("mode", ("exhibition_age_prompt", "exhibition_age_selection", "root_menu",
                                  "game_active", "fixed_story_playing", "bear_dialogue"))
@pytest.mark.parametrize("words", NEGATIVE_NEW_SCENES)
def test_does_not_authorize_same_words_outside_own_introduction(mode, words):
    assert classify_intent(words, mode=mode) != "help_request"


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("words, expected", tuple((t,"!urgent" if "срочно" in t else "!help") for t in REQUESTS) + tuple((t,"!urgent") for t in URGENT))
async def test_real_capture_calls_help_before_nominating_identity(phase, words, expected):
    async with name_capture(hint=phase == "hint") as (h,stand,decoded):
        await submit(h,stand,decoded,phase,words,.94)
        check_state(h,expected)
        assert len(decoded) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", PHASES)
@pytest.mark.parametrize("words", NON_REQUESTS)
async def test_near_negative_never_locks_current_handset(phase, words):
    async with name_capture(hint=phase == "hint") as (h,stand,decoded):
        await submit(h,stand,decoded,phase,words,.94)
        assert len(decoded) == 1
        assert h.state.support_alert_kind is None and h.state.mode != "safety_stop"


@pytest.mark.asyncio
@pytest.mark.parametrize("phase", ("intro", "idle", "hint"))
@pytest.mark.parametrize("words", [REQUESTS[0], REQUESTS[2], REQUESTS[5], REQUESTS[10]])
async def test_sends_one_operator_event_and_clears_on_hangup(tmp_path, phase, words):
    h=PanelStand(tmp_path)
    try:
        await guest_phase(h,phase)
        result, _ = await pcm(h,words,.94)
        expected = "urgent_safety" if "срочно" in words else "help_requested"
        assert result["reason"] == expected
        check_request(h,expected)
        assert events(h) == [("alert_opened",expected)]
        assert h.state.display_name is None and h.state.age_years is None
        assert not h.state.dialogue_memory.bounded_turns
        await h.simulator.action({"action":"handset", "state":"down"})
        assert op(h)["alert"] is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("reopened", [False, True], ids=["same-handset", "hook-down-and-new-visit"])
async def test_delayed_mixed_request_retains_only_its_current_owner(tmp_path,reopened):
    h=PanelStand(tmp_path)
    task=None
    rec=DelayedRecognizer(REQUESTS[0],resist_cancel=True)
    try:
        await guest_phase(h,"intro")
        h.app.s2s_audio.recognizer=rec
        seq=h.app.sessions.get("stand").last_sequence+1
        task=asyncio.create_task(h.app.receive_audio_async("stand",SPEECH+SILENCE,seq))
        await asyncio.wait_for(rec.entered.wait(),3)
        if reopened:
            await h.simulator.action({"action":"handset","state":"down"})
            await guest_phase(h,"intro")
        await h.done()
        rec.release.set()
        result,=await asyncio.wait_for(asyncio.gather(task,return_exceptions=True),3)
        if reopened:
            assert isinstance(result,asyncio.CancelledError) or result["reason"] == "stale_session_generation"
            assert op(h)["alert"] is None and not events(h)
        else:
            assert result["reason"] == "help_requested"
            assert events(h) == [("alert_opened","help_requested")]
    finally:
        rec.release.set()
        if task:
            await asyncio.gather(task,return_exceptions=True)
        await h.close()

@pytest.mark.asyncio
@pytest.mark.parametrize("queued", (False, True), ids=["already-capturing", "already-queued"])
@pytest.mark.parametrize("legitimate", (False, True), ids=["ordinary-button-question", "independent-plea"])
async def test_admitted_request_preempts_pending_confirmation(queued, legitimate):
    from test_guest_confirmation_safety import PENDING, case
    words=REQUESTS[1] + ("" if legitimate else " с кнопкой")
    state, decoded, classes, drops = await case(
        "idle", 12 if queued else 4, 0 if queued else 8, words, queued=queued)
    assert len(decoded) == 2 and classes[-1] == words
    if legitimate:
        assert not drops
        assert state[:6] == ["safety_stop", "help_requested", "PHRASE_091", None, None, "help_requested"]
        assert state[7] is None
    else:
        assert drops == ["phase_after_safety"] and state == PENDING
