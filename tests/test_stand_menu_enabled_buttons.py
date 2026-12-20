"""Canonical menu actions remain reachable through the real WebPanel projection."""
import copy
import json
from datetime import datetime, timezone

import pytest

from app.foundation.canonical_contract import CanonicalState
from app.foundation.config import Settings
from app.foundation.domain import PlaybackHandle
from app.foundation.max_json import MaxJsonBoundary
from app.foundation.remote_devices import RemoteDeviceSimulator
from app.foundation.schedule_weather import ProductionScheduleWeatherService
from app.foundation.simulator import SimulatorAcceptanceHarness
from test_dialogue_json_lifecycle import catalogue
from test_card_doctors_profile import doctor_card, NAME
from test_profile_onboarding import Client
from test_scene_menu_runtime import Render
from test_contextual_game_flow import ApprovedActivityRequests
from app.foundation.activity_requests import ActivityRequestGate


class MenuStand:
    def __init__(self, tmp_path, band="1-3", *, weather=True, identity=False):
        self.harness = SimulatorAcceptanceHarness(settings=Settings(
            profile="mock", hardware_mode="simulator", identity_mode="max_json" if identity else "guest_only"))
        self.stand = self.harness.stand
        self.app = self.stand.application
        self.app.bounded_s2s.activity_request_gate = ActivityRequestGate(ApprovedActivityRequests())
        if not identity:
            self.app.canonical_runtime.sessions["stand"] = CanonicalState(
                "stand", mode="root_menu", handset="up", age_band=band)
        self.app.canonical_runtime.stories = catalogue(tmp_path)
        # Synthetic audio is not an approved Telefon asset; use a safe fixture
        # title instead of relying on that exact production SHA exception.
        self.app.canonical_runtime.stories.stories['fixed_neznayka_v1']['display_title'] = 'Лесная сказка'
        self.app.bounded_s2s.tts = self.app.bounded_s2s.voice = Render()
        # Exercise actual owned rendering/leases without playing fixture audio.
        self.app.audio._private_available = lambda: True
        self.app.audio.play_pcm_owned = lambda handle, audio: None
        if not weather:
            self.app.schedule_weather = ProductionScheduleWeatherService(None)
        self.simulator = RemoteDeviceSimulator(self.stand, admits_users=lambda: True)
        self.stand.remote_devices = self.simulator

    @property
    def state(self):
        return self.app.canonical_runtime.sessions["stand"]

    async def edge(self, button, press="press"):
        return await self.simulator.action({"action": "button", "button_id": button, "press": press})

    async def key(self, button):
        result = await self.edge(button)
        await self.edge(button, "release")
        return result

    async def done(self, lease=None):
        lease = dict(lease or self.app._active_audio["stand"])
        return await self.harness.audio_completed(lease["content_id"], identity={
            **lease, "response_id": lease["content_id"]})

    def assert_menu_controls(self):
        expected = self.state.scene_menu_descriptor["buttons"]
        panel = self.stand.panel_snapshot()
        assert panel["session"]["enabled_buttons"] == expected
        assert [button["id"] for button in panel["simulator"]["devices"]["buttons"]
                if button["enabled"]] == expected
        assert self.state.scene_menu_descriptor["buttons"] == expected
        return panel

    async def close(self):
        await self.stand.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("band", ["1-3", "3-5", "5-7"])
@pytest.mark.parametrize("slot", range(1, 6))
async def test_actual_five_story_controls_project_choices_and_select_verified_asset(tmp_path, band, slot):
    h = MenuStand(tmp_path, band)
    # This fixture delivers complete PCM and has no browser stream owner.
    h.app.audio._private_stream_play = None
    try:
        await h.key(2)
        assert h.state.mode == "fixed_story_menu" and h.state.scene_menu_phase == "narrating"
        assert h.app._active_audio["stand"]["content_id"] == "MENU_FIXED_STORY"
        page = h.state.scene_menu_descriptor
        assert page["page_count"] == 1 and page["page"] == 0
        assert page["buttons"] == [1, 2, 3, 4, 5, 7]
        assert {item["id"] for item in page["items"]} == set(h.app.canonical_runtime.stories.stories)
        h.assert_menu_controls()
        selected = page["items"][slot - 1]
        assert selected["slot"] == slot
        assert (await h.key(slot))["reason"] == "fixed_story_started"
        assert h.state.mode == "fixed_story_playing" and h.state.active_story_id == selected["id"]
        assert h.app._active_audio["stand"]["content_id"] == selected["id"]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("band", ["1-3", "3-5", "5-7"])
@pytest.mark.parametrize("weather", [True, False])
async def test_actual_day_controls_keep_three_stable_topics_without_age_paging(tmp_path, band, weather):
    h = MenuStand(tmp_path, band, weather=weather)
    try:
        await h.key(7)
        assert h.state.mode == "schedule_weather"
        h.assert_menu_controls()
        page = h.state.scene_menu_descriptor
        assert page["page_count"] == 1 and page["page"] == 0
        assert [(item["slot"], item["id"]) for item in page["items"]] == [
            (1, "schedule"), (2, "date"), (3, "weather")]
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == [1, 2, 3, 7]
        old = copy.deepcopy(page)
        await h.key(6)  # No hidden extra page or different mapping for toddlers.
        assert h.state.scene_menu_descriptor == old
        h.assert_menu_controls()
        # Back leads to the root help control even without external facts.
        await h.key(7)
        assert h.state.mode == "root_menu"
        await h.key(5)
        assert h.state.mode == "wellbeing_check"
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == [7]
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_day_choice_edges_keep_hold_and_old_audio_guards_then_back_reset_and_new_entry(tmp_path):
    h = MenuStand(tmp_path)
    h.app.audio._private_stream_play = None  # Hold the actual complete-PCM narration lease.
    try:
        await h.key(7)
        old = dict(h.app._active_audio["stand"])
        assert (await h.edge(3))["reason"] == "typed_info_requested"
        assert h.state.active_audio_id == "TYPED_WEATHER"
        page, current = copy.deepcopy(h.state.scene_menu_descriptor), dict(h.app._active_audio["stand"])
        assert (await h.edge(3))["reason"] == "button_held"
        assert h.state.scene_menu_descriptor == page and h.app._active_audio["stand"] == current
        await h.done(old)
        assert h.state.scene_menu_descriptor == page and h.app._active_audio["stand"] == current
        h.assert_menu_controls()
        await h.edge(3, "release")
        await h.key(7)
        assert h.state.mode == "root_menu"
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == list(range(1, 8))
        await h.key(2)
        h.assert_menu_controls()
        await h.simulator.action({"action": "reset"})
        panel = h.stand.panel_snapshot()
        assert panel["canonical_state"].get("mode") != "fixed_story_menu"
        assert "scene_menu_descriptor" not in panel["canonical_state"]
        assert panel["session"]["enabled_buttons"] == [6]  # A fresh hold, not a visit.
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_projection_reads_owned_committed_page_without_asset_io_and_ignores_foreign_copy(tmp_path):
    h = MenuStand(tmp_path)
    try:
        await h.key(2)
        owned = list(h.state.scene_menu_descriptor["buttons"])
        h.app.last_canonical_state["scene_menu_descriptor"] = {"scene": "fixed_story_menu", "buttons": [4]}
        h.app.canonical_runtime.stories.get_verified = lambda _: pytest.fail("snapshot must not reverify assets")
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == owned
        h.state.scene_menu_active = "schedule_weather"  # Rejected/stale owner cannot grant old menu controls.
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == []
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_weather_outage_keeps_day_slots_and_stale_orientation_cannot_replace_the_answer(tmp_path):
    h = MenuStand(tmp_path)
    h.app.audio._private_stream_play = None  # Hold the actual complete-PCM narration lease.
    try:
        await h.key(7)
        page = copy.deepcopy(h.state.scene_menu_descriptor)
        old = dict(h.app._active_audio["stand"])
        h.app.schedule_weather = ProductionScheduleWeatherService(None)
        await h.key(3)
        assert not h.state.scene_menu_refresh_required
        assert h.state.scene_menu_descriptor == page
        assert h.stand.panel_snapshot()["session"]["enabled_buttons"] == [1, 2, 3, 7]
        assert h.state.active_audio_id == "PHRASE_100"
        current = dict(h.app._active_audio["stand"])
        await h.done(old)
        assert h.app._active_audio["stand"] == current and not h.state.scene_menu_refresh_required
        h.assert_menu_controls()
        await h.done()
        h.assert_menu_controls()
        assert not h.state.scene_menu_refresh_required
        await h.key(2)
        assert h.state.active_audio_id == "TYPED_DATE"
        h.assert_menu_controls()
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_actual_mapped_card_has_stable_day_labels_and_public_no_schedule_reply(tmp_path):
    h = MenuStand(tmp_path, identity=True)
    client = Client(doctor_card())
    boundary = MaxJsonBoundary(h.app, client, session_id="stand",
        now=lambda: datetime(2029, 1, 1, tzinfo=timezone.utc))
    boundary.start(background=False)
    try:
        client.events.append({"kind": "patient_ready"})
        assert (await boundary.step())["reason"] == "profile_ready"
        await h.simulator.action({"action": "handset", "state": "up"})
        await h.harness.advance(5)
        await h.done()
        await h.done()
        await h.key(7)
        assert h.state.mode == 'schedule_weather'
        assert h.state.identity_capabilities == ["personalize"]
        assert h.app._canonical_profiles["stand"]["card_doctor_names"] == [NAME]
        assert [(item["slot"], item["id"]) for item in h.state.scene_menu_descriptor["items"]] == [
            (1, "schedule"), (2, "date"), (3, "weather")]
        panel = h.assert_menu_controls()
        public = json.dumps(panel, ensure_ascii=False)
        assert "Расписание" in public and "Дата" in public and "Погода" in public
        assert not any(value in public for value in (NAME, "UNUSED_PRIVATE_CODE", "card_doctor_names", "card_visit_date", "card_doctors_source"))
        owned = list(h.state.scene_menu_descriptor["buttons"])
        for mutation in ("foreign_id", "private_title", "private_field"):
            page = copy.deepcopy(h.state.scene_menu_descriptor)
            row = next(item for item in page["items"] if item["id"] == "schedule")
            if mutation == "foreign_id": row["id"] = "unverified_schedule"
            elif mutation == "private_title": row["title"] = NAME
            else: row["private_context"] = NAME
            h.app.last_canonical_state["scene_menu_descriptor"] = page
            forged = h.stand.panel_snapshot()
            assert forged["session"]["enabled_buttons"] == owned  # Authority is still the accepted canonical state.
            if mutation == "private_field":
                assert "scene_menu_descriptor" in forged["canonical_state"]
            else:
                assert "scene_menu_descriptor" not in forged["canonical_state"]
            assert NAME not in json.dumps(forged, ensure_ascii=False)
        await h.key(1)
        assert h.state.active_audio_id == "TYPED_SCHEDULE"
        assert h.app._active_audio["stand"]["_schedule_public"] is True
        assert h.app.bounded_s2s.tts.texts[-1] == "Я пока не вижу расписания на сегодня. Можно спросить взрослого рядом."
        assert NAME not in h.app.bounded_s2s.tts.texts[-1]
        assert NAME not in json.dumps(h.stand.panel_snapshot(), ensure_ascii=False)
    finally:
        await boundary.close()
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("grant", ["guest", "guest_only", "personalize_only", "schedule"])
async def test_day_schedule_selection_requires_live_grant_for_facts_even_with_a_stale_cached_profile(tmp_path, grant):
    h = MenuStand(tmp_path, identity=grant != "guest_only")
    boundary = MaxJsonBoundary(h.app, Client(None), session_id="stand") if h.app.max_json else None
    if boundary is not None:
        boundary.start(background=False)
    now = datetime.now(timezone.utc)
    sid = "stand"
    authorized = grant not in {"guest", "guest_only"}
    capabilities = ["personalize", "schedule"] if grant == "schedule" else ["personalize"]
    h.app.canonical_runtime.sessions[sid] = CanonicalState(
        sid, mode="root_menu", handset="up", profile_status="identified" if authorized else "anonymous",
        profile_ref="synthetic-child" if authorized else None,
        identity_request_id="synthetic-request" if authorized else None,
        identity_expires_monotonic=h.app.monotonic_now() + 60 if authorized else None,
        identity_capabilities=capabilities if authorized else [])
    if authorized:
        h.app._identity_requests[sid] = {"request_id": "synthetic-request"}
    h.app._canonical_profiles[sid] = {"profile_ref": "synthetic-child", "timezone": "UTC",
        "display_name": "PRIVATE_VISITOR", "schedule": [{"time": "23:59", "title": "Синтетическая встреча",
        "start_at": now.replace(hour=12, minute=15, second=0, microsecond=0).isoformat(), "status": "scheduled"}]}
    h.app._canonical_schedule_refs[sid] = "synthetic-plan"
    h.app.schedule_weather = ProductionScheduleWeatherService(None)
    try:
        await h.key(7)
        assert h.state.scene_menu_descriptor["buttons"] == [1, 2, 3, 7]
        await h.key(1)
        assert h.state.active_audio_id == "TYPED_SCHEDULE"
        lease = h.app._active_audio[sid]
        text = h.app.bounded_s2s.tts.texts[-1]
        if grant == "schedule":
            assert lease["_schedule_public"] is False
            assert text == "Твоё расписание: сегодня в 12:15 — Синтетическая встреча."
        else:
            assert lease["_schedule_public"] is True
            assert text == ("Пока не могу сказать, что у тебя по расписанию." if not authorized
                            else "Я пока не вижу расписания на сегодня. Можно спросить взрослого рядом.")
            assert "Синтетическая встреча" not in text
        assert "PRIVATE_VISITOR" not in text
        public = json.dumps(h.stand.panel_snapshot(), ensure_ascii=False)
        assert "Синтетическая встреча" not in public and "PRIVATE_VISITOR" not in public
        handle = PlaybackHandle(sid, lease["generation"], lease["playback_id"],
                                lease["playback_lease"], lease["content_id"], lease["token"])
        binding = (h.state.profile_ref, h.state.identity_request_id)
        assert h.stand._pcm_owner_current(handle, binding)
        if grant == "schedule":
            h.state.identity_expires_monotonic = h.app.monotonic_now() - .001
            assert not h.stand._pcm_owner_current(handle, binding)
        await h.key(7)
        assert not h.stand._pcm_owner_current(handle, binding)
    finally:
        if boundary is not None:
            await boundary.close()
        await h.close()
