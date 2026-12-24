"""Real unchanged Max client + HTTPS + SQLite → real MISHKA mock application.

Only capture and physical hardware are simulated. No manufactured ready profile
is substituted on the E2E path. No speech model or actual audio device is used.
"""
from __future__ import annotations
import asyncio
import importlib.util
import os
import json
import queue
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
# Only these external-client E2E tests require the separately supplied Max package.
# A configured but broken package must fail collection, not silently skip.
MAX_BUNDLE = os.environ.get("MISHKA_TEST_MAX_BUNDLE")
if MAX_BUNDLE:
    bundle = Path(MAX_BUNDLE).expanduser()
    if not bundle.is_absolute() or not bundle.exists():
        raise RuntimeError("MISHKA_TEST_MAX_BUNDLE must name an existing absolute ZIP or source directory")
    sys.path.insert(0, str(bundle))
if importlib.util.find_spec("phone_local_demo") is None:
    if MAX_BUNDLE:
        raise RuntimeError("MISHKA_TEST_MAX_BUNDLE does not contain phone_local_demo")
    raise unittest.SkipTest(
        "External Max client E2E requires MISHKA_TEST_MAX_BUNDLE=/absolute/client.zip "
        "or its source directory on PYTHONPATH; core JSON contract tests remain enabled"
    )
from phone_local_demo import initialize, DemoServer, connect_demo
from phone_demo_database import demo_frame

from app.foundation.api import build_application
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.events import parse_event, EventValidationError
from app.foundation.max_json import MaxJsonBoundary


class Capture:
    def __init__(self):
        self.commands = queue.Queue()
    def __call__(self, handler, devices, stop):
        self.devices = devices
        devices("connected")
        while not stop.is_set():
            try:
                code, done = self.commands.get(timeout=.02)
            except queue.Empty:
                continue
            handler(demo_frame(code))
            done.set()
        return 0
    async def scan(self, code):
        done = threading.Event()
        self.commands.put((code, done))
        if not await asyncio.to_thread(done.wait, 12):
            raise AssertionError("capture_timeout")


class RealJsonIntegration(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory(prefix="mishka-json-e2e-")
        cls.directory = initialize(Path(cls.temp.name) / "synthetic")
        cls.server = DemoServer(cls.directory, port=0)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.port = cls.server.server_address[1]
    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.thread.join(5)
        cls.server.server_close()
        cls.temp.cleanup()
    async def asyncSetUp(self):
        self.capture = Capture()
        self.client = connect_demo(self.directory, port=self.port, capture_runner=self.capture)
        self.app, *_ = build_application(settings=Settings(profile="mock", hardware_mode="fake",
            runtime_mode="exhibition", identity_mode="max_json"),
            background_scheduler=False)
        self.boundary = MaxJsonBoundary(self.app, self.client)
        self.boundary.start(background=False)
        self.sequence = 0
        await self.drain()
    async def asyncTearDown(self):
        await self.boundary.close()
        await self.app.shutdown_identity()
    async def drain(self):
        out = []
        for _ in range(30):
            result = await self.boundary.step()
            if result is None:
                break
            out.append(result)
        return out
    async def scan(self, code):
        await self.capture.scan(code)
        return await self.drain()
    async def send(self, kind, payload=None):
        self.sequence += 1
        return await self.app.receive_async(Event(kind, self.boundary.session_id, self.sequence,
            time.time(), "test_handset", payload or {}, f"handset-{self.sequence}", time.monotonic()))
    def state(self):
        return self.app.canonical_runtime.sessions.get(self.boundary.session_id)

    async def test_real_json_reaches_canonical_and_prompt_without_uid_resolver(self):
        class ForbiddenResolver:
            async def resolve(self, *_):
                raise AssertionError("MISHKA must not resolve UID")
        self.assertFalse(hasattr(self.app, "identity_resolver"))
        results = await self.scan("demo-1")
        self.assertIn("profile_ready", [x["reason"] for x in results])
        state = self.state()
        self.assertEqual(state.mode, "profile_ready")
        self.assertEqual(state.display_name, "Демо")
        self.assertEqual(state.age_band_source, "data14_age_years")
        self.assertIsInstance(state.age_years, int)
        self.assertTrue(state.profile_ref.startswith("max-context:"))
        self.assertFalse(hasattr(self.app, "_identity_lookup_tasks"))
        self.assertFalse(hasattr(self.app, "_identity_provider_tasks"))
        context = self.app._canonical_audio_context(self.boundary.session_id)
        self.assertEqual(context.profile.display_name, "Демо")
        self.assertEqual(context.profile.age, state.age_years)
        self.assertIn("Демо", context.system_prompt)
        self.assertNotIn("Вымышленный тестовый диагноз", context.system_prompt)
        self.assertNotIn("Тестовый специалист", context.system_prompt)
        self.assertNotIn("patient_profile", self.app.last_canonical_event["payload"])

    async def test_real_max_json_starts_menu_without_exhibition_identity_questions(self):
        self.app.audio.private_pcm_supported = False  # Recorded fallback path.
        await self.scan("demo-1")
        await self.send("HandsetLifted")
        deadline = self.state().welcome_deadline_monotonic
        self.app.monotonic_now = lambda: deadline + .01
        async def accepted(kind, seq, payload=None):
            return await self.app.receive_async(Event(kind, self.boundary.session_id, seq,
                time.time(), "profile_onboarding", payload or {}, f"profile-onboarding-{seq}", deadline + .01))
        await accepted("WelcomeTimerFired", 1)
        lease = self.app._active_audio[self.boundary.session_id]
        callback = {key: lease[key] for key in ("token", "generation", "playback_lease", "playback_id")}
        callback["response_id"] = "PHRASE_001"
        result = await accepted("AudioCompleted", 2, callback)
        self.assertEqual(result["reason"], "authorized_profile_menu_started")
        self.assertEqual(self.state().display_name, "Демо")
        self.assertEqual(self.state().age_band_source, "data14_age_years")
        self.assertEqual([x.get("phrase_id") for x in result["outputs"] if x.get("type") == "speak"], ["PHRASE_007"])
        duplicate = await accepted("AudioCompleted", 3, callback)
        self.assertNotEqual(duplicate["reason"], "exhibition_introduction_started")
        self.assertEqual(self.state().mode, "exhibition_menu_tutorial_prompt")
        self.assertNotIn("Демо", json.dumps(self.state().snapshot(), ensure_ascii=False))

    async def test_real_max_json_private_welcome_opens_menu_without_mood_question(self):
        await self.scan("demo-1")
        await self.send("HandsetLifted")
        owner = self.app._private_welcomes[self.boundary.session_id]
        await owner.task
        deadline = self.state().welcome_deadline_monotonic
        self.app.monotonic_now = lambda: deadline
        async def accepted(kind, seq, payload=None, text=None):
            return await self.app.receive_async(Event(kind, self.boundary.session_id, seq,
                time.time(), "private_onboarding", payload or {}, f"private-onboarding-{seq}", deadline), text)
        result = await accepted("WelcomeTimerFired", 1)
        self.assertEqual(result["reason"], "personal_welcome_started")
        lease = self.app._active_audio[self.boundary.session_id]
        callback = {key: lease[key] for key in ("token", "generation", "playback_lease", "playback_id")}
        callback["response_id"] = "PERSONAL_WELCOME"
        result = await accepted("AudioCompleted", 2, callback)
        self.assertEqual(result["reason"], "personal_welcome_menu_started")
        self.assertTrue(any(x.get("phrase_id") == "PHRASE_007" for x in result["outputs"]))
        self.assertIsNone(self.state().mood_result)
        self.assertEqual(self.state().mode, "exhibition_menu_tutorial_prompt")
        self.assertFalse(self.app.bounded_s2s.tts.cache)
        self.assertNotIn("Демо", json.dumps(result, ensure_ascii=False))

    async def test_ready_lift_hangup_clears_both_sides(self):
        await self.scan("demo-1")
        await self.send("HandsetLifted")
        self.assertEqual(self.state().handset, "up")
        self.assertEqual(self.state().profile_status, "identified")
        await self.send("HandsetPlaced")
        self.assertFalse(self.app._canonical_profiles)
        self.assertIsNone(self.client.patient())
        self.assertIsNone(self.boundary.facts)

    async def test_unknown_and_archived_clear_existing_context(self):
        for code in ("unknown", "demo-3"):
            await self.scan("demo-1")
            await self.scan(code)
            self.assertFalse(self.app._canonical_profiles)
            self.assertIsNone(self.client.patient())
            self.assertIsNone(self.state().profile_ref)

    async def test_client_120_second_expiry_clears_mishka(self):
        await self.scan("demo-1")
        self.client._clock = lambda: time.monotonic() + 121
        await self.drain()
        self.assertIsNone(self.state().profile_ref)
        self.assertFalse(self.app._canonical_profiles)

    async def test_real_120_second_expiry_preserves_only_confirmed_public_story(self):
        await self.scan("demo-1")
        self.app.audio.private_pcm_supported = False  # Recorded welcome only.
        clock = [time.monotonic()]
        self.app.monotonic_now = self.app.canonical_runtime.monotonic_now = lambda: clock[0]
        async def accepted(kind, payload=None):
            self.sequence += 1
            return await self.app.receive_async(Event(kind, self.boundary.session_id,
                self.sequence, time.time(), "public-story-expiry", payload or {},
                f"public-story:{self.sequence}", clock[0]))
        await accepted("HandsetLifted")
        clock[0] = self.state().welcome_deadline_monotonic
        await self.app.flush_welcome_timers()
        sid = self.boundary.session_id
        owner = self.app._active_audio[sid]
        self.assertEqual(owner["content_id"], "PHRASE_001")
        welcome = await accepted("AudioCompleted", {**owner, "response_id": owner["content_id"]})
        self.assertEqual(welcome["reason"], "authorized_profile_menu_started")
        self.assertEqual(self.state().mode, "exhibition_menu_tutorial_prompt")
        self.app.audio.private_pcm_supported = True  # Mock-owned pause announcement.
        # The first Home choice is an actual section selection; 1 would enter
        # games, not acknowledge Home or the subsequent story catalogue.
        opened = await accepted("ButtonPressed", {"button_id": 2})
        await accepted("ButtonReleased", {"button_id": 2})
        self.assertEqual(opened["reason"], "fixed_story_menu_opened")
        self.assertEqual(self.state().mode, "fixed_story_menu")
        self.assertEqual(self.state().scene_menu_descriptor["items"][0]["id"], "fixed_aibolit_v1")
        selected = await accepted("ButtonPressed", {"button_id": 1})
        await accepted("ButtonReleased", {"button_id": 1})
        self.assertEqual(selected["reason"], "fixed_story_started")
        self.assertEqual(self.state().mode, "fixed_story_playing")
        story_id = self.state().active_story_id
        self.assertEqual(story_id, "fixed_aibolit_v1")
        self.assertTrue(self.app.canonical_runtime.stories.get_verified(story_id))
        self.assertEqual(self.app._active_audio[sid]["content_id"], story_id)
        pause_calls = []
        async def pause():  # Physical audio position is the only simulated part here.
            pause_calls.append(story_id)
            return {"story_id": story_id, "offset_ms": 23000}
        self.app.audio.pause = pause
        paused = await accepted("ButtonPressed", {"button_id": 6})
        await accepted("ButtonReleased", {"button_id": 6})
        self.assertEqual(paused["reason"], "story_pause_requested")
        self.assertEqual(pause_calls, [story_id])
        self.assertTrue(self.state().story_checkpoint_confirmed)
        self.assertEqual(self.state().dialogue_memory.story_checkpoint,
                         {"story_id": story_id, "offset_ms": 23000})
        owner = self.app._active_audio[sid]
        self.assertEqual(owner["content_id"], "PHRASE_062")
        terminal = await accepted("AudioCompleted", {**owner, "response_id": owner["content_id"]})
        self.assertEqual(terminal["reason"], "story_pause_announcement_completed")
        self.assertEqual(self.state().mode, "story_paused")
        deadline = self.client._deadline
        idle_deadline = self.app._engagement_owners[sid]["deadline"]
        epoch = self.app._session_epochs.get(sid, 0)
        self.client._clock = lambda: deadline - .001
        await self.drain()
        self.assertIsNotNone(self.client.patient())
        self.assertEqual(self.app._session_epochs.get(sid, 0), epoch)
        self.client._clock = lambda: deadline
        result = await self.drain()
        self.assertIn("public_story_identity_expired", [item["reason"] for item in result])
        self.assertIsNone(self.client.patient())
        self.assertIsNone(self.boundary.facts)
        self.assertFalse(self.app._canonical_profiles)
        self.assertIsNone(self.state().identity_request_id)
        self.assertIsNone(self.state().profile_ref)
        self.assertEqual(self.app._session_epochs[sid], epoch + 1)
        self.assertEqual(self.state().mode, "story_paused")
        self.assertEqual(self.state().active_story_id, story_id)
        self.assertTrue(self.state().story_checkpoint_confirmed)
        self.assertIn("button_6", self.state().expected_inputs)
        self.assertEqual(self.state().dialogue_memory.story_checkpoint,
                         {"story_id": "fixed_aibolit_v1", "offset_ms": 23000})
        self.assertEqual(self.app._engagement_owners[sid]["deadline"], idle_deadline)
        self.assertEqual(self.client._deadline, None)

    async def test_queued_ready_survives_real_guest_lift(self):
        await self.capture.scan("demo-1")
        await self.send("HandsetLifted")
        await self.drain()
        self.assertEqual(self.state().profile_status, "identified")
        self.assertEqual(self.state().handset, "up")
        self.assertEqual(self.state().mode, "voice_welcome")
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
        self.assertIsNotNone(self.client.patient())

    async def test_existing_duplicate_bug_is_exposed_not_hidden(self):
        await self.scan("demo-1")
        await self.scan("demo-1")
        # Known upstream defect, preserved and documented, not compensated for.
        self.assertIsNone(self.client.patient())
        self.assertIsNone(self.state().profile_ref)

    async def test_scan_during_call_installs_a_fresh_authorized_context(self):
        await self.scan("demo-1")
        await self.send("HandsetLifted")
        old_request = self.state().identity_request_id
        await self.scan("demo-2")
        self.assertEqual(self.state().mode, "voice_welcome")
        self.assertEqual(self.state().handset, "up")
        self.assertNotEqual(self.state().identity_request_id, old_request)
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))

    async def test_local_urgent_stop_survives_new_scan_while_private_context_is_cleared(self):
        await self.scan("demo-1")
        await self.send("HandsetLifted")
        await self.send("VoiceIntentReady", {"intent": "free_speech", "safety_severity": "urgent"})
        self.assertEqual(self.state().mode, "safety_stop")
        self.assertNotIn("incident_id", self.state().snapshot())
        await self.scan("demo-2")
        self.assertEqual(self.state().mode, "safety_stop")
        self.assertNotIn("incident_id", self.state().snapshot())
        self.assertEqual(self.state().safety_severity, "urgent")
        self.assertIsNone(self.state().profile_ref)
        self.assertFalse(self.app._canonical_profiles)
        self.assertIsNone(self.boundary.facts)
        # Rejected ready retires only app authority; Max owns its source TTL.
        self.assertIsNotNone(self.client.patient())
        self.assertIsNone(await self.boundary.step())
        self.assertFalse(self.app._identity_scope_live(self.boundary.session_id))

    async def _interleave_ready_hook(self, kind):
        entered, release = asyncio.Event(), asyncio.Event()
        async def hook(_session_id, update):
            if update.get("reason") == "profile_ready":
                entered.set()
                await release.wait()
        self.app.state_update_hook = hook
        await self.capture.scan("demo-1")
        pending = asyncio.create_task(self.drain())
        try:
            await asyncio.wait_for(entered.wait(), 2)
            request = self.state().identity_request_id
            result = await self.send(kind)
            release.set()
            ready_results = await asyncio.wait_for(pending, 2)
            return result, ready_results, request
        finally:
            release.set()
            await pending
            self.app.state_update_hook = None

    async def test_duplicate_down_while_ready_hook_waits_preserves_one_live_owner(self):
        result, ready_results, request = await self._interleave_ready_hook("HandsetPlaced")
        self.assertEqual(result["reason"], "handset_already_placed")
        self.assertIn("profile_ready", [item["reason"] for item in ready_results])
        self.assertEqual(self.state().identity_request_id, request)
        self.assertEqual(self.state().mode, "profile_ready")
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
        self.assertTrue(self.app._canonical_profiles)
        self.assertIsNotNone(self.boundary.facts)
        self.assertIsNotNone(self.client.patient())

    async def test_lift_while_ready_hook_waits_keeps_same_profile_owner(self):
        result, ready_results, request = await self._interleave_ready_hook("HandsetLifted")
        self.assertEqual(result["reason"], "exhibition_handset_lifted")
        self.assertEqual(self.state().identity_request_id, request)
        self.assertEqual(self.state().handset, "up")
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
        self.assertTrue(self.app._canonical_profiles)
        self.assertIsNotNone(self.boundary.facts)
        self.assertIsNotNone(self.client.patient())
        await self.send("HandsetPlaced")
        self.assertFalse(self.app._canonical_profiles)
        self.assertIsNone(self.boundary.facts)
        self.assertIsNone(self.client.patient())

    async def test_cancel_while_ready_hook_waits_clears_both_without_resurrection(self):
        result, ready_results, request = await self._interleave_ready_hook("SessionCancel")
        self.assertIsNone(self.state().profile_ref)
        self.assertFalse(self.app._identity_scope_live(self.boundary.session_id))
        self.assertFalse(self.app._canonical_profiles)
        self.assertIsNone(self.boundary.facts)
        self.assertIsNone(self.client.patient())

    async def test_ready_json_does_not_grant_schedule_or_query_a_schedule_provider(self):
        from app.foundation.canonical_services import SCHEDULE_MISSING_TEXT
        calls = []
        class ForbiddenSchedule:
            async def schedule(self, *_args):
                calls.append("schedule")
                raise AssertionError("DATA-14 doctors_today is not a schedule grant")
        self.app.audio.private_pcm_supported = False  # Existing recorded welcome path.
        await self.scan("demo-1")
        await self.send("HandsetLifted")
        deadline = self.state().welcome_deadline_monotonic
        self.app.monotonic_now = lambda: deadline + .01
        async def accepted(kind, payload=None, text=None):
            self.sequence += 1
            return await self.app.receive_async(Event(kind, self.boundary.session_id, self.sequence,
                time.time(), "test_handset", payload or {}, f"handset-{self.sequence}", deadline + .01), text)
        await accepted("WelcomeTimerFired")
        sid = self.boundary.session_id
        lease = self.app._active_audio[sid]
        self.assertEqual(lease["content_id"], "PHRASE_001")
        welcome = await accepted("AudioCompleted", {"response_id": "PHRASE_001",
            **{key: lease[key] for key in ("token", "generation", "playback_lease", "playback_id")}})
        self.assertEqual(welcome["reason"], "authorized_profile_menu_started")
        self.assertEqual(self.state().mode, "exhibition_menu_tutorial_prompt")
        self.assertTrue(self.app._identity_scope_live(sid, "personalize"))
        self.assertFalse(self.app._identity_scope_live(sid, "schedule"))
        self.app.audio.private_pcm_supported = True  # Exercise actual mock-owned typed speech.
        self.app.schedule_weather = ForbiddenSchedule()
        observed_texts = []
        original_render = self.app._render_typed_audio
        async def observe_render(session_id, text, *args, **kwargs):
            observed_texts.append(text)  # Only the synthetic local no-data reply is expected.
            return await original_render(session_id, text, *args, **kwargs)
        self.app._render_typed_audio = observe_render
        # Select Day directly; button 1 at Home is the game chooser.
        await accepted("ButtonPressed", {"button_id": 7})
        await accepted("ButtonReleased", {"button_id": 7})
        self.assertEqual(self.state().mode, "schedule_weather")
        self.assertEqual([(i["slot"], i["id"]) for i in self.state().scene_menu_descriptor["items"]],
                         [(1, "schedule"), (2, "date"), (3, "weather")])
        self.assertEqual(observed_texts, [self.state().scene_menu_descriptor["spoken_text"]])
        self.assertFalse(calls)
        observed_texts.clear()  # The menu itself is public; now isolate its selected result.
        # Stable Schedule is selectable, but a reader/card that grants only
        # personalization may receive only the truthful local no-data reply.
        result = await accepted("ButtonPressed", {"button_id": 1})
        await accepted("ButtonReleased", {"button_id": 1})
        effects = [x for x in result["outputs"] if x.get("type") == "typed_info_request"]
        self.assertEqual([(x.get("kind"), x.get("resolution")) for x in effects],
                         [("schedule", "typed_information_audio_queued")])
        self.assertEqual(observed_texts, [SCHEDULE_MISSING_TEXT])
        self.assertEqual(self.app._active_audio[sid]["content_id"], "TYPED_SCHEDULE")
        receipt = self.app._current_information(sid)["schedule"]
        self.assertEqual(receipt["status"], "unavailable")
        self.assertEqual(receipt["private_values"], "withheld")
        self.assertNotIn("text", receipt)
        self.assertFalse(calls)
        result = await accepted("SpeechReceived", text="Куда мне сейчас идти?")
        self.assertTrue(any(x.get("type") == "typed_info_request" and x.get("kind") == "where_now"
            and x.get("resolution") == "typed_information_blocked_by_identity" for x in result["outputs"]))
        self.assertEqual(observed_texts, [SCHEDULE_MISSING_TEXT])
        self.assertFalse(calls)
        self.assertFalse(self.app._identity_scope_live(sid, "schedule"))
        self.assertIsNone(self.app._canonical_schedule_refs[sid])

    async def test_another_session_cannot_take_a_ready_profile(self):
        await self.scan("demo-1")
        reference = self.state().profile_ref
        result = await self.app.receive_async(Event("HandsetLifted", "different-session", 1,
            time.time(), "other_handset", {}, "other-1", time.monotonic()))
        self.assertEqual(result["reason"], "installation_busy")
        self.assertEqual(self.state().profile_ref, reference)
        self.assertIsNotNone(self.client.patient())
        self.assertNotIn("different-session", self.app._canonical_profiles)

    async def test_ready_without_scan_clear_replaces_previous_active_profile(self):
        await self.scan("demo-1")
        await self.send("HandsetLifted")
        old_request = self.state().identity_request_id
        await self.capture.scan("demo-2")
        for _ in range(7):
            self.capture.devices("connected")
        results = await self.drain()
        self.assertIn("profile_ready", [item["reason"] for item in results])
        self.assertNotEqual(self.state().identity_request_id, old_request)
        self.assertEqual(self.state().mode, "voice_welcome")
        self.assertTrue(self.app._canonical_profiles)
        self.assertIsNotNone(self.boundary.facts)
        self.assertIsNotNone(self.client.patient())
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))

    async def test_ready_without_dropped_clear_has_a_fresh_context_generation(self):
        await self.scan("demo-1")
        reference = self.state().profile_ref
        await self.capture.scan("demo-2")
        for _ in range(7):
            self.capture.devices("connected")
        await self.drain()
        self.assertNotEqual(self.state().profile_ref, reference)
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
        self.assertIsNotNone(self.client.patient())
        self.assertTrue(self.boundary.facts["wheelchair_access"])

    async def test_actual_reset_drops_ready_and_queued_card(self):
        for queued in (False, True):
            with self.subTest(queued=queued):
                await self.capture.scan("demo-1" if queued else "demo-2")
                if not queued:
                    await self.drain()
                result = await self.app.reset_session(self.boundary.session_id)
                await self.drain()
                self.assertTrue(result["reset"])
                self.assertFalse(self.app._canonical_profiles)
                self.assertIsNone(self.boundary.facts)
                self.assertIsNone(self.client.patient())
                self.assertNotIn(self.boundary.session_id, self.app.canonical_runtime.sessions)

    async def test_ready_arriving_during_actual_reset_cannot_repopulate_after_reset(self):
        await self.scan("demo-1")
        original = self.app._cancel_audio_completions
        entered, release = asyncio.Event(), asyncio.Event()
        async def gated(session_id, **kwargs):
            if kwargs.get("operation") == "reset":
                entered.set()
                await release.wait()
            return await original(session_id, **kwargs)
        self.app._cancel_audio_completions = gated
        resetting = asyncio.create_task(self.app.reset_session(self.boundary.session_id))
        draining = None
        try:
            await asyncio.wait_for(entered.wait(), 2)
            await self.capture.scan("demo-2")
            draining = asyncio.create_task(self.drain())
            await asyncio.sleep(.01)
            self.assertFalse(draining.done())
            release.set()
            await asyncio.wait_for(asyncio.gather(resetting, draining), 2)
            self.assertFalse(self.app._canonical_profiles)
            self.assertIsNone(self.boundary.facts)
            self.assertIsNone(self.client.patient())
            self.assertNotIn(self.boundary.session_id, self.app.canonical_runtime.sessions)
        finally:
            release.set()
            await resetting
            if draining is not None:
                await draining
            self.app._cancel_audio_completions = original

    async def test_denied_ready_retires_app_owner_and_next_rearmed_scan_is_fresh(self):
        admitted = False
        self.boundary.admits_users = lambda: admitted
        reads = []
        patient = self.client.patient
        self.client.patient = lambda: (reads.append(True), patient())[1]
        results = await self.scan("demo-1")
        self.assertIn("runtime_unavailable", [item["reason"] for item in results])
        self.assertFalse(reads)  # MISHKA never reads a denied vendor card.
        self.assertIsNotNone(patient())  # Synthetic vendor-owned retention only.
        self.assertFalse(self.app._canonical_profiles)
        self.assertFalse(self.app._identity_requests)
        self.assertIsNone(self.boundary.facts)
        self.assertNotIn(self.boundary.session_id, self.app.canonical_runtime.sessions)
        admitted = True
        self.assertIsNone(await self.boundary.step())  # verified open + empty
        results = await self.scan("demo-2")
        self.assertIn("profile_ready", [item["reason"] for item in results])
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
        self.assertIsNotNone(self.client.patient())

    async def test_admission_loss_between_ready_and_awaited_cleanup_revokes_app_owner(self):
        admitted = True
        self.boundary.admits_users = lambda: admitted
        original = self.app._cleanup_session_resources
        entered, release = asyncio.Event(), asyncio.Event()
        async def gated(*args, **kwargs):
            result = await original(*args, **kwargs)
            entered.set()
            await release.wait()
            return result
        self.app._cleanup_session_resources = gated
        pending = None
        try:
            await self.capture.scan("demo-1")
            pending = asyncio.create_task(self.drain())
            await asyncio.wait_for(entered.wait(), 2)
            self.assertIsNotNone(self.client.patient())
            admitted = False
            release.set()
            await asyncio.wait_for(pending, 2)
            # Source owns its retained card; the app's grant is revoked.
            self.assertIsNotNone(self.client.patient())
            self.assertIsNone(self.boundary.facts)
            self.assertFalse(self.app._canonical_profiles)
            self.assertFalse(self.app._identity_requests)
            self.assertFalse(self.app._identity_scope_live(self.boundary.session_id))
        finally:
            release.set()
            if pending is not None:
                await pending
            self.app._cleanup_session_resources = original
        admitted = True
        self.assertIsNone(await self.boundary.step())  # verified open + empty
        results = await self.scan("demo-2")
        self.assertIn("profile_ready", [item["reason"] for item in results])
        self.assertIsNotNone(self.client.patient())

    async def test_current_profile_gate_loss_retires_app_ram_and_requires_rearm(self):
        admitted = True
        self.boundary.admits_users = lambda: admitted
        await self.scan("demo-1")
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
        clear = self.client.clear
        calls = []
        self.client.clear = lambda: (calls.append(True), clear())[1]
        try:
            admitted = False
            self.assertFalse(self.app._identity_scope_live(self.boundary.session_id))
            self.assertTrue(self.boundary._admission_rearm_pending)
            await self.drain()
            self.assertFalse(self.app._canonical_profiles)
            self.assertFalse(self.app._identity_requests)
            self.assertIsNone(self.boundary.facts)
            self.assertFalse(calls)
            self.assertIsNotNone(self.client.patient())
            admitted = True
            self.assertIsNone(await self.boundary.step())
            self.assertFalse(self.boundary._admission_rearm_pending)
            self.assertTrue(self.boundary._fresh_scan_required)
            self.assertFalse(self.app._canonical_profiles)
            result = await self.scan("demo-2")
            self.assertIn("profile_ready", [item["reason"] for item in result])
            self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
            self.assertFalse(calls)
        finally:
            self.client.clear = clear

    async def test_actual_vendor_respects_shared_observed_denial_between_polls(self):
        from app.foundation.lifecycle import StartupLifecycle, RuntimeState
        opened = True
        lifecycle = StartupLifecycle(admission_guard=lambda: opened)
        lifecycle._state = RuntimeState.READY
        self.boundary.admits_users = lifecycle.admits_users
        self.boundary._admission_epoch_reader = lifecycle.observed_admission_denial_epoch
        self.boundary._seen_admission_denial_epoch = lifecycle.observed_admission_denial_epoch()
        self.assertTrue(lifecycle.admits_users())
        original_patient, original_clear = self.client.patient, self.client.clear
        reads, clears = [], []
        self.client.patient = lambda: (reads.append(True), original_patient())[1]
        self.client.clear = lambda: (clears.append(True), original_clear())[1]
        try:
            # First externally-observed closed episode while Max is not
            # polling the real synthetic source. Both source events are
            # queued before shared readiness is verified back.
            opened = False
            self.assertFalse(lifecycle.admits_users())
            await self.capture.scan("demo-1")
            opened = True
            self.assertTrue(lifecycle.admits_users())
            result = await self.drain()
            self.assertNotIn("profile_ready", [item["reason"] for item in result])
            self.assertFalse(reads or clears)
            self.assertFalse(self.app._canonical_profiles)
            self.assertFalse(self.app._identity_requests)
            self.assertIsNotNone(original_patient())  # vendor-owned synthetic card
            self.assertFalse(self.boundary._admission_rearm_pending)
            self.assertTrue(self.boundary._fresh_scan_required)
            old_generation = self.boundary.generation
            result = await self.scan("demo-2")
            self.assertIn("profile_ready", [item["reason"] for item in result])
            self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
            owner, generation = self.state(), self.boundary.generation

            # A second shared denial is observed after an app grant; even if
            # gate is open again, a stale callback cannot consume the epoch
            # or touch the current source. The actual owner must revoke.
            opened = False
            self.assertFalse(lifecycle.admits_users())
            opened = True
            self.assertTrue(lifecycle.admits_users())
            self.assertFalse(self.boundary._ready_current(old_generation, {"kind":"patient_ready"}))
            self.assertIs(self.state(), owner)
            self.assertEqual(self.boundary.generation, generation)
            self.assertFalse(clears)
            self.assertFalse(self.app._identity_scope_live(self.boundary.session_id))
            await self.drain()
            self.assertFalse(self.app._canonical_profiles)
            self.assertFalse(self.app._identity_requests)
            self.assertIsNone(self.boundary.facts)
            self.assertIsNotNone(original_patient())
            self.assertFalse(clears)
            self.assertIsNone(await self.boundary.step())
            result = await self.scan("demo-1")
            self.assertIn("profile_ready", [item["reason"] for item in result])
            self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
        finally:
            self.client.patient, self.client.clear = original_patient, original_clear

    async def test_stale_scan_and_ready_authority_cannot_clear_new_card_even_when_gate_denied(self):
        await self.scan("demo-1")
        old_generation = self.boundary.generation
        await self.app.reset_session(self.boundary.session_id)
        await self.scan("demo-2")
        fresh = self.state()
        self.assertIsNotNone(fresh.profile_ref)
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
        generation = self.boundary.generation
        facts = self.boundary.facts
        self.boundary.admits_users = lambda: False
        # A stale source callback may run after a reset/new owner. It must not
        # call client.clear, poll, revoke facts, or emit a scan indication.
        self.assertFalse(self.boundary._ready_current(old_generation, {"kind": "patient_ready"}))
        for kind in ("ClientRfidScanStarted", "ClientRfidScanRejected"):
            result = await self.app._receive_canonical_event(self.app._identity_event(
                self.boundary.session_id, kind, {"scan_generation": old_generation,
                                                  "reason_code": "no_personalization"}),
                identity_event_authorized=True)
            self.assertEqual(result["reason"], "stale_client_generation")
        self.assertIs(self.state(), fresh)
        self.assertIs(self.boundary.facts, facts)
        self.assertIsNotNone(self.client.patient())
        self.assertEqual(self.boundary.generation, generation)
        self.boundary.admits_users = lambda: True
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))

    async def test_closed_backlog_cannot_reauthorize_without_fresh_scan(self):
        admitted = False
        self.boundary.admits_users = lambda: admitted
        await self.capture.scan("demo-1")
        await self.capture.scan("demo-2")
        results = await self.drain()
        self.assertIn("runtime_unavailable", [x["reason"] for x in results])
        self.assertFalse(self.app._canonical_profiles)
        self.assertFalse(self.app._identity_requests)
        self.assertIsNone(self.boundary.facts)
        admitted = True
        self.assertIsNone(await self.boundary.step())
        self.assertFalse(self.app._canonical_profiles)
        fresh = await self.scan("demo-1")
        self.assertIn("profile_ready", [x["reason"] for x in fresh])
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))

    async def test_denied_scan_start_resolution_queued_before_reopen_cannot_grant(self):
        admitted = False
        self.boundary.admits_users = lambda: admitted
        await self.capture.scan("demo-1")
        result = await self.boundary.step()
        self.assertEqual(result["reason"], "runtime_unavailable")
        self.assertFalse(self.app._canonical_profiles)
        admitted = True
        results = await self.drain()
        self.assertNotIn("profile_ready", [x["reason"] for x in results])
        self.assertFalse(self.app._canonical_profiles)
        self.assertIsNone(self.boundary.facts)
        self.assertIsNone(await self.boundary.step())
        fresh = await self.scan("demo-2")
        self.assertIn("profile_ready", [x["reason"] for x in fresh])
        self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))

    async def test_ambiguous_recovery_scan_is_retained_by_vendor_and_next_rearmed_scan_is_accepted(self):
        admitted = False
        self.boundary.admits_users = lambda: admitted
        original = self.boundary._clear_context
        clear = self.client.clear
        calls = []
        self.client.clear = lambda: (calls.append(True), clear())[1]
        entered, release = asyncio.Event(), asyncio.Event()
        async def gated_clear(*args, **kwargs):
            if not kwargs and not admitted:
                entered.set()
                await release.wait()
            return await original(*args, **kwargs)
        self.boundary._clear_context = gated_clear
        own = None
        try:
            await self.capture.scan("demo-1")
            own = asyncio.create_task(self.drain())
            await asyncio.wait_for(entered.wait(), 2)
            denied_generation = self.boundary.generation
            admitted = True
            self.assertTrue(self.boundary._users_admitted())
            await self.capture.scan("demo-2")
            release.set()
            result = await asyncio.wait_for(own, 2)
            # Public FIFO cannot distinguish a scan queued during old cleanup
            # before or after gate reopened. No automatic vendor clear, but no
            # app authorization until the observer itself proves rearm.
            self.assertNotIn("profile_ready", [x["reason"] for x in result])
            self.assertFalse(self.app._canonical_profiles)
            self.assertFalse(self.app._identity_requests)
            self.assertIsNone(self.boundary.facts)
            self.assertFalse(calls)
            self.assertIsNotNone(self.client.patient())
            self.assertFalse(self.boundary._admission_rearm_pending)
            self.assertTrue(self.boundary._fresh_scan_required)
            self.assertIsNone(await self.boundary.step())
            fresh_result = await self.scan("demo-1")
            self.assertIn("profile_ready", [x["reason"] for x in fresh_result])
            fresh = self.state()
            fresh_generation = self.boundary.generation
            facts = self.boundary.facts
            self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
            self.assertIsNotNone(self.client.patient())
            admitted = False
            self.assertFalse(self.boundary._ready_current(denied_generation, {"kind":"patient_ready"}))
            for k in ("ClientRfidScanStarted","ClientRfidScanRejected"):
                result = await self.app._receive_canonical_event(self.app._identity_event(
                    self.boundary.session_id,k,{"scan_generation":denied_generation,
                    "reason_code":"no_personalization"}),identity_event_authorized=True)
                self.assertEqual(result["reason"],"stale_client_generation")
            self.assertIs(self.state(),fresh)
            self.assertIs(self.boundary.facts,facts)
            self.assertEqual(self.boundary.generation,fresh_generation)
            self.assertIsNotNone(self.client.patient())
            admitted = True
            self.assertTrue(self.app._identity_scope_live(self.boundary.session_id))
        finally:
            release.set()
            if own is not None:
                await own
            self.boundary._clear_context = original
            self.client.clear = clear


    async def test_unobserved_scan_during_closed_cleanup_cannot_grant_after_recovery(self):
        admitted = False
        self.boundary.admits_users = lambda: admitted
        original = self.boundary._clear_context
        clear = self.client.clear
        calls = []
        self.client.clear = lambda: (calls.append(True), clear())[1]
        entered, release = asyncio.Event(), asyncio.Event()
        async def gated_clear(*args, **kwargs):
            if not kwargs and not admitted:
                entered.set()
                await release.wait()
            return await original(*args, **kwargs)
        self.boundary._clear_context = gated_clear
        own = None
        try:
            await self.capture.scan("demo-1")
            own = asyncio.create_task(self.drain())
            await asyncio.wait_for(entered.wait(), 2)
            # Same public FIFO as a post-recovery scan, but actual fixture
            # capture begins and finishes before the recovery check.
            await self.capture.scan("demo-2")
            self.assertFalse(self.boundary._users_admitted())
            admitted = True
            release.set()
            result = await asyncio.wait_for(own, 2)
            self.assertNotIn("profile_ready", [x["reason"] for x in result])
            self.assertFalse(self.app._canonical_profiles)
            self.assertFalse(self.app._identity_requests)
            self.assertIsNone(self.boundary.facts)
            self.assertFalse(calls)
            self.assertIsNotNone(self.client.patient())
            self.assertIsNone(await self.boundary.step())
            fresh = await self.scan("demo-1")
            self.assertIn("profile_ready", [x["reason"] for x in fresh])
        finally:
            release.set()
            if own is not None:
                await own
            self.boundary._clear_context = original
            self.client.clear = clear

    async def test_actual_urgent_reset_clears_card_and_finishes_local_stop(self):
        await self.scan("demo-1")
        await self.send("HandsetLifted")
        await self.send("VoiceIntentReady", {"intent": "free_speech", "safety_severity": "urgent"})
        self.assertEqual(self.state().mode, "safety_stop")
        result = await self.app.reset_session(self.boundary.session_id)
        self.assertTrue(result["reset"])
        self.assertNotIn(self.boundary.session_id, self.app.canonical_runtime.sessions)
        self.assertFalse(self.app._canonical_profiles)
        self.assertIsNone(self.boundary.facts)
        self.assertIsNone(self.client.patient())

    async def test_idle_termination_clears_all_profile_owners(self):
        await self.scan("demo-1")
        self.app.idle_timeout_seconds = 1
        results = await self.app.expire_idle_sessions(now=self.app.now() + 2)
        self.assertEqual(results[0]["reason"], "idle_timeout")
        self.assertIsNone(self.state().profile_ref)
        self.assertFalse(self.app._canonical_profiles)
        self.assertIsNone(self.boundary.facts)
        self.assertIsNone(self.client.patient())
        self.assertFalse(self.app._identity_scope_live(self.boundary.session_id))

    async def test_watchdog_cleanup_clears_all_profile_owners(self):
        await self.scan("demo-1")
        self.app.metrics.watchdog_check = lambda *args, **kwargs: {
            "stale_tasks": [self.boundary.session_id], "stale_playback": [], "stale_queue_generations": []}
        await self.app.watchdog_check_once()
        self.assertIsNone(self.state().profile_ref)
        self.assertFalse(self.app._canonical_profiles)
        self.assertIsNone(self.boundary.facts)
        self.assertIsNone(self.client.patient())

    async def test_guest_without_private_context_is_not_cancelled_by_scan_clear(self):
        await self.send("HandsetLifted")
        await self.scan("unknown")
        self.assertNotEqual(self.state().mode, "session_closed")
        self.assertEqual(self.state().profile_status, "anonymous")

    async def test_generic_ingress_cannot_submit_json_or_uid(self):
        for kind in ("ClientProfileReady", "ClientProfileCleared", "RfidPresented"):
            result = await self.send(kind, {"tag_id": "RAW", "patient_profile": {"identity": "forged"}})
            self.assertEqual(result["reason"], "unsupported_event" if kind == "RfidPresented" else "max_json_requires_private_client_boundary")
        with self.assertRaises(EventValidationError):
            parse_event({"type": "ClientProfileReady"}, "session", 1)
        self.assertFalse(self.app._canonical_profiles)

    async def test_ready_age_cannot_be_overwritten_by_age_button(self):
        await self.scan("demo-1")
        state = self.state()
        expected = state.age_years
        self.app.canonical_runtime._select_exhibition_age(state, 2, source="button", now=time.time())
        self.assertEqual(state.age_years, expected)
        self.assertEqual(state.age_band_source, "data14_age_years")

    async def test_unexpected_pump_cancel_closes_client_and_private_context(self):
        await self.scan("demo-1")
        task = asyncio.create_task(self.boundary.run())
        self.boundary._task = task
        await asyncio.sleep(0)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(self.boundary._close_succeeded)
        self.assertIsNone(self.client.patient())
        self.assertIsNone(self.boundary.facts)
        self.assertFalse(self.app._canonical_profiles)

    async def test_new_scan_at_old_ready_expiry_is_not_drained_by_nested_expiry(self):
        await self.scan("demo-1")
        advanced = self.state().identity_ready_deadline + .1
        self.app.monotonic_now = lambda: advanced
        results = await self.scan("demo-2")
        self.assertIn("profile_ready", [x["reason"] for x in results])
        self.assertNotIn("stale_sequence", [x["reason"] for x in results])
        self.assertIsNotNone(self.client.patient())
        self.assertTrue(self.boundary.facts["wheelchair_access"])
        self.assertIsNotNone(self.state().profile_ref)

    async def test_ready_expiry_clears_client_facts_and_application(self):
        await self.scan("demo-1")
        self.app.monotonic_now = lambda: self.state().identity_ready_deadline + .1
        # Preserve a fixed advanced time while cleanup clears the state's deadline.
        advanced = self.app.monotonic_now()
        self.app.monotonic_now = lambda: advanced
        await self.app.expire_identity_leases()
        self.assertFalse(self.app._canonical_profiles)
        self.assertIsNone(self.client.patient())
        self.assertIsNone(self.boundary.facts)

    async def test_application_shutdown_owns_pump_and_client_close(self):
        await self.scan("demo-1")
        await self.app.shutdown_identity()
        self.assertIsNone(self.client.patient())
        self.assertIsNone(self.boundary.facts)
        self.assertTrue(self.boundary._closed)
        self.assertTrue(self.boundary._close_succeeded)
        self.assertIsNone(self.app._max_client_boundary)

    async def test_duplicate_handset_down_does_not_clear_only_client(self):
        await self.scan("demo-1")
        result = await self.send("HandsetPlaced")
        self.assertEqual(result["reason"], "handset_already_placed")
        self.assertIsNotNone(self.client.patient())
        self.assertIsNotNone(self.boundary.facts)
        self.assertIsNotNone(self.state().profile_ref)

    async def test_new_card_after_max_scan_started_is_not_cancelled_by_cleanup(self):
        await self.scan("demo-1")
        results = await self.scan("demo-2")
        self.assertIn("profile_ready", [x["reason"] for x in results])
        self.assertTrue(self.boundary.facts["wheelchair_access"])
        self.assertIsNotNone(self.client.patient())

    async def test_facts_stay_private_and_do_not_become_schedule_or_flags(self):
        await self.scan("demo-2")
        self.assertTrue(self.boundary.facts["wheelchair_access"])
        self.assertIn(self.boundary.facts["acquaintance"], {"first", "repeat"})
        profile = self.app._canonical_profiles[self.boundary.session_id]
        self.assertNotIn("schedule_ref", profile)
        self.assertNotIn("motor_flags", profile)
        self.assertNotIn("diagnoses", profile)
        self.assertNotIn("wheelchair_access", json.dumps(self.state().snapshot()))


if __name__ == "__main__":
    unittest.main(verbosity=2)
