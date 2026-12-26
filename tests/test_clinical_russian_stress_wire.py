"""Small synthetic corpus for private Shtorm/C21 wire, not acoustic quality."""
from __future__ import annotations

import json
import re
from types import SimpleNamespace
import pytest

from app.foundation import c21_render, experimental_voice as voice, russian_stress as rs
from app.foundation.s2s import (
    BoundedConversationEngine, ConversationContext, RVCProvider, S2SConfig,
    prepare_provider_tts_text,
)
from app.foundation.config import Settings
from app.foundation.validation import ValidationDecision
from app.foundation.voice_pipeline import prepare_shtorm_text, prepare_vox_text
from test_conditioning_recipe import manifest_prompt
from test_experimental_voice import configured
from test_russian_stress_streaming_ipc import Sink, _FakeProvider


class FirstVowelStub:
    """Intentionally bad optional accentor; real clear rules must win."""
    def process_all(self, text):
        return re.sub(r"[а-яА-ЯёЁ]+", lambda m: re.sub(
            r"[аеёиоуыэюяАЕЁИОУЫЭЮЯ]", lambda vowel: "+"+vowel[0],
            m[0], count=1), text)


@pytest.fixture(params=[False, True], ids=["accentor-missing", "adversarial-stub"])
def accent(request, monkeypatch):
    monkeypatch.setattr(rs, "_get_ruaccent", lambda: FirstVowelStub() if request.param else None)
    return request.param


def c21(raw):
    config={"route":"shtorm_ru","conditioning_mode":"continuation_only","sample_rate":48000,
            "limits":{"max_text_chars":512}}
    provider=SimpleNamespace(provider_name="shtorm_ru",_config=config)
    return voice.ExperimentalTTSProvider._spoken_request_text(provider,raw)


@pytest.mark.parametrize("raw,expected",[
    ("Точно!", "Т+очно."),
    ("Верно!", "В+ерно."),
    ("Отлично!", "Отл+ично."),
    ("Хорошо!", "Хорош+о."),
    ("«Точно!»", "«Т+очно.»"),
    ("„Точно!“", "„Т+очно.“"),
    (chr(34)+"Точно!"+chr(34), chr(34)+"Т+очно."+chr(34)),
    (chr(39)+"Точно!"+chr(39), chr(39)+"Т+очно."+chr(39)),
    ("«Точно?»", "«Т+очно?»"),
    ("Нажми кнопку.", "Нажм+и кн+опку."),
    ("Подними трубку.", "Подним+и тр+убку."),
    ("Положи трубку.", "Полож+и тр+убку."),
    ("Повтори, пожалуйста.", "Повтор+и, пож+алуйста."),
    ("Рома, повтори.", "Р+ома, повтор+и."),
    ("Саша, повтори.", "С+аша, повтор+и."),
    ("Педиатр, регистратура, прививка, капельница.",
     "Педи+атр, регистрат+ура, прив+ивка, к+апельница."),
    ("Кружка для чая.", "Кр+ужка"),
    ("Руководитель кружка рисования.", "кружк+а"),
    ("Дай кружку воды.", "кр+ужку"),
    ("Подойди к школьному кружку.", "кружк+у"),
    ("Ирис вырос в саду.", "+Ирис"),
    ("Ирис к чаю.", "Ир+ис"),
    ("Кружка.", "Кружка."),
    ("Кружку.", "Кружку."),
    ("Ирис.", "Ирис."),
])
def test_exact_c21_lexical_and_local_homograph_fallback(raw,expected,accent):
    prepared=prepare_shtorm_text(raw)
    spoken=c21(raw)
    assert c21(prepared)==spoken
    assert prepare_shtorm_text(prepared)==prepared
    assert expected in spoken
    assert "\u0301" not in spoken
    for word in re.findall(r"[а-яА-ЯёЁ+]+",spoken):
        if "ё" in word.lower() or sum(c in "аеёиоуыэюя" for c in word.lower())<=1:
            assert "+" not in word


@pytest.mark.parametrize("raw,expected",[
    ("Ну, все готовы?", "Ну, все готовы?"),
    ("Ну все готовы?", "Ну все готовы?"),
    ("Ну, допустим, мы поиграем.", "Ну, доп+устим, мы поиграем."),
    ("Нет, дела не закончены.", "Нет, дел+а не закончены."),
    ("Да, не то слово!", "Да, не то слово!"),
    ("«Как дела?»", "«Как дел+а?»"),
    ("(Ты готов?)", "(Ты гот+ов?)"),
    ("Слово «кот»", "Слово «кот»."),
    ("Мишка сказал: «Точно!»", "М+ишка сказал: «Т+очно!»"),
    ("Точно! Ты угадал.", "Т+очно! Ты угадал."),
    ("Молодец!", "Молод+ец!"),
])
def test_authored_pauses_terminal_contour_and_no_wrong_yo(raw,expected,monkeypatch):
    monkeypatch.setattr(rs,"_get_ruaccent",lambda:None)
    assert c21(raw)==expected
    assert c21(prepare_shtorm_text(raw))==expected


def test_manual_stress_and_stock_provider_boundary(monkeypatch):
    monkeypatch.setattr(rs,"_get_ruaccent",lambda:None)
    # Do not silently overwrite an explicitly authored pronunciation.
    assert prepare_shtorm_text("Н+ажми кнопку.")=="Н+ажми кн+опку."
    assert prepare_shtorm_text("Саш+а, повтори.")=="Саш+а, повтор+и."
    # This controlled fallback is not suddenly added to stock Vox/Silero.
    assert prepare_vox_text("Точно!")=="Точно!"
    assert prepare_provider_tts_text("silero","Точно!")=="Точно!"
    assert prepare_vox_text("«Как дела?»")=="«Как дела́?»"


@pytest.mark.asyncio
async def test_actual_c21_provider_wire_and_clean_text_gate(configured, monkeypatch):
    # Existing real provider class and subprocess protocol fixture. Dummy
    # manifest/PCM only, no real model or child/private speech.
    monkeypatch.setattr(rs,"_get_ruaccent",lambda:None)
    provider,manifest,worker=configured("shtorm_ru")
    await provider.close()
    manifest_prompt(manifest,mode="continuation_only")
    provider=voice.create_experimental_tts_provider("shtorm_ru",manifest)
    observed=lambda:worker.with_suffix(".active").read_text().split(":",1)[1]
    raw="Нажми кнопку."
    try:
        # Exact terminal model string on direct / pre-normalized / native
        # wire; not just a helper assertion.
        for value in (raw,prepare_provider_tts_text("shtorm_ru",raw)):
            await provider.synthesize(value,72,lambda:False)
            assert observed()=="Нажм+и кн+опку."
        await provider.synthesize_stream_chunk("Точно!",73,lambda:False,first_chunk=True)
        assert observed()=="Т+очно."
        native=[c async for c in provider.synthesize_audio_stream(
            "«Точно!»",74,lambda:False,first_chunk=True)]
        assert native and observed()=="«Т+очно.»"
        # Full existing conversation path retains original clean semantics at
        # validator/UI chunk boundary; only actual provider's wire is stressed.
        source="Ирис вырос в саду."
        payload=json.dumps({"type":"say","text":source},ensure_ascii=False)
        engine=BoundedConversationEngine(_FakeProvider([payload]),provider,RVCProvider(),Sink(),
            config=S2SConfig(first_chunk_chars=128,max_chunk_chars=160),profile="mock",
            settings=Settings(profile="mock",voice_conversion="off"))
        gate=[]
        async def validate(text,**kwargs):
            gate.append(text)
            return ValidationDecision("allow",True,"ok",1.0,"test")
        monkeypatch.setattr(engine.response_validator,"validate",validate)
        context=ConversationContext("qa","canonical_product","bear_dialogue",("__all__",),(),7,120,2)
        result=await engine.run_text_turn("Давай поговорим.",context)
        assert result.fallback_reason is None and gate==[source] and result.chunks==(source,)
        assert observed()=="+Ирис вырос в саду."
        assert provider.worker_starts==1
    finally:
        await provider.close()
