"""Actual authored Russian speech copy; no model, audio generation or visitor data."""
import re
import pytest
from app.foundation import russian_stress
from app.foundation.spoken_wording import dialogue_wording, uses_disallowed_interjection
from app.foundation.voice_pipeline import prepare_shtorm_text
from app.foundation.s2s import prepare_provider_tts_text
from app.foundation.word_game import WordState, opening_parts, introduction, next_letter, noun, play, spelling
from app.foundation.word_game_hints import hint_for, example_for
from app.foundation.age_policy import POLICIES


@pytest.fixture(autouse=True)
def deterministic_text(monkeypatch):
    monkeypatch.setattr(russian_stress, "_get_ruaccent", lambda: None)


@pytest.mark.parametrize("old,new", [
    ("Поиграем в света, хорошо?", "Поиграем со светом, хорошо?"),
    ("Давай поиграем в света — хочешь?", "Давай поиграем со светом — хочешь?"),
    ("Поиграем в света прямо сейчас?", "Поиграем со светом прямо сейчас?"),
    ("Сыграем в света!", "Поиграем со светом!"),
    ("Давай сыграем в света, ладно?", "Давай поиграем со светом, ладно?"),
    ("Я слушаю. Поиграем в света вместе?", "Я слушаю. Поиграем со светом вместе?"),
    ("Ого! Поиграем в света, хорошо?", "Поиграем со светом, хорошо?"),
    ("Давай поиграем в света.", "Давай поиграем со светом."),
    ("  Поиграем в света.", "  Поиграем со светом."),
])
def test_invitation_with_actual_conversational_continuation(old,new):
    after = dialogue_wording(old)
    assert after == new
    assert not uses_disallowed_interjection(after)
    assert dialogue_wording(after) == after
    assert "в света" not in re.sub(r"[+\u0301]", "", prepare_shtorm_text(after))


@pytest.mark.parametrize("text", [
    "Давай поиграем в цвета.",
    "Света играет с тенью. Много света.",
    "Поиграем в Света?",
    "«Поиграем в света» — название.",
    "«Вот. Поиграем в света, хорошо?» — название.",
    "Он сказал: «Вот. Поиграем в света?»",
    '"Название. Поиграем в света?"',
    "Поиграем в света, которые описаны в сказке.",
    "Нам нужен луч света.",
    "Поиграем в «Живой свет»?",
])
def test_unknown_names_quotes_colors_and_nouns_are_not_rewritten(text):
    assert dialogue_wording(text) == text


def test_old_rule_is_still_the_real_last_letter_and_turn():
    for band in ("1-3","4-5","6-7"):
        rules,cue=opening_parts(band,"мяч")
        assert cue.endswith("Теперь твоё слово на букву Ч.")
        assert "последнюю букву" in rules
    rules,_=opening_parts("6-7","мышь")
    assert "В конце пропускаем мягкий знак, твёрдый знак и ы." in rules
    assert next_letter("мышь")=="ш" and next_letter("плоды")=="д"
    assert introduction("6-7",opening=False)=="Продолжаем: назови слово на последнюю букву моего слова."


@pytest.mark.parametrize("letter,spoken", [("т","тэ"),("р","эр"),("ш","ша"),("с","эс"),("в","вэ")])
@pytest.mark.parametrize("band", ["1-3","4-5","6-7"])
def test_natural_word_game_hints_preserve_actual_owner_turn_and_letter(letter,spoken,band):
    state=WordState(("кот",),letter)
    example=example_for(state,band)
    assert example and spelling(example).startswith(letter) and noun(example,band)[1] is None
    h0,_=hint_for(state,band,reason="repeat")
    h1,_=hint_for(state,band,1)
    h2,_=hint_for(state,band,2)
    assert h0==f"Это уже было, назови слово на букву {letter.upper()}."
    assert h1==f"Например, {example}, а теперь твоё слово на {letter.upper()}."
    assert h2==f"На {letter.upper()}, например, {example}; чтобы выйти, удерживай стрелочку."
    for text in (h0,h1,h2):
        assert len(text.split())<=POLICIES[band].max_words
        assert spoken in prepare_shtorm_text(text)
        assert not uses_disallowed_interjection(text)
    result=play("Подскажи",state,band,hint_level=1)
    assert result.state is state and not result.accepted
    assert play(example,result.state,band).accepted
    assert state.used==("кот",)


def test_quiz_letter_hints_send_real_letter_names_and_preserve_answer():
    from app.foundation.game_content import _QUIZ_OLDER
    by_id={x.id:x for x in _QUIZ_OLDER}
    for key,answer,spoken in (
        ("15",3,"Послушай буквы: дэ, о, эм."),
        ("16",4,"Послушай буквы: эр, ы, бэ, а."),
    ):
        q=by_id[f"quiz-6-7-{key}"]
        assert q.answer==answer and tuple(i for i,_ in q.options)==tuple(range(1,8))
        assert q.hints[0]==spoken and q.phrase_id is None
        for provider in ("shtorm_ru","vox555"):
            text=prepare_provider_tts_text(provider,q.hints[0])
            assert re.sub(r"[+\u0301]", "", text)==spoken
