"""Synthetic Shtorm protocol only: no model, microphone, live service or GPU."""
import asyncio, json, hashlib, sys, re
from pathlib import Path
import pytest
from app.foundation import experimental_voice as voice, russian_stress as rs
from app.foundation.config import Settings
from app.foundation.s2s import (BoundedConversationEngine, ConversationContext,
    MockPlaybackController, RVCProvider, S2SConfig, PCMPlaybackResult)
from app.foundation.validation import ValidationDecision
from test_experimental_voice import FAKE_WORKER
from test_json_first_chunk_streaming import _FakeProvider

@pytest.fixture
def endpoint(tmp_path, monkeypatch):
    entries = []
    roles = {role: tmp_path / role for role in ["model", "source", "reference"]}
    def add(role, name):
        path = roles[role] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        data = b"synthetic"
        path.write_bytes(data)
        entries.append(dict(root=role, path=name, bytes=len(data), sha256=hashlib.sha256(data).hexdigest()))
    for name in sorted(voice._VOX_FILES):
        add("model", name)
    add("source", "voxcpm/__init__.py")
    add("reference", "ref.wav")
    spec = dict(python=str(Path(sys.executable).resolve()), model_root=str(roles["model"]),
        source_root=str(roles["source"]), source_revision=voice._SOURCE_REVISIONS["shtorm_ru"],
        reference_audio=str(roles["reference"] / "ref.wav"), adapter_root=None, files=entries,
        limits={"startup_timeout_s": 3, "inference_timeout_s": 2})
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps(dict(schema_version=1, routes={"shtorm_ru":spec})))
    worker = tmp_path / "protocol_fixture.py"
    line = '    text = cmd["text"]'
    record = '\n    with Path(__file__).with_suffix(".observed").open("a") as out: print(json.dumps([cmd["op"],text]),file=out)'
    assert FAKE_WORKER.count(line) == 1
    code = FAKE_WORKER.replace(line, line + record)
    worker.write_text(code.replace('12000','240').replace('144001','2881').replace('144000','2880'))
    trace = worker.with_suffix(".observed")
    def observed():
        return [json.loads(row) for row in trace.read_text().splitlines()] if trace.exists() else []
    monkeypatch.setattr(voice, "_WORKER_SCRIPT", worker)
    monkeypatch.setattr(rs, "_get_ruaccent", lambda: None)
    return voice.create_experimental_tts_provider("shtorm_ru", manifest), observed

class Sink(MockPlaybackController):
    async def play_stream(self, chunks, *, on_chunk=None, owner_current=None):
        played = 0
        index = 0
        async for part in chunks:
            if callable(on_chunk):
                value = on_chunk(index, part)
                if asyncio.iscoroutine(value):
                    await value
            played += len(part.samples)
            index += 1
        assert played > 0
        return PCMPlaybackResult(0, played, True, True)

CASES = [
    ("Он взглянул.", "взглян+ул"),
    ("Лесной поэт.", "по+эт"),
    ("Он не проспит.", "просп+ит"),
    ("Все зависит от тебя.", "Всё зав+исит"),
    ("Мишка протер глаза.", "протёр глаз+а"),
    ("Чем дворцовый замок отличается от замка на двери?", "з+амок отличается от замк+а"),
    ("Вот замок.", "замок"),
    ("Как мне быть?", "Как мне"),
    ("Спит ёж.", "ёж"),
    ("Как ты сегодня?", "сегодня"),
    ("Сегодня мы увидим радугу.", "Сегодня"),
    ("Пришёл знакомый поэт.", "по+эт"),
    ("Дворцовый замок закрыли на замок.", "з+амок закр"),
    ("На двери замок.", "зам+ок"),
    ("Папа берет трубку.", "берёт"),
    ("Я взяла мою книгу.", "мо+ю"),
    ("Он пришел за мной.", "пришёл"),
    ("Мне грустно, я плачу.", "пл+ачу"),
    ("Я плачу за проезд.", "плач+у"),
    ("Сначала я поем, а потом мы поем песенку.", "поём песенку"),
    ("У нас дома есть игрушки.", "д+ома"),
    ("Из окна видны разноцветные дома.", "дом+а"),
]

@pytest.mark.asyncio
@pytest.mark.parametrize("pre", [False, True])
@pytest.mark.parametrize("source, expected", CASES)
async def test_wire(endpoint, monkeypatch, pre, source, expected):
    provider, observed = endpoint
    monkeypatch.setenv("MISHKA_STREAM_FIRST_JSON_CHUNK", "1")
    monkeypatch.setenv("MISHKA_PARALLEL_GPU_PRE_STREAM", "1" if pre else "0")
    payload = json.dumps(dict(type="say", text=source), ensure_ascii=False)
    engine = BoundedConversationEngine(_FakeProvider([payload]),provider,RVCProvider(),Sink(),
        config=S2SConfig(first_chunk_chars=128,max_chunk_chars=160),profile="mock",
        settings=Settings(profile="mock",voice_conversion="off"))
    gate=[]
    async def validate(text, **kwargs):
        if pre:
            for _ in range(160):
                if len(observed()) > 1:
                    break
                await asyncio.sleep(.005)
        gate.append([text, len(observed())])
        return ValidationDecision("allow",True,"ok",1.0,"test")
    monkeypatch.setattr(engine.response_validator, "validate", validate)
    context = ConversationContext("qa", "canonical_product", "bear_dialogue", ("__all__",), (), 7, 120, 2)
    try:
        direct = await provider.synthesize(source, 72, lambda: False)
        assert direct.sample_rate == 48000
        result = await engine.run_text_turn("Давай поговорим.", context)
        rows = observed()
        print("NWIRE=" + json.dumps(dict(source=source,pre=pre,gate=gate,requests=rows,
            fallback=result.fallback_reason),ensure_ascii=False))
        assert not result.fallback_reason
        # The conversation guard rewrites this generic question before speech.
        guard = source == "Как ты сегодня?"
        expected_gate = "Я слушаю. Можно начать с одного слова." if guard else source
        assert gate == [[expected_gate, 2 if pre else 1]]
        assert len(rows)==2 and rows[0][0]=="synthesize" and rows[1][0]=="synthesize_stream"
        if guard:
            assert rows[1][1].replace("+","") == expected_gate
        else:
            assert rows[0][1] == rows[1][1]
        assert expected in rows[0][1]
        assert not re.search(r"(?i)(к\+ак|мн\+е|в\+ы|\+ё|улица|этаж|проспект)",rows[1][1])
    finally:
        await provider.close()
