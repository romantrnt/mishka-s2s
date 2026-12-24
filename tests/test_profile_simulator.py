from __future__ import annotations

import asyncio
import json

import pytest

from app.foundation.config import Settings
from app.foundation.lighting import LIGHTING_ELEMENT_IDS
from app.foundation.simulator import SimulatorAcceptanceHarness
from test_profile_software_chain import attach_client


@pytest.mark.parametrize("settings", [
    Settings(profile="production", hardware_mode="simulator"),
    Settings(profile="mock", hardware_mode="physical"),
])
def test_acceptance_harness_rejects_real_providers_and_devices(settings):
    with pytest.raises(ValueError, match="requires mock providers and simulator hardware"):
        SimulatorAcceptanceHarness(settings)


def test_simulator_button_sequence_reaches_canonical_deduplication():
    async def scenario():
        harness = SimulatorAcceptanceHarness()
        # Test-only control admission: this unit harness has no lifecycle warmup.
        harness.stand._admits_physical_users = lambda: True
        try:
            await harness.space_released(sequence=40)
            duplicate = await harness.button(1, sequence=40)
            assert duplicate["reason"] == "stale_sequence"
            assert duplicate["outputs"] == []
            await harness.button(1, sequence=41)
            await harness.button(1)
            assert harness.stand.application.canonical_runtime.sessions["stand"].last_sequence_by_source["simulator"] == 42
        finally:
            harness.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('terminal_kind,accepted_reason',[
    ('AudioCompleted','exhibition_name_capture_started'),
    ('AudioFailed','exhibition_name_question_failed'),
])
def test_simulator_audio_completion_carries_lease_and_rejects_old_playback(terminal_kind,accepted_reason):
    from app.foundation.domain import Event

    async def scenario():
        harness = SimulatorAcceptanceHarness()
        # This unit harness has no real readiness/warmup admission.
        harness.stand._admits_physical_users = lambda: True
        app=harness.stand.application

        async def terminal(identity):
            if terminal_kind=='AudioCompleted':
                return await harness.audio_completed('PHRASE_099',identity=identity)
            # Completion and failure are distinct real ingress event types;
            # do not simulate failure by changing the expected success reason.
            harness.stand._audio_event_sequence+=1
            sequence=harness.stand._audio_event_sequence
            return await app.receive_async(Event('AudioFailed','stand',sequence,harness.clock.now(),
                'simulator_audio',dict(identity),f'simulator-audio:{sequence}',harness.clock.now()))

        try:
            await harness.space_released()
            await harness.advance(5.0)
            old = harness.audio_identity("PHRASE_099")
            assert set(old) == {"response_id", "token", "playback_id", "playback_lease", "generation"}
            rejected = await terminal({**old,'token':old['token']+1})
            assert rejected["reason"] == "stale_exhibition_audio_completion" and not rejected['outputs']
            assert harness.audio_identity('PHRASE_099')==old
            assert harness.snapshot()['canonical_state']['mode']=='exhibition_name_question'
            accepted = await terminal(old)
            assert accepted["reason"] == accepted_reason
            assert harness.snapshot()["canonical_state"]["mode"] == "exhibition_name_capture"
            assert not app._active_audio.get('stand')
            await harness.space_pressed()
            await harness.space_released()
            await harness.advance(5.0)
            current = harness.audio_identity("PHRASE_099")
            assert current["playback_id"] != old["playback_id"]
            assert current['playback_lease']!=old['playback_lease']
            rejected = await terminal(old)
            assert rejected["reason"] == "stale_exhibition_audio_completion" and not rejected['outputs']
            assert harness.audio_identity('PHRASE_099')==current
            assert harness.snapshot()["canonical_state"]["mode"] == "exhibition_name_question"
            accepted = await terminal(current)
            assert accepted["reason"] == accepted_reason
            assert harness.snapshot()["canonical_state"]["mode"] == "exhibition_name_capture"
            assert not app._active_audio.get('stand')
        finally:
            harness.close()
    asyncio.run(scenario())


@pytest.mark.parametrize('venue',['clinical','exhibition'])
@pytest.mark.parametrize('clear_reason',['session_expired','no_personalization'])
def test_ready_json_projects_backend_ready_private_panel_and_dark_clear(monkeypatch,venue,clear_reason):
    from app.foundation.lighting import EXHIBITION_FILL_ELEMENTS
    monkeypatch.setenv('MISHKA_VENUE_CONTEXT',venue)

    async def scenario():
        private_name = "SYNTHETIC-PRIVATE-NAME"
        harness = SimulatorAcceptanceHarness(Settings(profile="mock", runtime_mode="exhibition",
            hardware_mode="simulator", identity_mode="max_json",venue_context=venue))
        app=harness.stand.application
        client, boundary = attach_client(app, session_id="stand")
        try:
            dark = {str(element_id): 0 for element_id in LIGHTING_ELEMENT_IDS}
            filled = {str(element_id): int(element_id in EXHIBITION_FILL_ELEMENTS) for element_id in LIGHTING_ELEMENT_IDS}
            standby=dark if venue=='clinical' else filled
            engine=app.led.exhibition_effects
            assert harness.snapshot()["physical_lighting"] == standby
            client.ready(first_name=private_name)
            ready = await boundary.step()
            assert ready["reason"] == "profile_ready"
            assert harness.snapshot()["canonical_state"]["mode"] == "profile_ready"
            assert app._canonical_profiles["stand"]["display_name"] == private_name
            assert engine.wave_phase=='rfid_accepted'
            ready_generation=engine.generation
            public = json.dumps(harness.stand.panel_snapshot(), ensure_ascii=False)
            assert private_name not in public
            assert "patient_profile" not in public
            if clear_reason=='no_personalization':
                # The profile_cleared fixture represents a rejected scan,
                # not an ordinary lease expiry; it has its own short light cue.
                client.profile_cleared()
            else:
                client.card=None
                client.events.append({'kind':'clear','reason_code':'session_expired'})
            cleared = await boundary.step()
            assert cleared["reason"] == "profile_cleared"
            assert harness.snapshot()["canonical_state"]["mode"] == "idle"
            state=app.canonical_runtime.sessions['stand']
            assert state.handset=='down' and not state.interaction_open
            assert state.profile_ref is None and state.display_name is None and state.identity_request_id is None
            assert not app._canonical_profiles and not app._canonical_schedule_refs
            assert boundary.facts is None and not app._active_audio
            assert engine.generation>ready_generation
            public=json.dumps(harness.stand.panel_snapshot(),ensure_ascii=False)
            assert private_name not in public and 'patient_profile' not in public
            if clear_reason=='no_personalization':
                assert engine.effect=='wave' and engine.wave_phase=='rfid_rejected'
                assert harness.snapshot()['physical_lighting']==filled
                # Fresh rejection-only owner: no digits or old accepted wave;
                # our synthetic clock verifies four 110 ms target frames.
                for expected,delta in [(dark,.111),(filled,.11),(dark,.11)]:
                    await harness.advance(delta)
                    assert harness.snapshot()['physical_lighting']==expected
                    assert engine.wave_phase=='rfid_rejected' and not app._canonical_profiles
                await harness.advance(.11)
            assert harness.snapshot()['physical_lighting']==standby
            if venue=='clinical':
                assert engine.effect=='idle'
            else:
                assert engine.effect=='breathing' and engine.breathing_phase=='standby'
            # Advance well beyond any pending accepted-RFID animation. Only
            # the selected venue's standby may still update the light owner.
            await harness.advance(2.)
            actual=harness.snapshot()['physical_lighting']
            if venue=='clinical':
                assert actual==dark and engine.effect=='idle'
            else:
                assert actual in (dark,filled) and engine.breathing_phase=='standby'
            assert not app._canonical_profiles and boundary.facts is None
            assert not app._active_audio and state.profile_ref is None
        finally:
            await app.shutdown_identity()
            harness.close()
    asyncio.run(scenario())
