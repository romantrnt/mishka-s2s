"""Interruption needs voiced PCM; endpoint keeps the existing speech span."""
import pytest

from app.foundation.s2s import AudioIngressPipeline, EnergyVADAdapter, S2SConfig

VOICE = (.2,) * 512
QUIET = (.01,) * 512
SILENCE = (0.,) * 512


def feed(ingress, frame, count):
    for _ in range(count):
        assert ingress.feed(frame, 7) == ('collecting', None)


def finish(ingress):
    feed(ingress, SILENCE, 6)
    return ingress.feed(SILENCE, 7)


def test_internal_silence_cannot_confirm_spikes_but_endpoint_preserves_span_and_pcm():
    ingress = AudioIngressPipeline(EnergyVADAdapter(), S2SConfig(min_speech_ms=200))
    feed(ingress, QUIET, 10)
    feed(ingress, VOICE, 1)
    feed(ingress, SILENCE, 5)
    feed(ingress, VOICE, 1)
    # 64 ms voiced + 160 ms internal silence qualifies only for endpoint.
    assert ingress.speech_confirmations == 0
    status, audio = finish(ingress)
    assert status == 'speech_end'
    assert audio.samples == QUIET * 10 + VOICE + SILENCE * 5 + VOICE + SILENCE * 7
    assert audio.token == 7 and ingress.speech_confirmations == 0
    # A fresh utterance cannot inherit the spikes' voiced duration.
    feed(ingress, VOICE, 6)
    assert ingress.speech_confirmations == 0
    feed(ingress, VOICE, 1)
    assert ingress.speech_confirmations == 1


def test_confirmation_waits_for_voiced_minimum_across_gap_and_fires_once():
    ingress = AudioIngressPipeline(EnergyVADAdapter(), S2SConfig(min_speech_ms=200))
    feed(ingress, VOICE, 3)
    feed(ingress, SILENCE, 5)
    feed(ingress, VOICE, 3)
    assert ingress.speech_confirmations == 0  # 192 ms voiced, 352 ms span.
    feed(ingress, VOICE, 1)
    assert ingress.speech_confirmations == 1
    feed(ingress, VOICE, 2)
    status, audio = finish(ingress)
    assert status == 'speech_end' and ingress.speech_confirmations == 1
    assert audio.samples == VOICE * 3 + SILENCE * 5 + VOICE * 6 + SILENCE * 7


@pytest.mark.parametrize('boundary', ['explicit_reset', 'too_short'])
def test_unconfirmed_voiced_samples_do_not_cross_reset(boundary):
    ingress = AudioIngressPipeline(EnergyVADAdapter(), S2SConfig(min_speech_ms=200))
    if boundary == 'explicit_reset':
        feed(ingress, VOICE, 6)
        ingress.reset()
    else:
        feed(ingress, VOICE, 1)
        assert finish(ingress) == ('too_short', None)
    feed(ingress, VOICE, 6)
    assert ingress.speech_confirmations == 0
    feed(ingress, VOICE, 1)
    assert ingress.speech_confirmations == 1
