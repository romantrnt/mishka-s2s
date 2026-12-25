"""Actual provider input text, never an acoustic quality claim."""
import pytest
from app.foundation import russian_stress
from app.foundation.voice_pipeline import prepare_shtorm_text
from app.foundation.s2s import prepare_provider_tts_text


@pytest.fixture(autouse=True)
def deterministic_context(monkeypatch):
    # Explicit project rules must be right even without optional cached RUAccent.
    monkeypatch.setattr(russian_stress, "_get_ruaccent", lambda: None)


@pytest.mark.parametrize("text,marked", [
    ("Этот дом стоит пять рублей.", "ст+оит"),
    ("Эти дома стоят сто рублей.", "ст+оят"),
    ("Игрушка на полке стоит всего двадцать пять рублей.", "ст+оит"),
    ("Машинка стоит около тысячи рублей.", "ст+оит"),
    ("Новый мяч стоит примерно триста рублей.", "ст+оит"),
    ("У двери стоит стул, а дом стоит пять рублей.", "сто+ит"),
    ("Игрушка стоит 5 рублей.", "ст+оит"),
    ("Игрушка стоит один рубль.", "ст+оит"),
    ("Игрушка на столе стоит рубль.", "ст+оит"),
    ("Игрушка стоит не больше пяти рублей.", "ст+оит"),
    ("На столе стоит пять кружек.", "сто+ит"),
    ("У витрины стоит мальчик с пятью рублями.", "сто+ит"),
    ("На полке стоят пять купюр по сто рублей.", "сто+ят"),
    ("Мишка стоит рядом с игрушкой.", "сто+ит"),
    ("Стоит ли нам сейчас пойти домой?", "Ст+оит"),
])
def test_direct_price_not_location(text,marked):
    out=prepare_provider_tts_text("shtorm_ru",text)
    assert marked in out
    assert prepare_shtorm_text(out)==out
    acute=prepare_provider_tts_text("vox555",text)
    expected=russian_stress.silero_plus_to_acute(marked)
    assert expected in acute
    if text=="У двери стоит стул, а дом стоит пять рублей.":
        assert "сто+ит стул, а дом ст+оит" in out


@pytest.mark.parametrize("text,word", [
    ("Я нем от удивления.", "нем"),
    ("Мальчик был нем.", "нем"),
    ("Он нем, но улыбается.", "нем"),
    ("Расскажем о нем.", "нём"),
    ("В нем есть маленькая игрушка.", "нём"),
    ("На нем тёплая куртка.", "нём"),
    ("При нем была мама.", "нём"),
    ("О НЕМ расскажем сказку.", "НЁМ"),
    ("Расскажи о нём.", "нём"),
    ("Нем от изумления.", "Нем"),
])
def test_yo_restoration_never_turns_adjective_into_pronoun(text,word):
    for provider in ("shtorm_ru","vox555"):
        actual=prepare_provider_tts_text(provider,text)
        assert word in actual
        assert ("нём" in actual.lower()) == ("нём" in word.lower())
        assert len(actual.replace("+","").replace("\u0301","").split()) == len(text.split())
    assert prepare_shtorm_text(prepare_shtorm_text(text))==prepare_shtorm_text(text)


def test_author_stress_and_unknown_stay_unchanged():
    assert "сто+ит пять рублей" in prepare_shtorm_text("Этот дом сто+ит пять рублей.")
    assert "сто+ит у окна" in prepare_shtorm_text("Мишка сто+ит у окна")
