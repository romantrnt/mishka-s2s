"""Private journal ownership and ordered observation; no product state mutations."""
from __future__ import annotations

import asyncio
import contextlib
from collections import deque
from datetime import datetime, timezone
import math
import re
import uuid

from .session_journal import SessionJournal


class SessionJournalMixin:
    def _init_session_journal(self, settings):
        mode = getattr(settings, "session_journal_mode", "off")
        self._dialogue_journal = (SessionJournal(root=settings.dialogue_journal_dir, mode=mode)
                                  if mode in {"session", "file"} else None)
        self._journal_visits = {}
        self._journal_jobs = set()
        self._journal_shutdown_task = None

    def _journal_visit(self, session_id):
        if self._dialogue_journal is None or self._identity_shutdown:
            return None
        visit = self._journal_visits.get(session_id)
        if visit is None:
            visit = {"id": uuid.uuid4().hex, "closed": False, "queue": deque(), "worker": None,
                     "reserved": 0, "characters": 0, "overflow": False, "audio": {}, "audio_by_playback": {}}
            self._journal_visits[session_id] = visit
            self._journal_queue(visit, {"kind": "lifecycle", "state": "started"})
        return visit

    async def _journal_io(self, operation, *args):
        # Cancellation must not release ownership while a native write is running.
        work = asyncio.create_task(asyncio.to_thread(operation, *args))
        interrupted = False
        while True:
            try:
                result = await asyncio.shield(work)
                break
            except asyncio.CancelledError:
                if work.cancelled():
                    raise
                interrupted = True
            except Exception:
                result = False
                break
        if interrupted:
            raise asyncio.CancelledError
        return result

    def _journal_queue(self, visit, event):
        journal = self._dialogue_journal
        reserved = {**event, "at": datetime.now(timezone.utc).isoformat(timespec="microseconds")}
        visit["_journal_stamp"] = reserved["at"]
        if journal.mode == "session":
            return journal.append_event(visit["id"], reserved)
        characters = sum(len(value) for value in reserved.values() if type(value) is str)
        accepted = visit["reserved"] < journal.MAX_EVENTS and visit["characters"] + characters <= journal.MAX_VISIT_CHARS
        if not accepted:
            visit["overflow"] = True
            if not visit["closed"]:
                return False
        else:
            visit["reserved"] += 1
            visit["characters"] += characters
            visit["queue"].append(reserved)
        # A full visit still needs its writer to release backend capacity on close.
        if visit["worker"] is None:
            async def drain():
                try:
                    while visit["queue"]:
                        await self._journal_io(journal.append_event, visit["id"], visit["queue"].popleft())
                    if visit["closed"]:
                        await self._journal_io(journal.finish, visit["id"])
                finally:
                    visit["worker"] = None
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                while visit["queue"]:
                    journal.append_event(visit["id"], visit["queue"].popleft())
                if visit["closed"]:
                    journal.finish(visit["id"])
            else:
                task = visit["worker"] = loop.create_task(drain(), name="mishka-session-journal-write")
                self._journal_jobs.add(task)
                def done(completed):
                    self._journal_jobs.discard(completed)
                    if not completed.cancelled():
                        completed.exception()
                task.add_done_callback(done)
        return accepted

    def _journal_emit(self, session_id, event, *, visit=None, create=False):
        if self._dialogue_journal is None or self._identity_shutdown:
            return False
        if visit is None:
            visit = self._journal_visit(session_id) if create else self._journal_visits.get(session_id)
        if visit is None or visit["closed"] or self._journal_visits.get(session_id) is not visit:
            return False
        accepted = self._journal_queue(visit, event)
        if accepted and event.get("kind") == "input" and event.get("source") in {"voice", "text"}:
            visit["_last_utterance"] = (visit["_journal_stamp"], event.get("text"))
        return accepted

    def _journal_snapshot(self, session_id):
        journal = self._dialogue_journal
        visit = self._journal_visits.get(session_id)
        if journal is None or visit is None or visit["closed"]:
            return {"mode": journal.mode if journal else "off", "events": [], "error": None,
                    "unsaved": False, "visit_id": None}
        snapshot = {**journal.snapshot(visit["id"]), "visit_id": visit["id"]}
        if journal.mode == "file" and (visit["queue"] or visit["worker"] is not None):
            snapshot["unsaved"] = True
        if visit["overflow"]:
            from .session_journal import _ERRORS
            snapshot["error"] = {"code": "overflow", "message": _ERRORS["overflow"]}
        # Optional, opt-in, current-visit, memory-only projection; no patient/registry names.
        # Match BOTH anchors against records actually returned by storage. File mode can lag.
        if self._journal_visits.get(session_id) is visit and not visit["closed"] and not snapshot["error"]:
            records = snapshot.get("events", [])
            index = {}
            for row in records:
                key = (row["kind"], row["at"])
                index[key] = row if key not in index else None  # ambiguous clock: do not attribute
            annotations = []
            for stamp, reason, name, uttered_at in visit.get("_name_receipts", ()):
                row = index.get(("decision", stamp))
                if not row or row.get("accepted") is not True or row.get("reason") != reason:
                    continue
                rec = {"after": row["sequence"], "name": name}
                source = index.get(("input", uttered_at))
                if name and source and source["sequence"] < row["sequence"] and source.get("source") in {"voice", "text"}:
                    text = source.get("text") or ""
                    found = list(re.finditer(r"(?<![\w-])"+re.escape(name)+r"(?![\w-])", text, re.I))
                    if len(found) == 1:
                        rec.update(input=source["sequence"], literal=found[0][0])
                annotations.append(rec)
            if annotations:
                snapshot["addressing"] = {"visit_id": visit["id"], "changes": annotations}
        return snapshot

    @staticmethod
    def _journal_name_receipt(visit, kind, current, previous, decision, text):
        # Source of truth is what canonical onboarding actually stored for this guest,
        # not ASR confidence, a profile on a card, a guessed name or an assistant reply.
        def guest(st):
            n = getattr(st, "display_name", None)
            if (getattr(st, "profile_status", None) == "anonymous" and getattr(st, "onboarding_name_collected", False)
                    and isinstance(n, str) and 1 <= len(n) <= 64
                    and all(c.isalpha() or c in "-’' " for c in n) and any(c.isalpha() for c in n)):
                return n
            return None
        before, now = guest(previous), guest(current)
        last = visit.pop("_last_utterance", None) if kind == "SpeechReceived" else None
        source = last[0] if last and isinstance(text, str) and last[1] == text else None
        if decision == "exhibition_name_confirmation_started":
            visit["_candidate_source"] = (getattr(current, "pending_name", None), source)
        if now == before: return
        if now and decision not in {"exhibition_age_question_started", "exhibition_name_corrected"}: return
        candidate = visit.pop("_candidate_source", None)
        if now and candidate and candidate[0] == now and getattr(previous, "pending_name", None) == now:
            source = candidate[1]
        previous_receipts = visit.get("_name_receipts", ())
        if now is None and (not previous_receipts or previous_receipts[-1][2] is None): return
        visit["_name_receipts"] = (*previous_receipts, (visit["_journal_stamp"], decision, now, source))

    def _end_journal_visit(self, session_id):
        visit = self._journal_visits.get(session_id)
        if visit is None:
            return
        for handle in tuple(visit["audio"].values()):
            self._journal_audio_state(handle, "cancelled")
        visit["audio"].clear()
        visit["audio_by_playback"].clear()
        self._journal_visits.pop(session_id, None)
        visit["closed"] = True  # Revoke before any storage await or late callback.
        self._journal_queue(visit, {"kind": "lifecycle", "state": "ended"})
        if self._dialogue_journal.mode == "session":
            self._dialogue_journal.finish(visit["id"])

    def _close_dialogue_journal(self):
        journal = self._dialogue_journal
        if journal is None or self._journal_shutdown_task is not None:
            return
        for session_id in tuple(self._journal_visits):
            self._end_journal_visit(session_id)
        if journal.mode == "session":
            journal.close()
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            with contextlib.suppress(Exception):
                journal.close()
            return
        async def close():
            await asyncio.gather(*tuple(self._journal_jobs), return_exceptions=True)
            await self._journal_io(journal.close)
        self._journal_shutdown_task = loop.create_task(close(), name="mishka-session-journal-close")

    def _private_extended_age_answer(self, mode, text):
        if (mode not in {"exhibition_age_prompt", "exhibition_age_hint", "exhibition_age_selection"}
                or not getattr(getattr(self, "canonical_runtime", None), "exhibition_mode", False)):
            return False
        from .canonical_contract import is_private_extended_age_only
        return is_private_extended_age_only(text)

    def _journal_asr(self, session_id, audio_result, *, capture_mode=None):
        if self._dialogue_journal is None:
            return
        stt = getattr(audio_result, "stt", None)
        failure = getattr(getattr(audio_result, "turn", None), "fallback_reason", None)
        if stt is None and failure != "stt_failure":
            if failure in {"vad_failure", "audio_too_long"}:
                self._journal_emit(session_id, {"kind": "error", "code": failure,
                    "stage": "vad", "reaction": "retry_input"}, create=True)
            return  # Collecting/pre-roll frames are not recognition events.
        text = getattr(stt, "text", None)
        recognized = type(text) is str and bool(text.strip())
        event = {"kind": "input", "source": "voice", "recognized": recognized,
                 "label": "ASR выдал текст (непроверенная гипотеза)" if recognized else "Речь не распознана"}
        if recognized:
            runtime = getattr(self, "canonical_runtime", None)
            owner = runtime.sessions.get(session_id) if runtime is not None else None
            if self._private_extended_age_answer(capture_mode or getattr(owner, "mode", None), text):
                event["text"] = "Ответ о возрасте скрыт"
                event["label"] = "Распознан ответ на вопрос о возрасте"
            else:
                event["text"] = text
        confidence = getattr(stt, "confidence", None)
        if type(confidence) in {int, float} and 0 <= confidence <= 1 and math.isfinite(confidence):
            event["confidence"] = confidence
        self._journal_emit(session_id, event, create=True)
        if failure == "stt_failure":
            self._journal_emit(session_id, {"kind": "error", "code": "stt_failure",
                "stage": "stt", "reaction": "retry_input"})

    def _journal_voice_rejected(self, session_id, *, reason: str, code: str, stage: str | None = None, mode: str | None = None):
        if self._dialogue_journal is None:
            return
        visit = self._journal_visits.get(session_id)
        if visit is None:
            return
        human_reasons = {
            "stt_low_confidence": "низкая уверенность ASR",
            "stale_session_generation": "устаревшая фаза или версия состояния",
            "handset_changed": "изменилось состояние трубки",
            "initiative_offer_waiting": "ожидается завершение подсказки",
            "profile_replacing": "обновляется профиль",
            "stale_profile_context": "устаревший контекст профиля",
        }
        detail = human_reasons.get(code) or code
        if stage == "phase_after_safety" and code == "stale_session_generation":
            detail = "устаревшая фаза после проверки безопасности"
        elif stage == "lifecycle_after_safety" and code == "stale_session_generation":
            detail = "сессия сменилась после проверки безопасности"
        elif stage == "lifecycle_before_safety":
            detail = "сессия устарела до проверки безопасности"
        current_mode = mode or getattr(self.canonical_runtime.sessions.get(session_id), "mode", "idle")
        self._journal_emit(session_id, {
            "kind": "decision",
            "accepted": False,
            "action": "SpeechReceived",
            "reason": reason,
            "code": code,
            "from_mode": current_mode,
            "to_mode": current_mode,
            "label": f"Команда не принята: {detail}",
        }, visit=visit)

    def _journal_transition(self, event, previous, current, decision, effects, text, *, accepted, ending):
        if self._dialogue_journal is None:
            return
        sid, kind = event.session_id, event.event_type
        if kind == "SessionStarted" and accepted:
            self._end_journal_visit(sid)
            if getattr(current, "interaction_open", False):
                self._journal_visit(sid)
            ending = False
        visit = self._journal_visits.get(sid)
        if visit is None and not ending and (kind in {"HandsetLifted", "ButtonPressed", "SpeechReceived", "SessionStarted"}):
            visit = self._journal_visit(sid)
        if visit is None:
            return
        if kind in {"ButtonPressed", "ButtonReleased", "ButtonHeld", "ButtonLongHeld"}:
            button = event.payload.get("button_id")
            if type(button) is int and 1 <= button <= 7:
                self._journal_emit(sid, {"kind": "input", "source": "button", "button_id": button,
                    "edge": {"ButtonPressed": "pressed", "ButtonReleased": "released", "ButtonHeld": "hold", "ButtonLongHeld": "hold"}[kind]}, visit=visit)
        elif kind in {"HandsetLifted", "HandsetPlaced"}:
            self._journal_emit(sid, {"kind": "input", "source": "handset",
                "handset": "up" if kind == "HandsetLifted" else "down"}, visit=visit)
        elif kind == "SpeechReceived" and event.source != "uart_audio" and type(text) is str and text.strip():
            private_age = self._private_extended_age_answer(getattr(previous, "mode", None), text)
            self._journal_emit(sid, {"kind": "input", "source": "text",
                **({"label": "Получен ответ на вопрос о возрасте", "text": "Ответ о возрасте скрыт"}
                   if private_age else {"text": text})}, visit=visit)
        decision_event = {"kind": "decision", "accepted": bool(accepted),
            "action": kind, "reason": decision,
            "from_mode": getattr(previous, "mode", "idle"), "to_mode": getattr(current, "mode", "idle")}
        if decision == "dialogue_idle_menu":
            decision_event["label"] = "Возврат в главное меню после минуты тишины"
        elif decision == "exhibition_age_selected":
            decision_event["label"] = "Возраст выбран"
        elif kind == "SpeechReceived" and decision in {
            "exhibition_age_unrecognized", "exhibition_age_button_hint",
            "exhibition_age_clarification_started", "exhibition_age_range_unresolved",
            "exhibition_menu_repeat_unclear", "input_safety_retry",
        }:
            reject_labels = {
                "exhibition_age_unrecognized": "возраст не распознан",
                "exhibition_age_button_hint": "возраст не распознан, предложена кнопка",
                "exhibition_age_clarification_started": "нужно уточнить возраст",
                "exhibition_age_range_unresolved": "возраст не однозначен",
                "exhibition_menu_repeat_unclear": "ответ не распознан",
                "input_safety_retry": "требуется повтор",
            }
            decision_event["label"] = f"Команда не принята: {reject_labels[decision]}"
        if self._journal_emit(sid, decision_event, visit=visit) and accepted and not ending:
            self._journal_name_receipt(visit, kind, current, previous, decision, text)
        self._journal_game_transition(sid, previous, current, event, decision, effects, text, visit)
        if kind == "AudioFailed":
            self._journal_emit(sid, {"kind": "error", "code": "audio_failed", "stage": "playback",
                "reaction": "canonical_recovery"}, visit=visit)
        if ending:
            self._end_journal_visit(sid)

    def _journal_game_transition(self, sid, previous, current, event, reason, effects, text, visit):
        from .game_engine import ALL_GAME_SPECS, current_challenge
        before = getattr(previous, "game_engine_state", None)
        after = getattr(current, "game_engine_state", None)
        mode = getattr(current, "mode", "idle")
        engine = after if mode == "game_active" else before
        if engine is None:
            return
        game_id = engine.game_id
        title = next((s.display_title for s in ALL_GAME_SPECS if s.game_id == game_id), game_id)
        # Journal rounds start at one; answers retain the round before advancement.
        base = {"kind": "game", "game_id": game_id, "game_name": title, "round": engine.round + 1}
        def emit(phase, **fields):
            self._journal_emit(sid, {**base, "phase": phase, **fields}, visit=visit)
        entering = mode == "game_active" and (before is None or getattr(previous, "mode", None) != "game_active" or before.run_id != after.run_id)
        if entering:
            emit("started")
        answer_results = {"game_progress": "correct", "game_completed": "correct",
            "game_sequence_partial": "correct", "game_retry": "incorrect", "game_sequence_retry": "incorrect",
            "game_early_release": "incorrect", "game_pair_partial": "accepted",
            "game_waiting_overlap": "accepted", "game_holding": "accepted", "game_free_play": "accepted"}
        if (event.event_type in {"ButtonPressed", "ButtonReleased", "SpeechReceived"} and before is not None
                and getattr(previous, "mode", None) == "game_active"
                and (reason in answer_results or reason == "word_game_turn")):
            button = event.payload.get("button_id")
            answer = text if type(text) is str and text.strip() else str(button) if type(button) is int else None
            if answer:
                emit("answer", answer=answer, round=before.round + 1)
                if game_id != "word_game":
                    emit("result", result=answer_results[reason], round=before.round + 1)
        if mode != "game_active" and getattr(previous, "mode", None) == "game_active":
            emit("completed" if reason in {"game_completed", "word_game_finished"} else "cancelled")
        task_fields = ("round", "target", "pattern", "found", "phase", "answer_index")
        task_changed = after is not None and (entering or before is None
            or any(getattr(before, field) != getattr(after, field) for field in task_fields))
        if after is not None and (entering or (before is not None and after.round != before.round)):
            emit("round")
            challenge = current_challenge(after)
            if challenge is not None:
                question = challenge.prompt + " " + " ".join(f"{button}. {value}" for button, value in challenge.options)
                emit("question", question=question)
        if mode == "game_active" and task_changed and current_challenge(after) is None:
            task = self._journal_light_task(after)
            if task:
                emit("question", question=task, label="Световое задание")
        timer_hint = (event.event_type == "GameTimer" and before is not None and after is not None
                      and after.hints_emitted > before.hints_emitted)
        if (reason == "game_wait_hint" or timer_hint) and not any(e.get("type") == "game_prompt" for e in effects):
            task = self._journal_light_task(engine)
            if task:
                emit("hint", hint=task, label="Световая подсказка")
        for effect in effects:
            if effect.get("type") == "game_prompt" and type(effect.get("prompt")) is str and effect["prompt"].strip():
                emit("hint" if effect.get("is_hint") else "question",
                     **({"hint": effect["prompt"]} if effect.get("is_hint") else {"question": effect["prompt"]}))

    @staticmethod
    def _journal_light_task(engine):
        from .game_engine import desired_buttons, game_answer_buttons
        if engine.game_id in {"catch_light", "hold_light"}:
            verb = "Удерживай" if engine.game_id == "hold_light" else "Нажми"
            return f"{verb} кнопку {engine.target}."
        if engine.game_id in {"find_pair", "press_together"}:
            buttons = ", ".join(map(str, desired_buttons(engine)))
            if buttons:
                verb = "Нажми одновременно" if engine.game_id == "press_together" else "Нажми горящие кнопки"
                return f"{verb}: {buttons}."
        if engine.game_id == "repeat_pattern":
            pattern = ", ".join(map(str, engine.pattern))
            phase = {"instruction": "объяснение", "demonstrate": "показ", "playing": "повторение"}.get(engine.phase, "ожидание")
            return f"Последовательность: {pattern}. Этап: {phase}. Уже введено элементов: {engine.answer_index}."
        if engine.game_id in {"free_lights", "visual_free_play"}:
            buttons = ", ".join(map(str, game_answer_buttons(engine)))
            return f"Свободная игра со светом: нажимай кнопки {buttons}."
        return None

    def _journal_recorded_plan(self, session_id, response_id, asset_id):
        if self._dialogue_journal is None or session_id not in self._journal_visits:
            return None
        text = label = None
        try:
            asset = self.voice_manifest.resolve(response_id)
            if (isinstance(asset, dict) and asset.get("status") == "approved"
                    and str(asset.get("asset_path")) == asset_id):
                text = asset.get("transcript")
            if not text:
                story = self.canonical_runtime.stories.get_verified(response_id)
                if isinstance(story, dict) and story.get("audio_file") == asset_id:
                    title = story.get("display_title")
                    if type(title) is str and 0 < len(title) <= 180:
                        label = title + ": точный текст записи недоступен"
        except (OSError, ValueError, TypeError):
            pass  # Only verified public asset metadata is eligible for journal text.
        return self._journal_audio_plan(session_id, response_id, text, "recorded", label=label)

    def _journal_private_output(self, sid):
        """Use current clinical output provenance, never name/profile visit taint."""
        state = self.canonical_runtime.sessions.get(sid)
        owner = self._active_audio.get(sid) or {}
        if (state is None or owner.get("content_id") != state.active_audio_id
                or owner.get("playback_lease") != state.playback_lease
                or owner.get("generation") != self._session_epochs.get(sid, 0)):
            return False
        return state.active_audio_id == "TYPED_CARD_DOCTORS" or (
            state.active_audio_id == "TYPED_SCHEDULE" and owner.get("_schedule_public") is not True)

    def _journal_output_observer(self, sid, visit, current):
        if self._dialogue_journal is None or visit is None:
            return None
        private = self._journal_private_output(sid)
        owner_task = asyncio.current_task()
        handles = {}
        def observe(event):
            if visit["closed"] or self._journal_visits.get(sid) is not visit:
                return
            key = (event.get("turn_id"), event.get("token"), event.get("chunk_index"))
            handle = handles.get(key)
            if not current() and (event.get("state") != "cancelled" or handle is None):
                return
            if owner_task is not None and owner_task.cancelling() and event.get("state") != "cancelled":
                return
            if event.get("state") == "planned":
                handles[key] = self._journal_audio_plan(sid, "DIALOGUE", event.get("text"), "dialogue", private=private, visit=visit)
            else:
                if handle is not None:
                    self._journal_audio_state(handle, event.get("state"))
                    if event.get("state") in {"completed", "cancelled", "failed"}:
                        handles.pop(key, None)
                if event.get("state") == "failed":
                    self._journal_emit(sid, {"kind": "error", "code": "response_audio_failed",
                        "stage": "audio_pipeline", "reaction": "safe_fallback"}, visit=visit)
        return observe

    def _journal_audio_plan(self, session_id, response_id, text, source, private=False, *, visit=None, label=None):
        if self._dialogue_journal is None:
            return None
        visit = visit or self._journal_visits.get(session_id)
        if visit is None or visit["closed"]:
            return None
        if response_id == "INITIATIVE_OFFER":
            private = private or self._journal_private_output(session_id)
        handle = {"session_id": session_id, "visit": visit, "response_id": uuid.uuid4().hex, "states": set()}
        event = {"kind": "output", "source": source, "response_id": handle["response_id"], "state": "planned"}
        if not private and type(text) is str and text.strip():
            event["text"] = text
        else:
            event["label"] = "Личная реплика: текст не сохраняется" if private else label or "Точный текст записи недоступен"
        if not private and label:
            event["label"] = label
        if not self._journal_emit(session_id, event, visit=visit):
            return None
        visit["audio"][handle["response_id"]] = handle
        owner = self._active_audio.get(session_id)
        if owner is not None and owner.get("content_id") == response_id:
            handle["owner"] = tuple(owner.get(key) for key in ("content_id", "token", "playback_id", "playback_lease", "generation"))
            visit["audio_by_playback"][owner["playback_id"]] = handle
        return handle

    def _journal_audio_for_lease(self, session_id, owner):
        if self._dialogue_journal is None or owner is None:
            return None
        visit = self._journal_visits.get(session_id)
        if visit is None or visit["closed"]:
            return None
        handle = visit["audio_by_playback"].get(owner.get("playback_id"))
        binding = tuple(owner.get(key) for key in ("content_id", "token", "playback_id", "playback_lease", "generation"))
        return handle if handle is not None and handle.get("owner") == binding else None

    def _journal_audio_capture(self, playback_handle):
        if self._dialogue_journal is None:
            return None
        owner = self._active_audio.get(playback_handle.session_id)
        if owner is None or any(owner.get(key) != value for key, value in (
                ("content_id", playback_handle.response_id), ("token", playback_handle.token),
                ("playback_id", playback_handle.playback_id), ("playback_lease", playback_handle.playback_lease),
                ("generation", playback_handle.generation))):
            return None
        return self._journal_audio_for_lease(playback_handle.session_id, owner)

    def _journal_audio_state(self, handle, state, duration_ms=None):
        if (self._dialogue_journal is None or handle is None
                or state not in {"queued", "dispatch_started", "started", "completed", "cancelled", "failed"}
                or state in handle["states"] or handle["states"] & {"completed", "cancelled", "failed"}):
            return False
        event = {"kind": "playback", "state": state, "response_id": handle["response_id"]}
        if type(duration_ms) is int and duration_ms >= 0:
            event["duration_ms"] = duration_ms
        accepted = self._journal_emit(handle["session_id"], event, visit=handle["visit"])
        if accepted:
            handle["states"].add(state)
            if state in {"completed", "cancelled", "failed"}:
                handle["visit"]["audio"].pop(handle["response_id"], None)
                binding = handle.get("owner")
                if binding is not None and handle["visit"]["audio_by_playback"].get(binding[2]) is handle:
                    handle["visit"]["audio_by_playback"].pop(binding[2], None)
        return accepted
