"""Private in-process consumer of Max's public PhoneUbuntuClient interface.

Max alone owns capture, UID, HTTPS, certificates, lookup and DB access. MISHKA
only receives patient_ready/clear and the already validated JSON card. This
module contains no reader, HTTP client, SQL access or substitute UID resolver.
"""
from __future__ import annotations

import asyncio
import json
import math
import time
import uuid
from datetime import datetime, timezone

from .identity import IdentityValidationError, normalize_profile, active_guest_visit, _bounded_text, _card_doctor_facts


def _map_expo_card(card, context_ref, now, monotonic_now):
    if set(card) != {"contract_version", "patient_profile", "valid_until"}:
        raise ValueError("invalid_expo_card")
    value = card["patient_profile"]
    if not isinstance(value, dict) or set(value) != {"name", "age_years", "sex", "schedule"}:
        raise ValueError("invalid_expo_profile")
    until = datetime.fromisoformat(card["valid_until"].replace("Z", "+00:00"))
    remaining = (until - now).total_seconds()
    if until.utcoffset() is None or not math.isfinite(remaining) or not 0 < remaining <= 120:
        raise ValueError("invalid_expo_expiry")
    name = _bounded_text(value["name"], "name", 200)
    age = value["age_years"]
    if age is not None and (type(age) is not int or not 0 <= age <= 130):
        raise ValueError("invalid_expo_age")
    gender = {"male": "masculine", "female": "feminine", "unknown": "neutral"}
    if not isinstance(value["sex"], str) or value["sex"] not in gender:
        raise ValueError("invalid_expo_sex")
    rows = value["schedule"]
    if not isinstance(rows, list) or len(rows) > 100:
        raise ValueError("invalid_expo_schedule")
    names, codes = [], set()
    for position, row in enumerate(rows, 1):
        if (not isinstance(row, dict) or set(row) != {"position", "code", "name"}
                or type(row["position"]) is not int or row["position"] != position):
            raise ValueError("invalid_expo_doctor")
        code = _bounded_text(row["code"], "doctor_code", 100)
        if code in codes:
            raise ValueError("invalid_expo_doctor")
        codes.add(code)
        names.append(_bounded_text(row["name"], "doctor_name", 200))
    profile = {"profile_ref": context_ref, "grammatical_gender": gender[value["sex"]],
               "card_doctor_names": names, "card_doctors_source": "expo.phone.v1"}
    if len(name) <= 80:
        profile["display_name"] = name
    if age is not None:
        profile.update(age_years=age, age_source="expo_phone_age_years")
    return normalize_profile(profile), monotonic_now + remaining, {}


def _map_card(card, context_ref, now, monotonic_now):
    if isinstance(card, dict) and card.get("contract_version") == "expo.phone.v1":
        return _map_expo_card(card, context_ref, now, monotonic_now)
    if not isinstance(card, dict) or card.get("schema_version") != 1:
        raise ValueError("invalid_client_card")
    if card["record"]["state"] != "active" or card["rfid"]["state"] != "active" or card["visit"]["status"] != "open":
        raise ValueError("inactive_client_card")
    until = datetime.fromisoformat(card["rfid"]["valid_until"].replace("Z", "+00:00"))
    if until.utcoffset() is None:
        raise ValueError("invalid_client_expiry")
    remaining = (until - now).total_seconds()
    if not math.isfinite(remaining) or remaining <= 0:
        raise ValueError("expired_client_card")
    profile = {"profile_ref": context_ref}
    first_name = card["identity"]["first_name"]
    if first_name is not None:
        # DATA14 accepts 160 characters; the speech profile accepts 80.
        # Keep the valid card without a spoken name rather than truncate it.
        _bounded_text(first_name, "first_name", 160)
        if len(first_name) <= 80:
            profile["display_name"] = first_name
    birth = card["birth"]
    if birth["age_years"] is not None:
        profile.update(age_years=birth["age_years"], age_source="data14_age_years",
                       birth_data_state=birth["birth_data_state"])
    doctors, visit = card.get("doctors_today"), card["visit"]
    try:
        if (not isinstance(doctors, list) or len(doctors) > 32
                or visit.get("rfid_state") != "active" or visit.get("doctors_today") != doctors):
            raise IdentityValidationError("invalid DATA-14 doctor list")
        for row in doctors:
            if not isinstance(row, dict) or set(row) != {"code", "display_name"}:
                raise IdentityValidationError("invalid DATA-14 doctor row")
            _bounded_text(row["code"], "doctor_code", 160)
        profile.update(_card_doctor_facts({
            "card_doctor_names": [row["display_name"] for row in doctors],
            "card_visit_date": visit.get("date"), "card_doctors_source": "data14.v1",
        }))
    except IdentityValidationError:
        # Optional clinical facts can be unavailable without losing basic identity.
        pass
    # These are facts for future local scenario use, not prompts/flags/schedules.
    kind = card["acquaintance"]["kind"]
    if kind not in {"first", "repeat"}:
        raise ValueError("invalid_acquaintance")
    adaptation = card["adaptation"]
    if type(adaptation["wheelchair_access"]) is not bool or adaptation["participation_mode"] not in {"seated", "standing"}:
        raise ValueError("invalid_adaptation")
    facts = {"acquaintance": kind, "wheelchair_access": adaptation["wheelchair_access"],
             "participation_mode": adaptation["participation_mode"]}
    identity_block = card.get("identity") if isinstance(card.get("identity"), dict) else {}
    raw_gender = identity_block.get("grammatical_gender") or identity_block.get("gender") or card.get("grammatical_gender") or card.get("gender")
    if isinstance(raw_gender, str) and raw_gender.strip():
        from .visit_profile import normalize_gender
        mapped_gender = normalize_gender(raw_gender)
        if mapped_gender in {"masculine", "feminine", "neutral"}:
            profile["grammatical_gender"] = mapped_gender
    raw_interests = card.get("interests") or identity_block.get("interests") or adaptation.get("interests")
    if isinstance(raw_interests, (list, tuple)):
        from .visit_profile import normalize_interests
        validated_interests = []
        for item in raw_interests[:12]:
            try:
                validated_interests.append(_bounded_text(item, "interests", 40))
            except IdentityValidationError:
                pass
        norm_interests = list(normalize_interests(validated_interests))
        if norm_interests:
            profile["interests"] = norm_interests
    for flag_key in ("motor_flags", "sensory_flags", "communication_flags"):
        raw_flags = card.get(flag_key) or adaptation.get(flag_key)
        if isinstance(raw_flags, (list, tuple)):
            values = []
            for item in raw_flags[:8]:
                try:
                    values.append(_bounded_text(item, flag_key, 40))
                except IdentityValidationError:
                    pass
            if values:
                profile[flag_key] = values
    raw_triggers = card.get("trigger_topics") or adaptation.get("trigger_topics")
    if isinstance(raw_triggers, (list, tuple)):
        from .identity import _TRIGGER_TOPICS, _TRIGGER_HANDLING
        safe_triggers = []
        for item in raw_triggers[:8]:
            if (isinstance(item, dict) and isinstance(item.get("topic_id"), str) and item.get("topic_id") in _TRIGGER_TOPICS
                    and item.get("status") in ("active", "inactive")):
                handling = item.get("handling", "adult_neutral")
                if not isinstance(handling, str) or handling not in _TRIGGER_HANDLING:
                    handling = "adult_neutral"
                safe_triggers.append({"topic_id": item["topic_id"], "status": item["status"], "handling": handling})
        if safe_triggers:
            profile["trigger_topics"] = safe_triggers
    return normalize_profile(profile), monotonic_now + remaining, facts


class MaxJsonBoundary:
    """One serialized event-loop owner for poll/patient/clear/close.

    The client enforces its existing 120s deadline through poll(). We do not
    restart that deadline at dequeue. MISHKA independently enforces server
    expiry and its ready-to-lift deadline. Pump failure clears private context.
    """
    def __init__(self, application, client, *, session_id="max-json", now=None, admits_users=None,
                 reader_endpoint=None, observed_admission_denial_epoch=None):
        if not application.max_json:
            raise ValueError("max_json_mode_required")
        if application._max_client_boundary is not None:
            raise ValueError("client_owner_already_attached")
        self.app, self.client, self.session_id = application, client, session_id
        self.now = now or (lambda: datetime.now(timezone.utc))
        self.admits_users = admits_users
        self._admission_epoch_reader = observed_admission_denial_epoch
        self._seen_admission_denial_epoch = (observed_admission_denial_epoch()
                                             if observed_admission_denial_epoch is not None else None)
        self._reader_endpoint = reader_endpoint
        self._reader_owner = reader_endpoint() if reader_endpoint else None
        self._next_reader_check = 0.
        self.generation = 0
        self._context_namespace = uuid.uuid4().hex
        self._started = False
        self._closed = False
        self._close_succeeded = False
        self._healthy = False
        self._reader_ready = False
        self._stepping = False
        self._task = None
        self.facts = None
        self._deferred_event = None
        self._last_accepted_fingerprint = None
        self._schedule_scan_seen = False
        # A transient admission denial is not a vendor session termination.
        # The public FIFO has no capture timestamp or per-card clear. After an
        # observed closed episode, drain ambiguous queued source events until
        # an admitted empty observation; then require an actual new scan start.
        self._admission_rearm_pending = False
        self._fresh_scan_required = False
        application._max_client_boundary = self

    def can_offer_schedule_scan(self, session_id):
        # A suggestion only, never profile or schedule authority. Keep no scan details.
        return (session_id == self.session_id and self._started and not self._closed
                and self._healthy and self._reader_ready and not self._schedule_scan_seen
                and self._deferred_event is None and not self._admission_rearm_pending
                and self.app.identity_status()["reader_ready"])

    def clear_client(self):
        self.generation += 1
        self.facts = None
        self._deferred_event = None
        self._last_accepted_fingerprint = None
        self._schedule_scan_seen = False
        self.client.clear()

    def _observe_metadata(self, event):
        if event.get('kind') in {'clear', 'patient_ready'}:
            self._schedule_scan_seen = True
        if event.get('kind') == 'reader_state':
            self._reader_ready = event.get('state') in {'connected', 'ready'}
            if self._reader_ready:
                self._healthy = True

    def _users_admitted(self):
        try:
            return self.admits_users is None or bool(self.admits_users())
        except Exception:
            return False

    def _revoke_denied_admission(self, generation, *, rearm=True):
        """Revoke our exact receipt; Max alone owns its queued/in-flight scans."""
        if self._closed or generation != self.generation:
            return False
        self.generation += 1
        self.facts = None
        self._deferred_event = None
        self._last_accepted_fingerprint = None
        self._fresh_scan_required = True
        if rearm:
            self._admission_rearm_pending = True
        return True

    def _consume_observed_admission_denial(self, generation):
        # Read the shared lifecycle receipt only for the currently owned Max
        # generation. A detached callback cannot consume a new owner's stop.
        if self._admission_epoch_reader is None or self._closed or generation != self.generation:
            return False
        epoch = self._admission_epoch_reader()
        if type(epoch) is not int or type(self._seen_admission_denial_epoch) is not int or epoch < self._seen_admission_denial_epoch:
            raise RuntimeError("invalid_admission_denial_epoch")
        if epoch == self._seen_admission_denial_epoch:
            return False
        self._seen_admission_denial_epoch = epoch
        return self._revoke_denied_admission(generation)

    def _ready_current(self, generation, ready_event, *, retry_pending=True):
        if self._reader_endpoint and (self._reader_owner is None or self._reader_endpoint() != self._reader_owner):
            return False
        if self._closed or generation != self.generation:
            return False
        if self._consume_observed_admission_denial(generation):
            return False
        admitted = self._users_admitted()
        if self._closed or generation != self.generation:
            return False
        if self._consume_observed_admission_denial(generation):
            return False
        if not admitted:
            self._revoke_denied_admission(generation)
            return False
        if self._admission_rearm_pending or self._fresh_scan_required:
            return False
        # Same serialized poll owner; the supplied Max bridge has an 8-event
        # nonblocking queue. A producer can refill it, so retain a bounded retry.
        for _ in range(9):
            try:
                event = self.client.poll()
            except Exception:
                self.generation += 1
                self.facts = None
                self._healthy = self._reader_ready = False
                return False
            if event is None:
                return not self._consume_observed_admission_denial(generation)
            if event.get('kind') in {'clear', 'patient_ready'}:
                self._deferred_event = event
                break
            self._observe_metadata(event)
        else:
            if retry_pending:
                self._deferred_event = ready_event
        self.generation += 1
        self.facts = None
        return False

    async def _retire_ready(self, generation, payload, prior_request):
        current = self.app.canonical_runtime.sessions.get(self.session_id)
        request_id = current.identity_request_id if current is not None else None
        captured_request = (payload or {}).get('request_id')
        if request_id not in {None, prior_request, captured_request}:
            return False
        if generation != self.generation and (not captured_request or request_id != captured_request):
            return False
        # Max capture runs on another thread: poll(None) is not compare-and-clear.
        # Only explicit session end/close may invalidate Max's source context.
        if generation == self.generation:
            self.generation += 1
            self.facts = None
        await self._clear_context(expected_request_id=request_id, reason_code="invalid_client_profile")
        return True

    def start(self, *, background=True):
        if self._closed:
            raise RuntimeError("boundary_closed")
        if self._started:
            return False
        started = self.client.start()
        if not started:
            raise RuntimeError("client_already_owned_or_running")
        self._started = True
        self._healthy = False
        if background:
            self._task = asyncio.create_task(self.run(), name="mishka-max-json")
        return True

    async def _clear_context(self, *, expected_request_id=None, reason_code=None):
        state = self.app.canonical_runtime.sessions.get(self.session_id)
        if (expected_request_id is not None and state is not None
                and state.identity_request_id != expected_request_id):
            return {"reason": "newer_profile_owner_preserved"}
        self.facts = None
        if reason_code is not None and active_guest_visit(state):
            return self.app._identity_result(self.session_id, "guest_profile_preserved")
        if state is not None and not state.profile_ref and reason_code == "session_expired":
            return {"reason": "profile_already_clear"}
        if state is None or not self.app._has_private_identity_context(self.session_id):
            return {"reason": "profile_already_clear"}
        event = self.app._identity_event(self.session_id, "ClientProfileCleared", {
            "reason_code": reason_code, "request_id": state.identity_request_id,
        })
        return await self.app._receive_canonical_event(event, identity_event_authorized=True)

    async def step(self):
        if self._closed:
            return None
        if self._stepping:
            raise RuntimeError("concurrent_client_poll_forbidden")
        self._stepping = True
        generation = None
        prior_request = None
        payload = None
        def owns_ready():
            current = self.app.canonical_runtime.sessions.get(self.session_id)
            captured_request = (payload or {}).get('request_id')
            return bool((generation == self.generation and
                    (current is None or current.identity_request_id is None
                     or current.identity_request_id in {prior_request, captured_request}))
                or (captured_request and current is not None and current.identity_request_id == captured_request))
        try:
            self._consume_observed_admission_denial(self.generation)
            # For rearm, the source must actually be observed empty while
            # admitted, not merely empty before observing readiness recovery.
            rearm_generation = self.generation if self._admission_rearm_pending else None
            admitted_before_poll = rearm_generation is not None and self._users_admitted()
            # Follow Max's public ordering: poll first, patient only on ready.
            event, self._deferred_event = self._deferred_event, None
            if event is None:
                event = self.client.poll()
            # Max owns the reader. Linux read-back only vetoes untrusted
            # metadata/authority, independently of anonymous admission.
            if self._reader_endpoint and (event is not None or time.monotonic() >= self._next_reader_check):
                self._next_reader_check = time.monotonic() + 1.
                endpoint = self._reader_endpoint()
                if endpoint != self._reader_owner:
                    # A replug can be reported by the vendor before the next
                    # periodic Linux check. That one connected event may be
                    # the only one. Never carry a card or scan across owners.
                    reconnect = self._reader_owner is None and endpoint is not None
                    self._reader_owner = endpoint
                    self._reader_ready = self._healthy = False
                    self.clear_client()
                    generation = self.generation
                    await self._clear_context(reason_code="client_unavailable")
                    if (reconnect and not self._closed and self.generation == generation
                            and event and event.get("kind") == "reader_state"
                            and self._reader_endpoint() == endpoint):
                        self._observe_metadata(event)
                    return {"reason": "reader_changed"}
                if endpoint is None:
                    self._reader_ready = self._healthy = False
                    return {"reason": "reader_unavailable"}
            if event is None:
                if self._admission_rearm_pending:
                    current = self.app.canonical_runtime.sessions.get(self.session_id)
                    # A synchronous scope denial may have invalidated the
                    # receipt before its app-owned private RAM was retired.
                    if current is not None and current.identity_request_id is not None:
                        await self._clear_context(expected_request_id=current.identity_request_id)
                        return {"reason": "runtime_unavailable"}
                    admitted = self._users_admitted()
                    self._consume_observed_admission_denial(self.generation)
                    if (admitted_before_poll and admitted and not self._closed
                            and rearm_generation == self.generation):
                        # No await between the current gate/empty FIFO proof
                        # and rearming. A delayed ready without a new start
                        # still cannot be used after this boundary.
                        self._admission_rearm_pending = False
                return None
            self._observe_metadata(event)
            kind = event.get("kind")
            reason = event.get("reason_code") if kind == "clear" else None
            if kind == "clear":
                if reason not in {"scan_started", "session_expired", "no_personalization"}:
                    self._reader_ready = False
                if reason == "no_personalization":
                    self._healthy = True
                elif reason not in {"scan_started", "session_expired"}:
                    self._healthy = False
            if kind in {"clear", "patient_ready"}:
                observed_generation = self.generation
                admitted = self._users_admitted()
                if self._closed or observed_generation != self.generation:
                    return {"reason": "stale_client_generation"}
                externally_denied = self._consume_observed_admission_denial(observed_generation)
                observed_generation = self.generation
                ambiguous = self._admission_rearm_pending
                unproven_ready = kind == "patient_ready" and self._fresh_scan_required
                if not admitted or ambiguous or unproven_ready:
                    # Do not call patient() or clear(): the vendor queue may
                    # contain an unrelated newer scan. A previously observed
                    # denial must not be reinterpreted as a fresh grant.
                    if not externally_denied:
                        self._revoke_denied_admission(observed_generation, rearm=not admitted or ambiguous)
                    if kind == "clear":
                        await self._clear_context(reason_code=reason)
                    else:
                        await self._clear_context()
                    return {"reason": "runtime_unavailable" if not admitted or ambiguous else "fresh_scan_required"}
                if kind == "clear" and reason == "scan_started":
                    self._fresh_scan_required = False
            if kind == "clear":
                self.generation += 1
                scan_generation = self.generation
                current = self.app.canonical_runtime.sessions.get(self.session_id)
                if reason == "scan_started":
                    # Retire the previous card immediately, even if the lookup
                    # stalls. Keep the existing guest and public-activity rules.
                    cleared = await self._clear_context(reason_code=reason)
                    if self._closed or scan_generation != self.generation:
                        return {"reason": "stale_client_generation"}
                    current = self.app.canonical_runtime.sessions.get(self.session_id)
                    if (current is None or (current.mode == "idle" and current.handset == "down" and not current.silent_hold_active)):
                        result = await self.app._receive_canonical_event(
                            self.app._identity_event(self.session_id, "ClientRfidScanStarted", {"scan_generation": scan_generation}),
                            identity_event_authorized=True,
                        )
                        if result.get("reason") == "runtime_unavailable":
                            self._revoke_denied_admission(scan_generation)
                        return result
                    return cleared
                self._last_accepted_fingerprint = None
                clear_res = await self._clear_context(reason_code=reason)
                if self._closed or scan_generation != self.generation:
                    return {"reason": "stale_client_generation"}
                if not self._fresh_scan_required and reason in {"no_personalization", "invalid_response", "api_error", "bridge_error", "rejected"}:
                    current = self.app.canonical_runtime.sessions.get(self.session_id)
                    if (current is None or (current.mode == "idle" and current.handset == "down" and not current.silent_hold_active)):
                        await self.app._receive_canonical_event(
                            self.app._identity_event(self.session_id, "ClientRfidScanRejected", {"reason_code": reason, "scan_generation": scan_generation}),
                            identity_event_authorized=True,
                        )
                return clear_res
            if event.get("kind") != "patient_ready":
                if event.get("kind") == "reader_state" and event.get("state") in {"connected", "ready"}:
                    self._healthy = True
                return {"reason": "client_metadata"}
            # A fresh validated card proves capture and API completed, but never
            # changes the explicitly synthetic data-source designation.
            self._reader_ready = True
            prior = self.app.canonical_runtime.sessions.get(self.session_id)
            prior_request = prior.identity_request_id if prior is not None else None
            # Poll installs the card. Validate it before deciding whether this
            # event can reuse the still-live, unclaimed Expo indication.
            generation = self.generation
            card = self.client.patient()
            fingerprint = None
            try:
                profile, expiry, facts = _map_card(card,
                    f"max-context:{self._context_namespace}:{generation + 1}",
                    self.now(), self.app.monotonic_now())
                if card.get("contract_version") == "expo.phone.v1":
                    import hashlib
                    encoded = json.dumps(card["patient_profile"], sort_keys=True, ensure_ascii=False)
                    fingerprint = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
            except (KeyError, TypeError, ValueError, OverflowError):
                self._healthy = False
                self._last_accepted_fingerprint = None
                retired = await self._retire_ready(generation, payload, prior_request)
                # The retirement advances exactly once. Never manufacture a
                # fresh rejection using a generation changed during cleanup.
                current = self.app.canonical_runtime.sessions.get(self.session_id)
                if (retired and not self._closed and self.generation == generation + 1
                        and (current is None or (current.mode == "idle" and current.handset == "down" and not current.silent_hold_active))):
                    await self.app._receive_canonical_event(
                        self.app._identity_event(self.session_id, "ClientRfidScanRejected", {"reason_code": "invalid_client_profile", "scan_generation": generation + 1}),
                        identity_event_authorized=True,
                    )
                return {"reason": "invalid_client_profile"}
            finally:
                card = None
            # A DATA14 ready is a new grant even when scan_started fell out
            # of the queue. Never infer a visitor identity from personal fields.
            if (fingerprint is not None and fingerprint == self._last_accepted_fingerprint
                    and self.facts is not None and prior is not None and prior.profile_ref
                    and prior.mode == "profile_ready" and prior.handset == "down"
                    and not prior.interaction_open and prior.identity_ready_deadline is not None
                    and prior.identity_expires_monotonic is not None
                    and expiry >= prior.identity_expires_monotonic):
                if self.app._identity_scope_live(self.session_id, "personalize"):
                    return {"reason": "duplicate_rfid_suppressed", "auth_status": "duplicate_suppressed"}
                # The live check can drain a newer ready/clear into _deferred_event.
                if generation != self.generation:
                    return {"reason": "stale_profile_context"}
            self.generation += 1
            generation = self.generation
            self.facts = None
            payload = {"request_id": uuid.uuid4().hex,
                       "client_generation": generation,
                       "expires_monotonic": expiry,
                       "ready_deadline": min(expiry, self.app.monotonic_now() + self.app.settings.profile_ready_ttl_s)}
            result = await self.app._receive_canonical_event(
                self.app._identity_event(self.session_id, "ClientProfileReady", payload),
                identity_event_authorized=True, identity_profile=profile,
                identity_current=lambda pending=True: self._ready_current(generation, event, retry_pending=pending))
            # The application may yield after committing the card. A valid
            # handset lift can then own a newer scenario revision while the
            # exact same profile request is still live. The return reason of
            # the earlier transition is not the profile-ownership authority.
            current = self.app.canonical_runtime.sessions.get(self.session_id)
            request_matches = bool(current is not None
                and current.identity_request_id == payload["request_id"]
                and current.profile_ref == profile["profile_ref"])
            if generation == self.generation:
                if request_matches and self.app._identity_scope_live(self.session_id, "personalize"):
                    self._healthy = True
                    self.facts = facts
                    self._last_accepted_fingerprint = fingerprint
                elif (current is None or not current.profile_ref or request_matches
                      or current.identity_request_id == prior_request):
                    # Retire prior app authority on a rejected ready; Max
                    # retains its own source context until an intentional end.
                    await self._retire_ready(generation, payload, prior_request)
            elif request_matches:
                # Retire only the captured app grant after source revocation;
                # the deferred event belongs to the newer source context.
                await self._retire_ready(generation, payload, prior_request)
            return result
        except asyncio.CancelledError:
            if generation is not None and owns_ready():
                await self._retire_ready(generation, payload, prior_request)
            raise
        except Exception:
            if generation is not None and not owns_ready():
                return {'reason': 'stale_profile_context'}
            self._reader_ready = False
            self._healthy = False
            if generation is not None:
                await self._retire_ready(generation, payload, prior_request)
                return {"reason": "client_unavailable"}
            self.generation += 1
            self.facts = None
            await self._clear_context(reason_code="client_unavailable")
            return {"reason": "client_unavailable"}
        finally:
            self._stepping = False

    async def run(self):
        try:
            while not self._closed:
                await self.step()
                await asyncio.sleep(0.05)
        finally:
            self._healthy = False
            try:
                self.clear_client()
                await self._clear_context()
            finally:
                if not self._closed:
                    await self.close()

    async def close(self):
        if self._closed:
            if not self._close_succeeded:
                raise RuntimeError("max_client_shutdown_incomplete")
            return True
        self._closed = True
        self._reader_ready = False
        self._healthy = False
        task, self._task = self._task, None
        pump_error = None
        if task is not None and task is not asyncio.current_task():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
            except Exception as error:
                pump_error = error
        try:
            self.clear_client()
            await self._clear_context()
        finally:
            # Pump is stopped first; close no longer races poll/patient/clear.
            stopped = await asyncio.to_thread(self.client.close)
            self._close_succeeded = stopped is True
            if self._close_succeeded:
                self.app._max_client_boundary = None
        if not self._close_succeeded:
            raise RuntimeError("max_client_shutdown_incomplete")
        if pump_error is not None:
            raise RuntimeError("max_client_pump_cleanup_failed") from pump_error
        return True
