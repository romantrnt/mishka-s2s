"""Synthetic PCM onset probes; exercise real IPC/playback/game code, no model/device."""
from array import array
from types import SimpleNamespace
import numpy as np
import pytest

from app.foundation import c21_render, experimental_voice as voice, s2s
from app.foundation.game_presentation import GamePresentationMixin
from test_c21_pickup import synthetic, burst
from test_conditioning_recipe import manifest_prompt
from test_experimental_voice import configured, FAKE_WORKER
from test_c21_generated_playback_gain import native, output

# Stop/frication-shaped *synthetic* transients at different frequencies.
# These are not recordings or phoneme recognition tests.
SHAPES = [("к", 4000, 3), ("п", 500, 3), ("т", 6500, 3),
          ("с", 9000, 3), ("ш", 2600, 3)]


@pytest.mark.parametrize("kind,hz,ms", SHAPES)
def test_short_transient_prevents_false_pickup_attenuation(kind, hz, ms):
    source = synthetic()
    start = 25 * 48
    source[start:start+ms*48] += burst(ms, -48, hz) * np.hanning(ms*48).astype(np.float32)
    pcm = array("f", source)
    matched = c21_render.soften_lead_in(pcm)
    rms = lambda x: float(np.sqrt(np.mean(np.asarray(x)**2)))
    print(kind, "pickup window gain dB", round(20*np.log10(
        rms(pcm[start:start+ms*48])/rms(source[start:start+ms*48])), 2))
    assert not matched
    assert np.array_equal(pcm, source)  # Not 18 dB down.


@pytest.mark.parametrize("kind,hz,ms", SHAPES)
def test_natural_onset_is_not_faded_and_abrupt_edge_declicks_only_half_ms(kind,hz,ms):
    from app.foundation.voice_pipeline import declick_pcm_onset
    onset = burst(ms, -28, hz)
    source = tuple(onset.tolist()) + (0.,) * 120
    assert declick_pcm_onset(source, 48000) == source
    abrupt = (.12,) + source[1:]
    got = declick_pcm_onset(abrupt, 48000)
    assert len(got) == len(abrupt) and got[0] == 0.
    assert got[23:] == abrupt[23:]  # 24 samples <= 0.5 ms, no inserted pause.


def pcm_fixture(size):
    data = np.zeros(size, dtype=np.float32)
    data[:3*48] = burst(3, -28, 4000)
    # Interior transient right at actual provider's 400 ms reblock boundary.
    if size > 20000:
        data[19200:19200+3*48] = burst(3, -24, 6500)
    data[48*75:48*155] = burst(80, -13, 194)
    return data


def fixture_worker(worker, raw, interior, who):
    # Existing real subprocess header/identity validation and control flow.
    # Only replace the deterministic PCM fixture data; not the production worker.
    path = worker.with_suffix(".pcm")
    path.write_bytes(np.asarray(raw, dtype="<f4").tobytes())
    worker.with_suffix(".interior").write_bytes(np.asarray(interior, dtype="<f4").tobytes())
    worker.with_suffix(".who").write_bytes(np.asarray(who, dtype="<f4").tobytes())
    script = FAKE_WORKER
    choose = "Path(__file__).with_suffix('.interior' if text.replace('+','').lower().startswith('а ') else '.who' if text.replace('+','').lower().startswith('кто') else '.pcm').read_bytes()"
    replacements = {
        "for index in range(12):": (
            "payload="+choose+"\n"
            "        parts=[payload[i:i+48000] for i in range(0,len(payload),48000)]\n"
            "        for index in range(len(parts)):"),
        '"samples":12000,': '"samples":len(parts[index])//4,',
        'sys.stdout.buffer.write(struct.pack("<" + "f" * 12000, *([value] * 12000)))':
            'sys.stdout.buffer.write(parts[index])',
        '"frames":12,': '"frames":len(parts),',
        '144001 if text == "stream_bad_done" else 144000': 'len(payload)//4',
        'count = 1000000000 if text == "oversized" else (4 if text == "partial" else 2)':
            "payload="+choose+"; count=len(payload)//4",
        'else: sys.stdout.buffer.write(struct.pack("<ff",.25,-.25))':
            'else: sys.stdout.buffer.write(payload)',
    }
    for before, after in replacements.items():
        assert script.count(before) == 1
        script = script.replace(before, after)
    worker.write_text(script)


@pytest.mark.asyncio
@pytest.mark.parametrize("size", [12000, 48000], ids=["short-native-tail","native-reblock"])
async def test_actual_c21_provider_and_portaudio_write_preserve_start_and_joins(configured, native, size):
    raw = pcm_fixture(size)
    interior = raw.copy()
    interior[:3*48] = 0.
    pos = 19200 if size>20000 else 48*60
    interior[pos:pos+3*48] = burst(3, -28, 4000)
    # "А" precedes the consonant; interior /к/ is not an utterance onset.
    interior[:48*50] = burst(50, -13, 194)
    who = raw.copy()
    who[48*5:48*8] = burst(3, -28, 6500)
    provider, manifest, worker = configured("shtorm_ru")
    await provider.close()
    manifest_prompt(manifest, mode="continuation_only")
    fixture_worker(worker, raw, interior, who)
    provider = voice.create_experimental_tts_provider("shtorm_ru", manifest)
    try:
        # Full block and first/later semantic native requests use the same
        # exact sample order. Short result executes native EOF-tail path.
        direct = await provider.synthesize("Какой цвет…", 8, lambda: False)
        player = s2s.SoundDevicePlaybackController(leading_silence_ms=60, trailing_silence_ms=50,
            generated_gain=s2s.SoundDevicePlaybackController.C21_GENERATED_GAIN)
        player.active_token = 8
        lengths = []
        async def frames():
            for text, first_chunk in (("Какой цвет…", True),
                                      ("А какой цвет…", False), ("Кто…", False)):
                async for audio in provider.synthesize_audio_stream(
                        text, 8, lambda: False, first_chunk=first_chunk):
                    lengths.append(len(audio.samples))
                    yield audio
        result = await player.play_stream(frames())
        gain = np.float32(player.generated_gain)
        expected = np.r_[np.zeros(2880, np.float32), raw*gain,
                         interior*gain, who*gain, np.zeros(2400, np.float32)]
        actual = output(native)
        def db(actual, expected):
            return round(float(10*np.log10(np.sum(np.asarray(actual)**2) /
                                           np.sum(np.asarray(expected)**2))),2)
        print("size",size,"direct initial attack dB",db(direct.samples[:144],raw[:144]),
              "cold initial attack dB",db(actual[2880:2880+144],expected[2880:2880+144]),
              "interior attack dB",db(actual[2880+size+pos:2880+size+pos+144],
                                       expected[2880+size+pos:2880+size+pos+144]),
              "already active new semantic attack dB",db(actual[2880+2*size:2880+2*size+144],
                                                            expected[2880+2*size:2880+2*size+144]))
        assert np.array_equal(direct.samples, raw)
        assert result.completed and len(native) == 1
        assert np.array_equal(actual, expected)
        assert result.written_samples == 3*len(raw)
        assert sum(lengths) == 3*len(raw)
        assert len(lengths) == (3 if size==12000 else 9)
        assert player.last_stream_stats["device_written_samples"] == len(expected)
        assert player.last_stream_stats["underflow_writes"] == 0
        assert native[0].options["latency"] == .1  # unchanged request
        assert provider.worker_starts == 1
    finally:
        await provider.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("rate", [24000, 48000])
async def test_real_game_stream_keeps_weak_consonant_and_every_subsequent_frame(rate):
    # 80ms exact zero, 40ms quiet activity below legacy .0015, silence,
    # then a loud vowel. Legacy threshold trims the quiet segment away.
    t = np.arange(round(rate*.04)) / rate
    quiet = .001*np.sin(2*np.pi*3000*t)
    seconds = (np.zeros(round(rate*.08)), quiet, np.zeros(round(rate*.02)),
               .1*np.sin(2*np.pi*194*np.arange(round(rate*.12))/rate),
               np.zeros(round(rate*.02)))
    first = tuple(np.concatenate(seconds).astype(np.float32).tolist())
    later = tuple((.01*np.sin(2*np.pi*3800*np.arange(round(rate*.04))/rate)).astype(np.float32).tolist())
    h = GamePresentationMixin()
    segments = [("Какой?", (1,), None), ("Потом?", (2,), None)]
    class TTS:
        provider_name = "shtorm_ru"
        async def synthesize_audio_stream(self, text, token, cancelled, first_chunk):
            assert first_chunk and not cancelled()
            yield s2s.AudioChunk(first,rate,token)
            yield s2s.AudioChunk(later,rate,token)
    h.bounded_s2s = SimpleNamespace(tts=TTS(),voice_mode="off")
    h.canonical_runtime = SimpleNamespace(sessions={})
    h._session_epochs = {}
    h._game_prompt_segments = lambda effect: segments
    async def prewarm(*args): pass
    async def validate(*args): return segments,None
    h._await_or_cancel_game_prewarm = prewarm
    h._validate_game_segments = validate
    h._register_audio_lease = lambda *a,**k: None
    h._get_cached_game_chunk = lambda text: None
    cache=[]
    h._put_cached_game_chunk = lambda text,chunk: cache.append(chunk)
    captured=[]
    h.audio = SimpleNamespace(play_pcm_stream_owned=lambda handle,stream,**k:captured.append(stream))
    assert await h._stream_game_prompt("synthetic-session", {"playback_lease":"lease",
        "content_id":"GAME_PROMPT"}, 8, lambda:True)
    result = [row async for row in captured[0]]
    ref = await h._to_24k_chunk(s2s.AudioChunk(first,rate,8),8,lambda:True,pad_s=0)
    ref_later = await h._to_24k_chunk(s2s.AudioChunk(later,rate,8),8,lambda:True,pad_s=0)
    onset = next(i for i,v in enumerate(ref.samples) if v != 0.)
    start = max(0,onset-600)
    # Removing exact digital silence only; no attenuation, no internal fade.
    expected = ref.samples[start:]
    old_onset=next(i for i,v in enumerate(ref.samples) if abs(v)>=.0015)
    removed = len(ref.samples)-len(result[0][0].samples)
    print("game",rate,"first nonzero ms",round(onset/24,3),"removed ms",round(removed/24,3),
          "weak interval cut ms",round(max(0,removed-onset)/24,3))
    assert onset >= 1800 and start > 1000
    assert len(result)==6
    for i,button in ((0,1),(3,2)):
        assert result[i][0].samples == expected and result[i][1] == (button,)
        assert result[i+1][0].samples == ref_later.samples and result[i+1][1] is None
        assert result[i+2][0].samples == (0.,)*2640
        assert cache[i//3].samples == expected+ref_later.samples+(0.,)*2640
    assert old_onset-600 >= onset+24*20  # original trim removes >20ms of actual weak PCM

@pytest.mark.asyncio
async def test_real_name_splice_preserves_generated_question_attack_and_recorded_pause():
    from app.foundation.name_audio import _render_recorded_slot
    raw = pcm_fixture(12000)
    # Use a fictitious synthetic name segment and public prompted text.
    name = s2s.AudioChunk((.12,)*4800,48000,8)
    calls=[]
    async def synthesize(text):
        calls.append(text)
        return s2s.AudioChunk(tuple(raw.tolist()),48000,8)
    audio, route = await _render_recorded_slot("Привет, {name}! Какой цвет?",name,None,synthesize)
    assert route == "recorded_name_spliced"
    assert calls == ["Привет,", "! Какой цвет?"]
    out = np.asarray(audio.samples, dtype=np.float32)
    suffix = out[-len(raw):]
    attack_loss = float(10*np.log10(np.sum(suffix[:144]**2)/np.sum(raw[:144]**2)))
    print("recorded-name generated question attack dB",round(attack_loss,2))
    assert np.array_equal(out[:144],raw[:144])
    assert np.array_equal(suffix,raw)
    # Original 35ms join and >=140ms quiet boundary still exist; the
    # recorded clip's original 12ms fade is not changed.
    recorded = out[len(raw)+1680:len(raw)+1680+4800]
    assert len(recorded)==4800 and recorded[0] < recorded[575]
    assert recorded[-1] < recorded[-576]
    tail_quiet = len(out) - len(raw) - (len(raw)+1680+4800)
    assert 48000*.139 <= tail_quiet <= 48000*.141
