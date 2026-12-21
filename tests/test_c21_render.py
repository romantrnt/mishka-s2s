"""Synthetic CPU tests for the last C21 boundary. No voice assets or audio devices."""
import asyncio
from array import array

import numpy as np
import pytest

from app.foundation import c21_render as render
from app.foundation import experimental_voice as voice
from app.foundation.s2s import prepare_provider_tts_text
from test_conditioning_recipe import manifest_prompt
from test_experimental_voice import configured


@pytest.mark.parametrize("written,spoken", [
    ("Сег+одня пог+ода.", "Сев+одня пог+ода."),
    ("Чег+о сег+одня х+очешь?", "Чев+о сев+одня х+очешь?"),
    ("У моег+о и твоег+о.", "У моев+о и твоев+о."),
    ("Нет никог+о? Для своег+о!", "Нет ников+о? Для своев+о!"),
    ("Взял ег+о у нег+о.", "Взял ев+о у нев+о."),
    ("У как+ого дракона?", "У как+ово дракона?"),
    ("Ког+о-то не видно.", "Ков+о-то не видно."),
    ("СЕГ+ОДНЯШНЕГО", "СЕВ+ОДНЯШНЕВО"),
    ("П+ервого м+ая", "П+ервово м+ая"),
    ("двадцать шест+ого г+ода", "двадцать шест+ово г+ода"),
    ("Как мн+ого, д+орого и стр+ого.", "Как мн+ого, д+орого и стр+ого."),
    ("Ит+ого. О-г+о! Л+его! Флам+инго.", "Ит+ого. О-г+о! Л+его! Флам+инго."),
    ("Лёша, нажм+и од+ин раз.", "Лёша, нажм+и од+ин раз."),
    ("Берёт син+ий бер+ет.", "Берёт син+ий бер+ет."),
    ("Письмо_его, ego123, ничего2", "Письмо_его, ego123, ничего2"),
])
def test_only_the_voice_wire_gets_the_expected_pronunciation(written, spoken):
    assert render.c21_spelling(written) == spoken
    assert render.c21_spelling(spoken) == spoken
    assert len(written.encode()) == len(spoken.encode())


def signal(ms, frequency=197, amplitude=.27):
    t = np.arange(48 * ms, dtype=np.float32) / render.RATE
    return (amplitude * np.sin(2 * np.pi * frequency * t)).astype(np.float32)


def silence(ms):
    return np.zeros(ms * 48, np.float32)


@pytest.mark.parametrize("pulse,rest", [(45, 25), (55, 5), (70, 155), (5, 0)])
def test_only_the_final_isolated_noise_is_muted_without_shifting_phrases(pulse, rest):
    spoken = np.r_[signal(710), silence(120), signal(70, 120), signal(200)]
    source = np.r_[spoken, silence(170), signal(pulse, 120), silence(rest)]
    pcm = array('f', source)
    assert render.clean_terminal(pcm)
    assert len(pcm) == len(source)
    assert np.array_equal(pcm[:len(spoken)], spoken)
    assert not np.any(pcm[len(spoken):])


@pytest.mark.parametrize("tail", [
    np.r_[silence(300), signal(125, 120)],
    np.r_[silence(160), signal(55, 1900), silence(80)],
    np.r_[silence(60), signal(65, 120), silence(80)],
    np.r_[silence(130), signal(70, 120), signal(90, 750)],
    np.r_[silence(140), signal(70, 120, .001), silence(120)],
    np.r_[silence(150), signal(25, 360), silence(40)],
    np.r_[silence(170), signal(60, 120), silence(450)],
    np.r_[signal(100), silence(500)],
    silence(400),
])
def test_consonants_release_pauses_breaths_and_sustained_voices_survive(tail):
    x = np.r_[signal(550), tail]
    before = x.copy()
    assert not render.clean_terminal(x)
    assert np.array_equal(x, before)


@pytest.mark.parametrize("duration", [240, 320, 400, 625])
@pytest.mark.parametrize("trailing", [.0016, .0020])
def test_short_low_bump_before_a_quiet_decoder_residue(duration, trailing):
    source = np.r_[signal(750), silence(230), signal(85, 124), silence(75),
                   signal(35, 1752, trailing), silence(20)]
    whole, part = source.copy(), source[-duration * 48:].copy()
    prefix = source[:-len(part)].copy()
    assert render.clean_terminal(whole)
    assert render.clean_terminal(part, prefix)
    assert np.array_equal(whole, np.r_[prefix, part])
    assert len(whole) == len(source) and np.array_equal(whole[:970 * 48], source[:970 * 48])
    assert not np.any(whole[980 * 48:])


@pytest.mark.parametrize("before,ms,freq,after,trail", [
    (40, 85, 124, 35, .0016),    # no preceding pause
    (230, 105, 124, 35, .0016),  # sustained voicing
    (230, 85, 820, 35, .0016),   # consonant or breath
    (230, 85, 124, 35, .0035),   # a second sound above the residual floor
    (230, 65, 124, 75, .0016),   # sustained quiet release
    (230, 85, 124, 35, .13),     # a real following syllable
    (230, 5, 124, 35, .0016),    # not an end-of-buffer click
])
def test_do_not_trim_a_legitimate_sound_just_because_it_is_followed_by_noise(before, ms, freq, after, trail):
    waveform = np.r_[signal(620), silence(before), signal(ms, freq), silence(55),
                     signal(after, 1450, trail), silence(20)]
    original = waveform.copy()
    assert not render.clean_terminal(waveform)
    assert np.array_equal(original, waveform)


@pytest.mark.parametrize("rest", [25, 35, 45])
def test_skip_only_one_quiet_fragment_and_never_change_a_previous_block(rest):
    # Once a candidate turns out to be another soft residue, stop. Two
    # separate quiet sounds are not evidence about an earlier sound.
    source = np.r_[signal(625), silence(200), signal(50, 119), silence(30),
                   signal(15, 390, .0017), silence(rest), signal(20, 1240, .0019)]
    original = source.copy()
    assert not render.clean_terminal(source)
    assert np.array_equal(original, source)
    prefix = np.r_[signal(610), silence(240), signal(55, 118)].astype(np.float32)
    old = prefix.copy()
    partial = np.r_[silence(85), signal(25, 1200, .0017), silence(30)]
    assert not render.clean_terminal(partial, prefix) and np.array_equal(old, prefix)


@pytest.mark.parametrize("terminal_ms", [240, 253, 320, 400, 537])
@pytest.mark.parametrize("rest,expected", [(155, True), (215, False)])
def test_native_only_uses_the_same_terminal_window_as_a_whole_utterance(terminal_ms, rest, expected):
    source = np.r_[signal(1400), silence(180), signal(70, 120), silence(rest)]
    whole = source.copy()
    part = source[-terminal_ms * 48:].copy()
    prefix = source[:-len(part)]
    assert render.clean_terminal(whole) is expected
    assert render.clean_terminal(part, prefix) is expected
    assert np.array_equal(np.r_[prefix, part], whole)


@pytest.mark.asyncio
@pytest.mark.parametrize('continuation', [True, False])
@pytest.mark.parametrize('with_noise', [False, True])
async def test_full_block_and_native_worker_receive_the_same_text_and_deliver_same_pcm(
        configured, continuation, with_noise):
    provider, manifest, worker = configured('shtorm_ru')
    await provider.close()
    manifest_prompt(manifest, mode='continuation_only' if continuation else None)
    provider = voice.create_experimental_tts_provider('shtorm_ru', manifest)
    # 12 increments of 250 ms. The unwanted low pulse begins 225 ms before EOF.
    # An unfinished sentence and its legitimate internal rest must survive.
    original = np.r_[signal(1100), silence(300), signal(1200), silence(175),
                     signal(60, 120), silence(165)]
    if with_noise:
        original[-55 * 48:-20 * 48] = signal(35, 1752, .0018)
    assert len(original) == 144000
    worker.with_suffix('.samples').write_bytes(original.astype('<f4').tobytes())
    source = worker.read_text().replace(
        '    text = cmd["text"]',
        '    text = cmd["text"]\n    data = Path(__file__).with_suffix(".samples").read_bytes()')
    source = source.replace('struct.pack("<" + "f" * 12000, *([value] * 12000))',
                            'data[index*48000:(index+1)*48000]')
    source = source.replace('else 2)\n    header({"op":"audio"', 'else 144000)\n    header({"op":"audio"')
    source = source.replace('struct.pack("<ff",.25,-.25)', 'data')
    worker.write_text(source)
    phrase = "Сегодня для моего друга."
    prepared = prepare_provider_tts_text("shtorm_ru", phrase)
    assert "сегодня" in prepared.lower().replace("+", "")
    try:
        whole = await provider.synthesize(prepared, 21, lambda: False)
        block = await provider.synthesize_stream_chunk(prepared, 22, lambda: False, first_chunk=True)
        stream = [ch async for ch in provider.synthesize_audio_stream(
            prepared, 23, lambda: False, first_chunk=True)]
        assert len(stream[0].samples) == 19200
        assert all(ch.token == 23 for ch in stream)
        samples = np.concatenate([ch.samples for ch in stream])
        assert np.array_equal(samples, whole.samples)
        assert np.array_equal(samples, block.samples)
        assert len(samples) == len(original)
        assert np.array_equal(samples[250:2600*48], original[250:2600*48])
        assert bool(np.any(samples[2700*48:])) is not continuation
        wire = worker.with_suffix(".active").read_text().split(":", 1)[1]
        assert ("севодня" if continuation else "сегодня") in wire.lower().replace("+", "")
        assert ("моево" if continuation else "моего") in wire.lower().replace("+", "")
        assert provider.worker_starts == 1
        it = provider.synthesize_audio_stream(prepared, 24, lambda: False, first_chunk=True)
        await anext(it)
        await it.aclose()
        await asyncio.wait_for(provider.wait_for_idle(lambda: False), 4)
        assert (await provider.synthesize(prepared, 25, lambda: False)).token == 25
        assert provider.worker_starts == 1
    finally:
        await provider.close()
