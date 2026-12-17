"""Offline: one short synthetic recording and one stateless delegate per turn."""
import json

import pytest

from app.foundation.name_audio import NameAudioRegistry, VisitNameTTSProvider
from app.foundation.private_welcome import valid_name, valid_pcm
from app.foundation.s2s import AudioChunk
from test_demo_personalization import pack


class Registry:
    def __init__(self, pack):
        self.pack, self.reads = pack, 0

    def resolve(self, name, *, case):
        self.reads += 1
        return self.pack.resolve(name, case=case)


class Delegate:
    provider_name = "mock"

    def __init__(self):
        self.requests = []

    async def synthesize(self, text, token, cancelled):
        self.requests.append(("full", text))
        return AudioChunk((.1,) * 480, 24000, token)

    async def synthesize_stream_chunk(self, text, token, cancelled, *, first_chunk):
        self.requests.append(("chunk", text))
        return AudioChunk((.1,) * 480, 24000, token)

    async def synthesize_audio_stream(self, text, token, cancelled, *, first_chunk):
        self.requests.append(("native", text))
        for i in range(2):
            yield AudioChunk((.1,) * 240, 24000, token)


async def render(provider, route, text, cancelled=lambda: False):
    if route == "native":
        return [c async for c in provider.synthesize_audio_stream(text, 15, cancelled)]
    func = provider.synthesize_stream_chunk if route == "chunk" else provider.synthesize
    return [chunk] if (chunk := await func(text, 15, cancelled)) is not None else []


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["full", "chunk", "native"])
@pytest.mark.parametrize("text,reads,expected", [
    ("Привет, Саша!", 1, True),
    ("Саша, давай поиграем!", 1, True),
    ("Саша!", 1, True),
    ("Я здесь, Саша. Давай играть!", 1, True),
    ("Давай поиграем!", 0, False),
    ("Мы с Сашей нарисуем кота.", 0, False),
    ("Саша или Саша?", 0, False),
    ("Пусть Саша‐Мария начнёт.", 0, False),
    ("Пусть Саша‑Мария начнёт.", 0, False),
    ("Привет, Саша! {name}", 0, False),
])
async def test_resolve_only_a_real_slot(tmp_path, route, text, reads, expected):
    delegate = Delegate()
    registry = Registry(pack(tmp_path))
    observed = []
    adapter = VisitNameTTSProvider(delegate, "Саша", registry, observe=observed.append)
    assert not registry.reads
    chunks = await render(adapter, route, text)
    assert registry.reads == reads
    assert chunks and all(valid_pcm(c) and c.token == 15 for c in chunks)
    if expected:
        assert observed == ["recorded_name_spliced"]
        assert len(chunks) == 1 and len(chunks[0].samples) >= 2400
        assert all("Саша" not in t for _, t in delegate.requests)
    else:
        assert not observed and delegate.requests == [("native" if route == "full" else route, text)]
        assert len(chunks) == (2 if route == "native" else 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["full", "chunk", "native"])
async def test_cancelled_or_unavailable_slot_does_not_own_the_stream(tmp_path, route):
    delegate = Delegate()
    registry = Registry(pack(tmp_path))
    adapter = VisitNameTTSProvider(delegate, "Саша", registry)
    assert not await render(adapter, route, "Привет, Саша!", lambda: True)
    assert not registry.reads and not delegate.requests
    assert len(await render(adapter, route, "Привет, Саша!")) == 1
    assert registry.reads == 1
    # Simulate a replacement between turns. Never reuse unverified bytes.
    (tmp_path / "name.wav").write_bytes(b"bad")
    delegate.requests.clear()
    chunks = await render(adapter, route, "Привет, Саша!")
    assert registry.reads == 2
    assert delegate.requests == [("native" if route == "full" else route, "Привет, Саша!")]
    assert sum(len(c.samples) for c in chunks) == 480


@pytest.mark.asyncio
@pytest.mark.parametrize("separator", ["-", "‐", "‑"])
async def test_whole_joined_name_across_asr_and_pack(tmp_path, separator):
    registry = pack(tmp_path)
    data = json.loads(registry.manifest_path.read_text())
    data["entries"][0]["key"] = "Али-Муса"
    registry.manifest_path.write_text(json.dumps(data))
    registry = NameAudioRegistry(registry.manifest_path)
    joined = "Али" + separator + "Муса"
    assert valid_name(joined) and registry.validate().ok
    assert registry.resolve(joined) and not registry.resolve("Али")
    for bad in [separator + "Али", "Али" + separator, separator * 2,
                "Али" + separator * 2 + "Муса", "Али " + separator + "Муса"]:
        assert not valid_name(bad)
    adapter = VisitNameTTSProvider(Delegate(), joined, registry)
    chunks = await render(adapter, "native", "Привет, Али-Муса!")
    assert len(chunks) == 1 and len(chunks[0].samples) > 2400


@pytest.mark.parametrize("bad", [None, "{}", "[]", "{", '{"entries":[]}'])
def test_no_entries_is_not_a_good_inventory(tmp_path, bad):
    path = tmp_path / "manifest.json"
    if bad is not None:
        path.write_text(bad)
    assert not NameAudioRegistry(path).validate().ok


def test_rejected_entries_are_counted_not_enumerated(tmp_path):
    r = pack(tmp_path)
    data = json.loads(r.manifest_path.read_text())
    data["entries"].extend([None, {"key": "Пример", "file": "../no.wav"}, {},
                            {"key": ["bad"], "file": "name.wav"}])
    r.manifest_path.write_text(json.dumps(data))
    r = NameAudioRegistry(r.manifest_path)
    stats = r.validate()
    assert (stats.total_entries, stats.rejected_entries, stats.valid_entries) == (5, 4, 1)
    assert not stats.ok and r.resolve("Саша") and not r.resolve("Пример")
