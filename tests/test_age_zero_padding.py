"""Direct PCM transport: a completed age question may have zero-only padding.

Small nonzero prefixes stay bound to the earlier, safety-only owner. Do not
infer a free microphone from RMS, timing or an unfinished VAD frame.
"""
import pytest

from app.foundation.s2s import STTResult
from test_name_initial_quiet import bind, cursor, drain
from test_name_hint_capture_continuity import name_capture


@pytest.mark.asyncio
@pytest.mark.parametrize('prefix', [
    (), (0.,), (0.,) * 341, (-0.,) * 511, (0.,) * 512, (0.,) * 9216,
    (.001,), (.001,) * 341, (.001,) * 511, (.001,) * 9216,
    (0.,) * 511 + (.00001,), (0.,) * 512 + (-.00001,), (.125,) * 4096,
], ids=['no-padding', 'one-zero', 'browser-zero', 'partial-zero', 'aligned-zero', 'long-zero',
        'one-quiet', 'browser-quiet', 'partial-quiet', 'long-quiet', 'last-quiet',
        'pending-quiet', 'speech-underway'])
@pytest.mark.parametrize('reply,alert', [
    ('Мне шесть', None), ('Мне нужна помощь', 'help_requested'),
    ('Мне трудно дышать', 'urgent_safety'),
])
async def test_direct_age_only_zeros_are_not_an_answer(prefix, reply, alert):
    async with name_capture(hint=False) as (h, stand, decoded):
        bind(h, stand)
        await h.complete()
        await h.button(7)
        await h.release(7)
        cursor(h, stand)
        assert h.state.mode == 'exhibition_age_prompt'
        app, sid = h.app, h.sid

        async def feed(samples):
            h.seq = max(h.seq, app.sessions.get(sid).last_sequence) + 1
            await app.receive_audio_async(sid, samples, h.seq, wait_for_turn=False)

        class Recognizer:
            async def transcribe(self, audio, cancelled):
                decoded.append(sum(sample == .5 for sample in audio.samples))
                return STTResult(reply, .94, 0.)

        app.s2s_audio.recognizer = Recognizer()
        if prefix:
            await feed(prefix)
            await drain(h)
            assert not decoded
        cursor(h, stand)
        await h.complete()
        cursor(h, stand)
        assert h.state.mode == 'exhibition_age_selection'
        await feed((.5,) * 6144)
        await feed((0.,) * 12288)  # include a full VAD window past the endpoint
        await drain(h)
        assert decoded == [6144]
        assert h.state.support_alert_kind == alert
        assert h.state.display_name is None and h.state.pending_name is None
        if alert:
            assert h.state.mode == 'safety_stop' and h.state.age_years is None
        elif any(prefix):
            assert h.state.mode == 'exhibition_age_selection' and h.state.age_years is None
        else:
            assert h.state.mode == 'exhibition_age_complete' and h.state.age_years == 6
