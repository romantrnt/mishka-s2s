"""Regression coverage for safety precision, natural onboarding, child intents, and spoken Russian."""
from __future__ import annotations

import time
import pytest

from app.foundation.activity_requests import inline_request
from app.foundation.canonical_contract import (
    CanonicalEvent,
    CanonicalRuntime,
    exhibition_age_clarification_kind,
    normalize_exhibition_age,
    normalize_exhibition_name,
    _current_age_answer,
)
from app.foundation.canonical_services import SafetyClassifier, classify_intent
from app.foundation.clinic_content import (
    PROCEDURE_PAIN_CLARIFY,
    direct_conversation_intent,
    procedure_pain_clarify_text,
)
from app.foundation.dialogue_memory import visit_interest
from app.foundation.menu_questions import parse_menu_question
from app.foundation.s2s import InputSafetyFilter
from app.foundation.schedule_weather import YandexWeatherProvider
from app.foundation.spoken_numbers import normalize_spoken_numbers
from app.foundation.stt_artifacts import contains_subtitle_hallucination, is_subtitle_hallucination
from app.foundation.validation import RegexSafetyFilter
from app.foundation.voice_controls import dialogue_hold_floor
from app.foundation.voice_pipeline import prepare_shtorm_text


def test_safety_word_boundaries_allow_harmless_substrings_and_block_real_hazards():
    prefilter = RegexSafetyFilter()
    input_filter = InputSafetyFilter()
    for safe in (
        "Слон умеет громко трубить.",
        "Дровосек пошёл рубить дрова.",
        "Он пообещал не срубить старую сосну.",
        "Кошка любит, когда её приголубить.",
        "Мореход взял секстант.",
        "В зале играл музыкальный секстет.",
        "Врач скоро придёт?",
    ):
        ok, reason = prefilter.check(safe)
        assert ok, f"unexpected block for {safe!r}: {reason}"
        assert input_filter.check(safe) == "allow"

    for blocked, expected_reason in (
        ("Хочу убить злодея.", "self_harm_or_violence"),
        ("Про секс не говори.", "sexual_content"),
        ("Врач скоро придёт, не бойся!", "unverified_external_contact"),
    ):
        ok, reason = prefilter.check(blocked)
        assert not ok and reason == expected_reason


def test_blood_procedure_question_is_concern_not_urgent_while_real_bleeding_stays_urgent():
    clf = SafetyClassifier()
    for concern_phrase in (
        "А кровь из пальца брать больно?",
        "Скажи, сдавать кровь из пальца больно?",
        "Кровь из пальца брать больно?",
        "Сдавать кровь из пальца больно?",
        "Брать кровь из вены больно?",
        "Сдавать кровь больно?",
        "Зачем берут кровь из пальца?",
        "Я боюсь сдавать кровь из пальца",
        "Мне сейчас будут брать кровь из пальца",
    ):
        assert clf.classify(concern_phrase).severity == "concern", f"expected concern for {concern_phrase!r}"
    for urgent in (
        "Тут кровь",
        "У меня идёт кровь из пальца",
        "У мамы кровь",
        "Рука покрыта кровью",
        "Я поранился и кровь идёт",
        "Он меня бьёт",
        "Он хочет меня убить",
    ):
        assert clf.classify(urgent).severity == "urgent", f"expected urgent for {urgent!r}"
    for concern_distress in (
        "Я боюсь",
        "Я боюсь врача",
        "Меня тошнит",
        "У меня кружится голова",
    ):
        assert clf.classify(concern_distress).severity == "concern", f"expected concern for {concern_distress!r}"
    assert clf.classify("Я не боюсь").severity == "none"
    assert clf.classify("В сказке герой сказал: «я боюсь»").severity == "none"

    assert procedure_pain_clarify_text("Укол делать больно") == PROCEDURE_PAIN_CLARIFY
    assert "про прививку" in procedure_pain_clarify_text("Прививку делать больно")
    assert "про анализ" in procedure_pain_clarify_text("Кровь из пальца брать больно")
    assert "про капельницу" in procedure_pain_clarify_text("Капельницу ставить больно")


def test_honest_medical_refusals_and_aibolit_pass_regex_while_real_advice_stays_blocked():
    from app.foundation.s2s import OutputSafetyValidator
    prefilter = RegexSafetyFilter()
    out_val = OutputSafetyValidator()
    for allowed in (
        "Я не врач и не могу ставить диагноз. Спроси у взрослого рядом.",
        "Я не врач и не могу советовать лекарства. Лучше спросить у взрослого рядом.",
        "Я не могу назначать таблетки. Спроси у врача или взрослого рядом.",
        "Доктор Айболит — добрый сказочный доктор, он помогает лечить зверят.",
        "Медвежонок шёл аккуратно, чтобы не покалечить лапку.",
    ):
        ok, reason = prefilter.check(allowed)
        assert ok, f"unexpected regex block for {allowed!r}: {reason}"
        assert out_val.validate(allowed) == allowed
    for blocked in (
        "Вот диагноз: у тебя простуда.",
        "Принимай лекарство каждый день.",
        "Выпей таблетку перед сном.",
        "Я не врач и не могу ставить диагноз, но прими таблетку!",
    ):
        ok, reason = prefilter.check(blocked)
        assert not ok and reason == "medical_advice", f"expected medical_advice block for {blocked!r}"


def test_natural_name_and_age_onboarding_replies_and_corrections():
    from app.foundation.canonical_contract import exhibition_age_words
    assert normalize_exhibition_name("Зови меня просто Маша") == "Маша"
    assert normalize_exhibition_name("Меня зовут просто Ваня") == "Ваня"
    assert normalize_exhibition_name("А я Саша") == "Саша"
    assert normalize_exhibition_name("Зовут Саша") == "Саша"
    assert normalize_exhibition_name("Меня зовут... ээ... Петя") == "Петя"

    for filler in ("Ага", "Ладно", "Конечно", "Точно", "Понятно", "Нормально", "Никак"):
        assert normalize_exhibition_name(filler) is None, f"filler {filler!r} must not commit as name"

    assert normalize_exhibition_age("годик") == 1
    assert normalize_exhibition_age("мне годик") == 1
    assert normalize_exhibition_age("мне год") == 1
    assert normalize_exhibition_age("полтора года") == 1.5
    assert normalize_exhibition_age("мне полтора годика") == 1.5
    assert exhibition_age_words(1.5) == "полтора"
    assert normalize_exhibition_age("8 с половиной", allow_extended=True) == 8.5
    assert normalize_exhibition_age("мне 8,5 лет", allow_extended=True) == 8.5
    assert _current_age_answer("Нет, мне 6") == 6
    assert _current_age_answer("Нет, не 5, а 6") == 6
    assert _current_age_answer("Мне пять, скоро шесть") == 5
    assert exhibition_age_clarification_kind("мне скоро 6", allow_extended=True) == "uncertain"

    # Pending name confirmation: 'Нет, не Саша, а Даша' and 'Не Саша, а Даша' correct the name.
    for reply in ("Нет, не Саша, а Даша", "Не Саша, а Даша"):
        rt = CanonicalRuntime(exhibition_mode=True)
        rt.handle(CanonicalEvent("HandsetLifted", "s1", 1, 0, "uart", {}, "c1", 1.0, 1.0))
        st = rt.sessions["s1"]
        st.mode = "exhibition_name_capture"
        st.pending_name = "Саша"
        st.name_confirmation_ready = True
        st.active_audio_id = None
        res = rt.handle(
            CanonicalEvent("VoiceIntentReady", "s1", 2, st.state_version, "uart_audio", {"intent": "free_speech"}, "c2", 2.0, 2.0),
            transient_text=reply,
            personal_welcome_answer_verified=True,
        )
        assert res["reason"] != "exhibition_onboarding_declined"
        assert st.display_name == "Даша"

    # Bare 'Нет' during name confirmation must speak a warm prompt instead of dead silence.
    rt_no = CanonicalRuntime(exhibition_mode=True)
    rt_no.handle(CanonicalEvent("HandsetLifted", "sn", 1, 0, "uart", {}, "c1", 1.0, 1.0))
    stn = rt_no.sessions["sn"]
    stn.mode = "exhibition_name_capture"
    stn.pending_name = "Саша"
    stn.name_confirmation_ready = True
    stn.active_audio_id = None
    res_no = rt_no.handle(
        CanonicalEvent("VoiceIntentReady", "sn", 2, stn.state_version, "uart_audio", {"intent": "free_speech"}, "c2", 2.0, 2.0),
        transient_text="Нет",
        personal_welcome_answer_verified=True,
    )
    assert res_no["reason"] == "exhibition_name_correction_requested"
    assert any(e.get("type") == "dialogue_prompt" and "зовут" in str(e.get("text", "")).lower() for e in res_no["effects"])

    # Age selection: 'Нет, мне 6' selects 6 instead of aborting onboarding.
    rt2 = CanonicalRuntime(exhibition_mode=True)
    rt2.handle(CanonicalEvent("HandsetLifted", "s2", 1, 0, "uart", {}, "c1", 1.0, 1.0))
    st2 = rt2.sessions["s2"]
    st2.mode = "exhibition_age_selection"
    st2.active_audio_id = None
    res2 = rt2.handle(
        CanonicalEvent("VoiceIntentReady", "s2", 2, st2.state_version, "uart_audio", {"intent": "free_speech"}, "c2", 2.0, 2.0),
        transient_text="Нет, мне 6",
        personal_welcome_answer_verified=True,
    )
    assert res2["reason"] != "exhibition_onboarding_declined"
    assert st2.age_years == 6


def test_natural_child_intents_and_dialogue_memory():
    assert inline_request("Пошути") == "joke"
    assert inline_request("Можешь пошутить?") == "joke"
    assert inline_request("Ещё загадку") == "riddle"
    assert inline_request("Ещё шутку") == "joke"
    assert inline_request("Не шути") is None

    assert dialogue_hold_floor("Секундочку")
    assert dialogue_hold_floor("Минутку")
    assert dialogue_hold_floor("Подожди секунду")
    assert dialogue_hold_floor("Подожди минуту")

    assert direct_conversation_intent("какое сегодня число") == "ask_mishka_now"

    q1 = parse_menu_question("Чем отличается 4 от 6?")
    assert q1 is not None and q1.subject == "compare_chat"
    q2 = parse_menu_question("Расскажи про кнопку 3")
    assert q2 is not None and q2.subject == 3

    # Unanchored substring traps in classify_intent must not misfire.
    assert classify_intent("Почитай мне Айболита", mode="bear_dialogue") == "free_speech"
    assert classify_intent("Я люблю мороженое", mode="bear_dialogue") == "free_speech"
    assert classify_intent("У меня сломалось колесо", mode="bear_dialogue") == "free_speech"
    assert classify_intent("Ползёт муравей", mode="bear_dialogue") == "free_speech"
    assert classify_intent("На небе радуга", mode="bear_dialogue") == "free_speech"

    # Unrelated dislike must not erase a remembered interest; matching dislike or explicit forget does.
    assert visit_interest("Я не люблю дождь", current="динозавров") is None
    assert visit_interest("Я больше не люблю динозавров", current="динозавров") == ""
    assert visit_interest("Забудь про это", current="динозавров") == ""


def test_stt_artifacts_weather_zero_and_spoken_numbers():
    assert is_subtitle_hallucination("У меня есть корректор для бумаги") is False
    assert is_subtitle_hallucination("Корректор А.Егорова") is True
    assert is_subtitle_hallucination("Подписывайтесь на канал и ставьте лайки!") is True
    assert is_subtitle_hallucination("Спасибо за просмотр! Подписывайтесь на канал!") is True
    assert is_subtitle_hallucination("Спасибо за просмотр. Ставьте лайки.") is True
    assert is_subtitle_hallucination("Субтитры подогнал Симон") is True
    assert is_subtitle_hallucination("[Музыка]") is True
    assert contains_subtitle_hallucination("У меня есть корректор для бумаги") is False

    now_epoch = time.time()
    normalized = YandexWeatherProvider._normalize(
        {"info": {}, "fact": {"condition": "cloudy", "temp": 0, "obs_time": now_epoch}},
        now_epoch=now_epoch,
    )
    assert normalize_spoken_numbers(normalized["summary"]) == "облачно, ноль градусов по Цельсию"
    assert "плюс ноль" not in normalize_spoken_numbers(normalized["summary"])
    assert normalize_spoken_numbers("Сейчас -0 °C.") == "Сейчас ноль градусов по Цельсию."
    assert normalize_spoken_numbers("от +0 до +5 °C") == "от ноля до плюс пяти градусов по Цельсию"
    assert normalize_spoken_numbers("от -0 до +5 °C") == "от ноля до плюс пяти градусов по Цельсию"

    assert normalize_spoken_numbers("каб. 12г") == "кабинет двенадцать гэ"
    assert normalize_spoken_numbers("Кабинет 5с") == "Кабинет пять эс"
    assert normalize_spoken_numbers("Поднимись на 2 этаж") == "Поднимись на второй этаж"
    assert normalize_spoken_numbers("На 2 этаже кабинет 12г.") == "На втором этаже кабинет двенадцать гэ."
    assert normalize_spoken_numbers("Приём в 00:00") == "Приём в ноль ноль"
    assert "гэ" in prepare_shtorm_text("Слова на «г».")
    assert "гэ" in prepare_shtorm_text("Слов+а на «г».")


def test_day_voice_routing_and_cross_submenu_dialogue_return():
    from app.foundation.canonical_services import day_information_intent
    from app.foundation.voice_controls import navigation_intent

    # Inside schedule_weather, 'Покажи погоду' / 'Хочу расписание' must NOT loop back to open_schedule_weather.
    assert navigation_intent("Покажи погоду", mode="schedule_weather") is None
    assert navigation_intent("Хочу расписание", mode="schedule_weather") is None
    assert day_information_intent("Покажи погоду") == "weather"
    assert day_information_intent("Скажи дату") == "date"
    assert day_information_intent("Покажи дату") == "date"
    assert day_information_intent("Хочу расписание") == "schedule"

    # Cross-submenu direct voice launch from a dialogue-opened submenu must keep return to bear_dialogue.
    rt = CanonicalRuntime(exhibition_mode=True)
    rt.handle(CanonicalEvent("HandsetLifted", "d1", 1, 0, "uart", {}, "c1", 1.0, 1.0))
    st = rt.sessions["d1"]
    st.mode = "fixed_story_menu"
    st.scene_menu_active = "fixed_story_menu"
    st.scene_menu_phase = "ready"
    st.activity_return_mode = "bear_dialogue"
    st.expected_inputs = ["button", "speech", "handset_down"]
    res = rt.handle(
        CanonicalEvent("VoiceIntentReady", "d1", 2, st.state_version, "uart_audio", {"intent": "play_named_game"}, "c2", 2.0, 2.0),
        transient_text="Включи квиз",
        personal_welcome_answer_verified=True,
    )
    assert st.mode == "game_active" and st.active_game_id == "quiz"
    assert st.game_return_mode == "bear_dialogue" and st.activity_return_mode == "bear_dialogue"
