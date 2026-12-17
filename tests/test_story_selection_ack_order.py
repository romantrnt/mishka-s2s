"""Physical HID and existing light projection; synthetic providers only."""
import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from app.foundation.input_adapters import KeyboardHIDInputAdapter
from app.foundation.lighting import BUTTON_FILL_ELEMENTS, BUTTON_DIGIT_ELEMENTS
from app.foundation.personal_story import STORY_ID
from app.foundation.public_menu_audio import enable_public_menu_audio_cache
from app.foundation.s2s import AudioChunk
from test_panel_session_actions import PanelStand
from test_personal_story_service import engine


async def opening(path, provider):
    h = PanelStand(path)
    fixture = engine('3-5')
    h.provider = fixture.llm
    h.provider.supports_full_story = provider == 'ok'
    h.provider.n = 0
    actual = h.provider.stream_story

    async def count_generation(*args):
        h.provider.n += 1
        async for draft in actual(*args):
            yield draft
    h.provider.stream_story = count_generation
    async def synth(text, token, cancelled):
        if h.state and h.state.mode in {'personal_story_generating', 'personal_story_playing'}:
            return await fixture.tts.synthesize(text, token, cancelled)
        return AudioChunk((.12, -.12) * 2400, 24000, token)
    bounded = h.app.bounded_s2s
    bounded.llm, bounded.tts, bounded.voice = h.provider, SimpleNamespace(synthesize=synth), fixture.voice
    bounded.response_validator = fixture.response_validator
    h.played, h.streams = [], {}
    enable_public_menu_audio_cache(h.app)
    h.app.audio.play_pcm_owned = lambda handle, audio: h.played.append(handle.response_id)
    def capture(handle, stream, **kw):
        h.played.append(handle.response_id)
        h.streams[handle.playback_id] = (stream, kw.get('on_cue'))
    h.app.audio.play_pcm_stream_owned = capture
    from app.foundation.canonical_contract import SILENT_HOLD_SECONDS
    await h.edge(6)
    await h.harness.advance(SILENT_HOLD_SECONDS)
    await h.app.flush_silent_hold_timers()
    await h.edge(6, 'release')
    await h.simulator.action({'action': 'handset', 'state': 'up'})
    await drain(h)
    return h


def owner(h):
    return dict(h.app._active_audio.get('stand', {}))


async def drain(h):
    for _ in range(10):
        lease = owner(h)
        if not lease:
            return
        held = h.streams.pop(lease['playback_id'], None)
        if held:
            stream, cue = held
            async for _, mark in stream:
                if cue:
                    cue(mark)
        await h.done(lease)
    raise AssertionError('simulated playback did not settle')
from test_hid_dispatch_races import settle_physical_inputs


async def wait_for(predicate):
    async def ready():
        while not predicate():
            await asyncio.sleep(.002)
    await asyncio.wait_for(ready(), 2)


@asynccontextmanager
async def chooser(tmp_path, *, provider='ok', held_cleanup=True):
    h = await opening(tmp_path, provider)
    s, clock = h.stand, h.harness.clock
    sid = 'stand'
    s._admits_physical_users = lambda: True
    s._physical_loop = asyncio.get_running_loop()
    s._hid_generation = 1
    hid = KeyboardHIDInputAdapter('/fixture-only', lambda event: s._on_physical_input(event, 1))
    # Track actual lighting calls without replacing the lighting procedure.
    acks = []
    ack = h.app.led.start_selection_ack
    def observe(button, *args, **kwargs):
        frame = ack(button, *args, **kwargs)
        acks.append((button, dict(h.app.led.output.snapshot())))
        return frame
    h.app.led.start_selection_ack = observe
    cancelled, cleanup_release = asyncio.Event(), asyncio.Event()
    render_entered, render_release = asyncio.Event(), asyncio.Event()
    render_calls = []
    tts = h.app.bounded_s2s.tts.synthesize
    async def synth(text, *args, **kwargs):
        if h.state and h.state.active_audio_id in {'PERSONAL_STORY_TOPIC', 'DIALOGUE_FINISH'}:
            render_calls.append(h.state.active_audio_id)
            render_entered.set()
            await render_release.wait()
        return await tts(text, *args, **kwargs)
    h.app.bounded_s2s.tts.synthesize = synth
    def edge(button, value):
        clock.advance(.045)
        hid.feed_key(button+1, value, timestamp=clock.now())
    async def tap(button):
        edge(button, 1)
        await asyncio.sleep(.003)
        edge(button, 0)
        await settle_physical_inputs(s)
    async def previous_job():
        # Retire an owned asyncio decoder/turn with an asynchronous teardown.
        # Real cancel_session() awaits this task; no fake app orchestration.
        try:
            await asyncio.Future()
        except asyncio.CancelledError:
            cancelled.set()
            await cleanup_release.wait()
    job = None
    try:
        await tap(3)
        await drain(h)
        assert h.state.mode == 'personal_story_theme' and h.state.scene_menu_phase in {'ready', 'repeat_listen'}
        if held_cleanup:
            job = asyncio.create_task(previous_job())
            await asyncio.sleep(0)
            h.app.bounded_s2s.active_tasks[sid] = job
        yield SimpleNamespace(h=h, s=s, clock=clock, hid=hid, acks=acks, edge=edge, tap=tap,
            cancelled=cancelled, cleanup_release=cleanup_release, render_entered=render_entered,
            render_release=render_release, render_calls=render_calls)
    finally:
        cleanup_release.set()
        render_release.set()
        if job:
            if not job.done() and not cancelled.is_set():
                job.cancel()
            await asyncio.gather(job, return_exceptions=True)
        await settle_physical_inputs(s)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('provider', ['ok', 'off'])
async def test_accepted_story_press_acks_during_old_audio_cleanup(tmp_path, provider):
    async with chooser(tmp_path, provider=provider) as c:
        c.edge(6, 1)
        await asyncio.wait_for(c.cancelled.wait(), .65)
        expected = 'PERSONAL_STORY_TOPIC' if provider=='ok' else 'DIALOGUE_FINISH'
        assert c.h.state.active_audio_id == expected
        assert not c.render_entered.is_set()
        assert len(c.acks) == 1, ('canonical choice already accepted; first light ack still missing', expected)
        btn, frame = c.acks[0]
        assert btn == 6 and frame[str(BUTTON_FILL_ELEMENTS[6])] == 1
        assert frame[str(BUTTON_DIGIT_ELEMENTS[7][1])] == 0
        c.cleanup_release.set()
        await asyncio.wait_for(c.render_entered.wait(), .65)
        assert len(c.acks) == 1
        c.render_release.set()
        await settle_physical_inputs(c.s)
        c.edge(6, 0)
        await settle_physical_inputs(c.s)
        assert owner(c.h).get('content_id') == expected


@pytest.mark.asyncio
async def test_story_taps_during_unfinished_question_never_replace_the_cue(tmp_path):
    async with chooser(tmp_path, held_cleanup=False) as c:
        c.edge(6, 1)
        await asyncio.wait_for(c.render_entered.wait(), .65)
        lease = c.h.state.playback_lease
        c.edge(6, 0)
        for _ in range(40):
            c.edge(6, 1)
            await asyncio.sleep(.003)
            c.edge(6, 0)
            await asyncio.sleep(.003)
        assert c.h.state.playback_lease == lease
        assert len(c.acks) == 1 and c.render_calls == ['PERSONAL_STORY_TOPIC']
        assert c.h.provider.n == 0
        c.render_release.set()
        await settle_physical_inputs(c.s)
        assert c.h.played.count('PERSONAL_STORY_TOPIC') == 1


@pytest.mark.asyncio
@pytest.mark.parametrize('end', ['back', 'hangup'])
async def test_old_story_topic_cleanup_cannot_replay_ack_after_physical_end(tmp_path, end):
    async with chooser(tmp_path) as c:
        c.edge(6, 1)
        await asyncio.wait_for(c.cancelled.wait(), .65)
        c.edge(6, 0)
        if end == 'back':
            c.edge(7, 1)
            await wait_for(lambda: c.h.state and c.h.state.mode == 'root_menu')
            c.edge(7, 0)
        else:
            c.hid.feed_key(57, 1, timestamp=c.clock.now())
            await wait_for(lambda: not c.h.state or c.h.state.handset == 'down')
        already_acked = len(c.acks)
        c.cleanup_release.set()
        c.render_release.set()
        await settle_physical_inputs(c.s)
        assert len(c.acks) == already_acked
        assert 'PERSONAL_STORY_TOPIC' not in c.h.played and STORY_ID not in c.h.played
        assert c.h.provider.n == 0
        if end == 'back':
            await c.tap(3)
            await drain(c.h)
            await c.tap(6)
            assert len(c.acks) == already_acked + 1
            assert c.h.played.count('PERSONAL_STORY_TOPIC') == 1


@pytest.mark.asyncio
async def test_first_story_press_not_silent_during_native_asr_teardown(tmp_path):
    """Create the preceding owned recognition from actual post-AEC frame ingress."""
    from dataclasses import replace
    from app.foundation.s2s import EnergyVADAdapter, STTResult
    from test_headless_capture_discontinuity import Frontend, frames

    async with chooser(tmp_path, held_cleanup=False) as c:
        h, stand = c.h, c.s
        remote, old_mode = stand.remote_devices, stand.hardware_mode
        stand.remote_devices = None
        stand.hardware_mode = 'physical'
        stand.native_echo = Frontend()
        stand._headless_audio_status = {'state': 'active'}
        stand._headless_audio_queue = asyncio.Queue(maxsize=64)
        frontend = h.app.s2s_audio
        frontend.config = replace(frontend.config, vad_threshold=.45, vad_continue_threshold=.28,
            vad_silence_ms=250, min_speech_ms=200, max_speech_ms=12000, max_buffer_seconds=15)
        frontend.vad = EnergyVADAdapter()
        decoding, cancelled = asyncio.Event(), asyncio.Event()
        permit_close = asyncio.Event()
        seen, results = [], []
        async def observe(_, result):
            results.append(result['reason'])
        class Recognizer:
            async def transcribe(self, chunk, cancelled_fn):
                seen.append(len(chunk.samples))
                decoding.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    cancelled.set()
                    await permit_close.wait()
                    return STTResult('Хочу сказку про белую сову', .99, 0.)
        frontend.recognizer = Recognizer()
        h.app.audio_update_hook = observe
        worker = asyncio.create_task(stand._headless_audio_worker())
        try:
            assert stand._headless_audio_accepting()
            await frames(stand, .125, 22)
            await frames(stand, 0., 27)
            await asyncio.wait_for(decoding.wait(), .65)
            c.edge(6, 1)
            await asyncio.wait_for(cancelled.wait(), .65)
            assert seen[0] >= 512*15
            assert h.state.active_audio_id == 'PERSONAL_STORY_TOPIC'
            assert not c.render_entered.is_set()
            assert len(c.acks) == 1, 'native decoder cancellation still blocks canonical feedback'
            permit_close.set()
            await asyncio.wait_for(c.render_entered.wait(), .65)
            c.render_release.set()
            c.edge(6, 0)
            await settle_physical_inputs(stand)
            assert owner(h).get('content_id') == 'PERSONAL_STORY_TOPIC'
            assert h.provider.n == 0 and 'personal_story_ready' not in results
        finally:
            permit_close.set()
            c.render_release.set()
            await settle_physical_inputs(stand)
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            stand.native_echo = None
            stand.remote_devices, stand.hardware_mode = remote, old_mode
