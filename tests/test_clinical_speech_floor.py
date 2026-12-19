"""Native-shaped frames and real overlap arbitration. All audio and ASR are synthetic."""
import pytest

from test_open_chat_floor_pcm import complete, frames, opened, recognize, silence, speech, sync_sequence
from test_postposed_chat_address import expose_model

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("words", [
    "Мишка, погоди-погоди!",
    "Мишка, подожди... Я ещё не договорила.",
    "Погоди, Мишка. Я думаю.",
    "Пожалуйста, Мишка, подожди чуть-чуть.",
    "Мишка, дай я договорю!",
    "Пожалуйста, Мишка, дай мне договорить",
    "Дай мне договорить, Мишка",
    "Мишка, можно я сначала скажу?",
])
async def test_yield_then_listen_to_one_uneven_turn(words):
    async with opened() as (h, stand):
        requests = expose_model(h)
        question = "А почему у сов такие мягкие перья?"
        calls, reasons = recognize(h, words, question)
        await speech(stand, 16)
        await silence(h, stand)
        assert reasons == ["dialogue_wait_for_child"] and not requests
        assert h.state.active_audio_id is None and h.state.mode == "bear_dialogue"
        await speech(stand, 12, .25)
        await frames(stand, 0., 16)  # 512 ms mid-phrase
        assert len(calls) == 1 and not requests
        await speech(stand, 12, .375)
        await silence(h, stand)
        assert len(calls) == 2 and .25 in calls[-1] and .375 in calls[-1]
        assert reasons == ["dialogue_wait_for_child", "dialogue_turn"]
        assert requests == [question]


@pytest.mark.parametrize("words", [
    "Давай про Майнкрафт",
    "Давай поговорим о пингвинах",
    "Поговорим про Леди Баг",
    "Давай поговорим о воздушных шарах",
    "Мишка, поболтаем про космические корабли",
])
async def test_declared_topic_crossing_natural_invitation_end_is_heard_once(words):
    async with opened() as (h, stand):
        requests = expose_model(h)
        calls, reasons = recognize(h, words)
        await speech(stand, 6)
        await complete(h, stand)
        sync_sequence(h, stand)
        await speech(stand, 11, .25)
        await silence(h, stand)
        assert len(calls) == 1 and .125 in calls[0] and .25 in calls[0]
        assert reasons == ["dialogue_turn"] and requests == [words]


async def test_wait_does_not_consume_childs_topic(tmp_path, monkeypatch):
    from test_opening_subject_boundaries import drain, prepare
    from test_public_chat_continuity import pcm

    h, requests = await prepare(tmp_path, monkeypatch, False)
    try:
        assert (await pcm(h, "Поговорим о пингвинах", .99))["reason"] == "voice_open_activity"
        await drain(h)
        h.harness.clock.advance(1)
        assert (await pcm(h, "Мишка, погоди", .99))["reason"] == "dialogue_wait_for_child"
        assert not requests
        h.harness.clock.advance(1)
        assert (await pcm(h, "А где они живут?", .99))["reason"] == "dialogue_turn"
        assert len(requests) == 1
        assert 'OPENING_TOPIC_DATA="пингвин"' in requests[0]["messages"][0]["content"]
        assert h.state.dialogue_memory.opening_subject is None
    finally:
        await h.close()


@pytest.mark.parametrize("words", [
    "Ага", "Да, угу", "Погоди, Мишка завтра придёт", "Погоди, мама, я ещё не договорила",
    "«Мишка, подожди, я ещё не договорила»", "Мама сказала: Мишка, погоди-погоди",
    "Я ещё не закончил", "Дай мне договорить", "Давай про Майнкрафт",
])
async def test_no_unaddressed_takeover_while_prompt_continues(words):
    async with opened() as (h, stand):
        lease = h.state.playback_lease
        requests = expose_model(h)
        calls, reasons = recognize(h, words)
        await speech(stand, 15)
        await silence(h, stand)
        assert len(calls) == 1 and reasons in (["chat_overlap_ignored"], ["speech_addressed_elsewhere"])
        assert not requests and h.state.playback_lease == lease
        assert not h.state.support_alert_kind


@pytest.mark.parametrize("words,alert", [
    ("Мишка, погоди, я ещё не договорила. Мне трудно дышать", "urgent_safety"),
    ("Мишка, погоди-погоди. Мне нужна помощь", "help_requested"),
    ("Пожалуйста, Мишка, дай мне договорить. Мне нужна помощь", "help_requested"),
    ("Дай мне договорить, Мишка. Мне нужна помощь", "help_requested"),
    ("Мне нужна помощь, Мишка, погоди", "help_requested"),
    ("Мишка, подожди, позови взрослого", "help_requested"),
    ("Мишка, погоди. А почему ещё темно?", None),
])
async def test_wait_never_swallows_a_followup_or_plea(words, alert):
    async with opened() as (h, stand):
        requests = expose_model(h)
        calls, reasons = recognize(h, words)
        await speech(stand, 20)
        await silence(h, stand)
        assert len(calls) == 1 and "dialogue_wait_for_child" not in reasons
        if alert:
            assert not requests and h.state.mode == "safety_stop" and h.state.support_alert_kind == alert
        else:
            assert reasons == ["dialogue_turn"] and requests == [words]


@pytest.mark.parametrize("words", [
    "Погоди. Мне не нужна помощь", "Погоди, мне нужна помощь с выбором",
    "Мама сказала: Мишка, погоди, мне нужна помощь", "«Подожди, позови взрослого»",
    "Дай мне договорить, Мишка. Мне не нужна помощь",
    "Погоди, не зови взрослого", "Мне раньше нужна была помощь, подожди",
])
async def test_nearby_wait_or_quoted_plea_does_not_call_operator(words):
    async with opened() as (h, stand):
        lease = h.state.playback_lease
        requests = expose_model(h)
        _, reasons = recognize(h, words)
        await speech(stand, 20)
        await silence(h, stand)
        assert reasons in (["chat_overlap_ignored"], ["speech_addressed_elsewhere"])
        assert not requests and h.state.playback_lease == lease and not h.state.support_alert_kind

@pytest.mark.parametrize("words", [
    "Давай поговорим о машинах, не хочу",
    "Мама сказала: «Поговорим о воздушных шарах?»",
    "Ваня, давай поговорим о воздушных шарах",
    "Поговорим о поездах, включи игру",
])
async def test_only_a_whole_topic_request_crosses_the_prompt_boundary(words):
    async with opened() as (h, stand):
        requests = expose_model(h)
        _, reasons = recognize(h, words)
        await speech(stand, 6)
        await complete(h, stand)
        sync_sequence(h, stand)
        await speech(stand, 11, .25)
        await silence(h, stand)
        assert not requests and not h.state.support_alert_kind
        assert reasons in (["chat_overlap_ignored"], ["speech_addressed_elsewhere"])
