"""Only generated C21 speech. Raw prompts, safety, UI and the name pack keep their spelling."""
import pytest

from app.foundation import c21_render as render, experimental_voice as voice
from app.foundation.s2s import prepare_provider_tts_text
from test_conditioning_recipe import manifest_prompt
from test_experimental_voice import configured


@pytest.mark.parametrize("source, expected", [
    ("О-г+о!", "+Ог+о?"), ("о-г+о.", "+ог+о?"), ("«О-г+о!»", "«+Ог+о?»"),
    ("О-г+о?", "+Ог+о?"), ("О-г+о, вот это да!", "+Ог+о? вот это да!"),
    ("О-г+о! Какая башня!", "+Ог+о? Какая башня!"),
    ("О-г+о... Какой котёнок!", "+Ог+о? Какой котёнок!"),
    ("О-г+о-го!", "О-г+о-го!"), ("Ах! О-г+о!", "Ах! О-г+о!"),
    ("Алло!", "Алло."), ("Алл+о!", "Алл+о."), ("Ур+а!", "Ур+а."), ("Ура!", "Ура."),
    ("Алло! Я здесь!", "Алло! Я здесь!"), ("Ура! Вот и мы!", "Ура! Вот и мы!"),
    ("Аг+а!", "Аг+а."), ("Ага?", "Ага?"), ("Д+а!", "Д+а."), ("Ой!", "Ой."),
    ("Ой, котёнок!", "Ой, котёнок!"), ("Да! Давай!", "Да! Давай!"),
    ("О-го-го!", "О-го-го!"), ("Ит+ого!", "Ит+ого!"), ("Анна-Мария!", "Анна-Мария!"),
    ("У м+аленького зелёного драк+она.", "У м+аленьково зелёново драк+она."),
    ("Больш+ого и с+инего", "Больш+ово и с+инево"),
    ("сп+ящего, лет+ящего", "сп+ящево, лет+ящево"),
    ("ЗЕЛЁНОГО!", "ЗЕЛЁНОВО!"),
    ("Ого. Лего. Мн+ого, немн+ого, д+орого, стр+ого, уб+ого.",
     "Ого. Лего. Мн+ого, немн+ого, д+орого, стр+ого, уб+ого."),
    ("Логотип Л+его, кл+ичка Флам+инго, Макс-Л+его.", "Логотип Л+его, кл+ичка Флам+инго, Макс-Л+его."),
])
def test_opening_interjection_and_dictionary_adjectives_are_acoustic_copies(source, expected):
    rendered = render.c21_spelling(source)
    assert rendered == expected
    assert render.c21_spelling(rendered) == rendered
    assert len(rendered.encode()) <= len(source.encode())


def test_missing_dictionary_keeps_ambiguous_spellings(monkeypatch):
    monkeypatch.setattr("app.foundation.word_game._morphology", lambda: None)
    assert render.c21_spelling("маленького моего") == "маленького моево"


@pytest.mark.asyncio
@pytest.mark.parametrize("continuation", [True, False])
async def test_legacy_split_only_removed_on_c21_final_wire(configured, continuation):
    provider, manifest, worker = configured("shtorm_ru")
    await provider.close()
    manifest_prompt(manifest, mode="continuation_only" if continuation else None)
    provider = voice.create_experimental_tts_provider("shtorm_ru", manifest)
    raw = "Ого!"
    prepared = prepare_provider_tts_text("shtorm_ru", raw)
    assert prepared == "О-г+о!"
    expected = "+Ог+о?" if continuation else "О-г+о!"
    try:
        for i, text in enumerate((raw, prepared), 1):
            assert provider._spoken_request_text(text) == expected
            pcm = [item async for item in provider.synthesize_audio_stream(
                text, i, lambda: False, first_chunk=True)]
            assert pcm and all(item.token == i for item in pcm)
            assert worker.with_suffix(".active").read_text().split(":", 1)[1] == expected
        assert provider.worker_starts == 1
    finally:
        await provider.close()
