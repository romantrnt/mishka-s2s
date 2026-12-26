"""RAM-only committed dialogue, independent of in-flight speech generations."""
from __future__ import annotations

import asyncio
import copy
import re


_INFORMATION_CAPABILITIES = {"date": None, "weather": None, "schedule": "schedule", "what_next": "schedule",
                             "where_now": "schedule", "card_doctors": "personalize"}
_PRIVATE_INFORMATION_LABELS = {"schedule": "расписании", "what_next": "следующем занятии", "where_now": "текущем занятии",
                               "card_doctors": "врачах в карточке"}


def visit_interest(text: str, *, current: str | None = None) -> str | None:
    """One checked detail, '' to clear, None for an unrelated turn."""
    from .story_creative_context import extract_story_context_hint
    from .word_game import _morphology
    value = ' '.join((text or '').casefold().split()).strip(' .!…')
    if '?' in value or len(value) > 160:
        return None
    if re.match(r'^(?:(?:я |мне )?(?:больше )?не хочу об этом|'
                r'забудь|давай о другом|не запоминай)\b', value):
        return ''
    dislike = re.match(r'^(?:я |мне )?(?:больше )?не (?:люблю|нравится|нравятся)\b(.*)$', value)
    if dislike:
        if current is None:
            return ''
        tail = dislike[1].strip(' ,.:;—–-')
        if not tail or re.fullmatch(r'(?:это|об этом|их|его|е[её]|такое)', tail):
            return ''
        cur = current.casefold().replace('ё', 'е')
        folded_tail = tail.replace('ё', 'е')
        if cur in folded_tail or folded_tail in cur:
            return ''
        morph = _morphology()
        if morph is not None:
            cur_lemmas = {p.normal_form for w in re.findall(r'[а-яё]+', cur) for p in morph.parse(w) if p.is_known}
            tail_lemmas = {p.normal_form for w in re.findall(r'[а-яё]+', folded_tail) for p in morph.parse(w) if p.is_known}
            if cur_lemmas and (cur_lemmas & tail_lemmas):
                return ''
        return None
    answer = re.fullmatch(r'(?:(?:я )?(?:очень )?люблю|мне (?:очень )?нрав(?:ится|ятся)) (.+)', value)
    if not answer:
        return None
    # The same closed noun vocabulary as 3→6. No invented story, name,
    # reported speech or private phrase becomes a personal interest.
    hint = extract_story_context_hint(value)
    if not hint:
        # Keep only a verified noun if a simple modifier is outside that vocabulary.
        plain = re.sub(r' (?:старые|новые|разные|настоящие) ([а-яё]+)$', r' \1', value)
        if plain != value:
            hint = extract_story_context_hint(plain)
    if not hint:
        return None
    # Do not broaden a named hobby («плавать» does not mean all sports).
    if answer[1] in {'плавать', 'петь', 'танцевать', 'рисовать'}:
        return answer[1]
    topic = hint[0]
    morph = _morphology()
    if morph is None:
        # Keep the fallback narrow when names cannot be disambiguated.
        return topic if topic in {'поезда', 'космос', 'море', 'музыка', 'динозавров'} else None
    if any({'Name', 'Surn', 'Patr'} & set(parse.tag.grammemes)
           for word in re.split(r'[ -]', topic) for parse in morph.parse(word) if parse.is_known):
        return None
    return topic


def _follows_opening_topic(value):
    """Only resolve a missing subject. Never infer an action or a new interest."""
    if not value or len(value) > 120:
        return False
    value = re.sub(r'^(?:а|ну|и|вот),? ', '', value)
    if re.search(r'\b(?:нет|теперь|другом|другое|забудь|лучше|потом|стоп|хватит|вместо|насчет)\b', value):
        return False
    if re.search(r'\bэто (?:за |так(?:ое|ая|ой|ие) |про |не )', value):
        return False  # «Что это за игра ...?» names a new subject.
    # Negating a property in a question is not a refusal to discuss it.
    if re.search(r'\bне\b', value):
        return bool(re.fullmatch(
            r'(?:(?:почему|зачем|как) )?(?:он|она|оно|они) не '
            r'(?!(?:хочет|хотят|про|о|об)\b)[а-я]+(?:ет|ют|ут|ат|ят|ит)(?: [а-я]+){0,2}', value))
    return bool(re.fullmatch(
        r'(?:да|ага|хочу|давай)(?: еще| подробнее)?|'
        r'(?:(?:ты|давай ты)(?: сам)? )?расскажи(?: мне)?(?: сам)?'
        r'(?: еще| подробнее| что[ -]нибудь(?: интересное)?| побольше| про них(?: сам)?)?|'
        r'что (?:ты )?(?:об этом|о них|про них) знаешь|'
        r'(?:что|как) (?:там|в нем|в ней) (?:делать|можно (?:с?делать|построить)|играть)|'
        r'(?:(?:кто|что|как|где|почему|зачем|когда|сколько|какие|чем|расскажи|про|о|об|у|в|мне) ){0,4}'
        r'(?:он|она|оно|они|его|ее|их|них|нем|ней|него|нее|ему|ей|им|ними|это)(?: [а-я]+){0,6}|'
        r'что едят|где живут|какие бывают|почему|зачем|как', value))


class DialogueMemoryMixin:
    def _chat_prompt_owner(self, sid, state):
        if (state is None or state.mode != 'bear_dialogue' or not state.interaction_open
                or not state.audio_open or state.handset != 'up' or state.support_conversation_choice
                or state.safety_severity != 'none' or state.dialogue_memory.status == 'expired'
                or (state.dialogue_memory.expires_at is not None and self.now() >= state.dialogue_memory.expires_at)
                or (self.optional_identity and state.identity_request_id
                    and not self._identity_scope_live(sid, 'personalize'))):
            return None
        return (self._session_epochs.get(sid, 0), self._profile_context_generations.get(sid, 0),
                getattr(state, '_navigation_epoch', 0), state.profile_ref, state.identity_request_id)

    def _remember_spoken_prompt(self, sid, handle, base, text):
        """Record normalized words dispatched to the owned sink, never a planned effect.

        The private receipt includes the physical playback ID, not only canonical
        content or a session token. It is not part of an effect or public lease.
        """
        from .clinic_content import FREE_CHAT_INTROS, DEFAULT_DIALOGUE_INTRO, DEFAULT_DIALOGUE_RETURN
        state = self.canonical_runtime.sessions.get(sid)
        owner = self._chat_prompt_owner(sid, state)
        if (owner is None or handle.response_id not in {'DIALOGUE_INTRO', 'DIALOGUE_RETURN'}
                or state.active_audio_id != handle.response_id or state.playback_lease != handle.playback_lease
                or base not in FREE_CHAT_INTROS | {DEFAULT_DIALOGUE_INTRO, DEFAULT_DIALOGUE_RETURN,
                    'Как тебе игра? Чтобы вернуться в меню, нажми стрелочку.'}):
            return
        if not isinstance(text, str):
            return
        actual = self.bounded_s2s.normalizer.normalize(text)
        if not actual:
            return
        active = self._active_audio.get(sid)
        if (active is None or (active.get('content_id'), active.get('playback_lease'), active.get('playback_id'),
                active.get('token'), active.get('generation')) != (handle.response_id, handle.playback_lease,
                    handle.playback_id, handle.token, handle.generation)):
            return
        from .canonical_contract import _SpokenPromptReceipt
        state.dialogue_memory.pending_spoken_prompt = _SpokenPromptReceipt(owner, handle.response_id,
            handle.playback_lease, handle.playback_id, handle.token, handle.generation, actual)

    def _finish_spoken_prompt(self, sid, state, previous_state, event_type, payload):
        """Commit once on the current natural terminal; failure/stop never becomes speech."""
        if state is None:
            return
        memory = state.dialogue_memory
        receipt = memory.pending_spoken_prompt
        if receipt is None:
            return
        content_id, lease, spoken = receipt.response_id, receipt.playback_lease, receipt.text
        if receipt.owner != self._chat_prompt_owner(sid, state):
            memory.pending_spoken_prompt = None
            return
        exact_terminal = (event_type == 'AudioCompleted' and previous_state is not None
            and previous_state.active_audio_id == content_id and previous_state.playback_lease == lease
            and payload.get('response_id', payload.get('content_id')) == content_id
            and payload.get('playback_lease') == lease and payload.get('playback_id') == receipt.playback_id
            and str(payload.get('token')) == str(receipt.token)
            and str(payload.get('generation')) == str(receipt.generation)
            and getattr(state, '_native_chat_natural_terminal', None)
                == (content_id, lease, state.state_version)
            and state.active_audio_id is None and state.playback_lease is None)
        if exact_terminal:
            memory.pending_spoken_prompt = None
            context = self._bounded_dialogue_context(sid)
            # An assistant-only utterance is not a child turn; no fake user message,
            # no increment of the child's turn budget, no additional retention.
            if len(spoken) <= self.bounded_s2s.config.max_history_chars:
                if context.turns == 0 and not any(question for question, _ in context.history):
                    # No generation budget was opened by a child turn yet.
                    context._starter_only_context = True
                context.history = self.bounded_s2s._bound_history(context.history + [('', spoken)], protect_last=True)
            memory.chat_invited = True
            # A genuinely completed authored introduction can now greet the
            # listener (including silent selection -> pickup, where the
            # ordinary welcome was not played). Use the same visit greeting
            # fact as a completed welcome, never a planned/faulted prompt.
            # Otherwise a child's returned greeting is misread as the first
            # greeting and the next generated sentence greets them again.
            from .system_prompt import greeting_response_kind
            if content_id == 'DIALOGUE_INTRO' and greeting_response_kind(spoken, state.display_name):
                memory.greeting_exchanged = True
                context.greeting_exchanged = True
        elif state.playback_lease != lease or event_type == 'AudioFailed':
            memory.pending_spoken_prompt = None

    def _opening_subject(self, sid, state, reason, verified_text, *, reset,
                         event_type=None, event_payload=None, effects=()):
        """One owner-scoped public context slot: declared topic OR completed invitation."""
        from .clinic_content import opening_cue
        from .voice_controls import opening_subject, command_text, _declared_topic
        memory = state.dialogue_memory
        intro = next((e.get('text') for e in effects
                      if e.get('type') == 'dialogue_prompt' and e.get('content_id') == 'DIALOGUE_INTRO'
                      and e.get('playback_lease') == state.playback_lease
                      and opening_cue(e.get('text'))), None)
        boundary = reason == 'dialogue_role_boundary' and state.active_audio_id == 'DIALOGUE_RECOVERY'
        if not memory.opening_subject and reason != 'voice_open_activity' and not intro and not boundary:
            return None
        owner = (self._session_epochs.get(sid, 0), self._profile_context_generations.get(sid, 0))
        if (reset or state.mode != 'bear_dialogue' or not state.interaction_open
                or state.support_conversation_choice or state.safety_severity != 'none'
                or memory.status == 'expired'
                or (memory.expires_at is not None and self.now() >= memory.expires_at)
                or (self.optional_identity and state.identity_request_id
                    and not self._identity_scope_live(sid, 'personalize'))):
            memory.opening_subject = None
            return None
        previous = memory.opening_subject
        if previous and previous[0] != owner:
            previous = memory.opening_subject = None
        if reason == 'voice_open_activity' and verified_text and state.active_audio_id == 'DIALOGUE_INTRO':
            subject = opening_subject(verified_text)
            if subject:
                memory.opening_subject = (owner, subject)
                return None
        if intro and state.active_audio_id == 'DIALOGUE_INTRO':
            memory.opening_subject = (owner, ('invitation', state.playback_lease, False, intro))
            return None
        if boundary:
            from .public_chat_topics import spoken_topic_opening
            label = (event_payload or {}).get('subject')
            if isinstance(label, str) and spoken_topic_opening(label):
                memory.opening_subject = (owner, ('boundary', state.playback_lease, False, label))
            return None
        pending = previous[1] if previous and isinstance(previous[1], tuple) else None
        if pending and pending[0] == 'boundary':
            payload = event_payload or {}
            if (event_type == 'AudioCompleted' and reason == 'dialogue_recovery_finished'
                    and payload.get('response_id') == 'DIALOGUE_RECOVERY' and payload.get('playback_lease') == pending[1]):
                memory.opening_subject = (owner, pending[3])
            elif (state.playback_lease != pending[1] or event_type in {'SpeechStarted', 'AudioFailed'}
                  or verified_text):
                memory.opening_subject = None
            return None
        if pending and event_type == 'AudioCompleted':
            payload = event_payload or {}
            if (reason == 'dialogue_prompt_finished' and payload.get('response_id') == 'DIALOGUE_INTRO'
                    and payload.get('playback_lease') == pending[1]):
                memory.chat_invited = True
                memory.opening_subject = (owner, (pending[0], pending[1], True, pending[3]))
            return None
        if pending and (event_type == 'AudioFailed' or (event_type == 'SpeechStarted' and not pending[2])):
            memory.opening_subject = None
            return None
        # Yielding the floor is not an answer. Keep only the visitor's
        # verified topic, under the same visit and profile ownership above.
        if not verified_text or (reason == 'dialogue_wait_for_child' and previous and isinstance(previous[1], str)):
            return None
        memory.opening_subject = None
        if previous and previous[0] == owner and reason == 'dialogue_turn':
            if pending:
                if not pending[2]:
                    return None
                # A new subject replaces the invitation even when it has no
                # approved public label. Its raw text stays in the user turn.
                return opening_subject(verified_text) if _declared_topic(verified_text) else pending[3]
            from .dialogue_boundary import boundary_kind
            if (_follows_opening_topic(command_text(verified_text)) or boundary_kind(verified_text)
                    or (_declared_topic(verified_text) and opening_subject(verified_text) == previous[1])):
                return previous[1]
            # A declared, bounded topic is not a persistent interest. When the
            # visitor redirects before answering, remove only that already-spoken
            # introductory referent, not any completed conversational exchange.
            from .public_chat_topics import spoken_topic_opening, topic_opening_variants
            context = self.conversation_contexts.get(sid)
            old_prompt = spoken_topic_opening(previous[1])
            if context is not None and old_prompt and context.history:
                approved = (old_prompt, *topic_opening_variants(previous[1]))
                visitor, spoken = context.history[-1]
                if visitor == '' and any(spoken == self.bounded_s2s.normalizer.normalize(line) for line in approved):
                    context.history.pop()
        return None

    def _information_context(self, session_id):
        current = self.conversation_contexts.get(session_id)
        if current is not None and getattr(current, "_game_id", None) is None:
            return current
        state = self.canonical_runtime.sessions.get(session_id)
        if state is not None and state.mode == "support_intake":
            return None
        caller = self._game_callers.get(session_id)
        return caller["context"] if caller else None

    def _information_owner(self, session_id):
        state = self.canonical_runtime.sessions.get(session_id)
        return (self._session_epochs.get(session_id, 0), getattr(state, "profile_ref", None),
                getattr(state, "identity_request_id", None))

    def _current_information(self, session_id):
        context = self._information_context(session_id)
        entries = getattr(context, "_approved_information", {})
        owner, now = self._information_owner(session_id), self.monotonic_now()
        state = self.canonical_runtime.sessions.get(session_id)
        for kind, receipt in tuple(entries.items()):
            capability = _INFORMATION_CAPABILITIES.get(kind)
            if (kind not in _INFORMATION_CAPABILITIES or receipt["owner"] != owner
                    or now >= receipt["expires_at"] or state is None or state.safety_severity != "none"
                    or (capability and receipt["status"] == "available"
                        and (state.profile_status != "identified" or not self._identity_scope_live(session_id, capability)))):
                entries.pop(kind, None)
        return entries

    def _approved_information_facts(self, session_id):
        state = self.canonical_runtime.sessions.get(session_id)
        if state is None or not state.interaction_open or state.mode not in {"bear_dialogue", "support_intake"}:
            return {}
        return {kind: {key: value for key, value in receipt.items()
                       if key in {"status", "text", "source", "question", "delivered", "private_values"}}
                for kind, receipt in self._current_information(session_id).items()}

    def _remember_typed_information(self, session_id, kind, question, info, *, available, weather_scope=None, weather_query=None):
        if kind not in _INFORMATION_CAPABILITIES:
            return
        state = self.canonical_runtime.sessions.get(session_id)
        if state is None or not state.interaction_open or state.safety_severity != "none":
            return
        context = self._information_context(session_id)
        if context is None:
            context = self._bounded_dialogue_context(session_id)
        entries = self._current_information(session_id)
        text = info.get("text") if isinstance(info, dict) else None
        source = info.get("source") if isinstance(info, dict) else None
        receipt = {"owner": self._information_owner(session_id), "status": "available" if available else "unavailable",
                   "expires_at": self.monotonic_now() + state.dialogue_memory.ttl_seconds,
                   "delivered": False, "content_id": state.active_audio_id, "lease": state.playback_lease,
                   "weather_scope": weather_scope}
        if kind == "weather" and isinstance(weather_query, str) and 0 < len(weather_query) <= 512:
            receipt["weather_query"] = weather_query
        if _INFORMATION_CAPABILITIES[kind]:
            # Doctor/appointment values remain in the typed renderer, never in
            # the general model's prompt or its conversational history.
            receipt["private_values"] = "withheld"
        else:
            receipt["question"] = str(question or "")[:self.settings.max_input_chars]
            if isinstance(text, str) and 0 < len(text) <= 1024:
                receipt["text"] = text
            elif available:
                receipt["status"] = "unavailable"
            if isinstance(source, str) and len(source) <= 120:
                receipt["source"] = source
        entries.pop(kind, None)
        entries[kind] = receipt
        context._approved_information = entries

    def _finish_information_delivery(self, session_id, event_type, previous_state, state, payload):
        context = self._information_context(session_id)
        for kind, receipt in self._current_information(session_id).items():
            # A public clarification is a new answer but is never added to model history.
            # «Повтори» must not revive a previously spoken private appointment.
            if event_type == "SpeechReceived" and state is not None and state.active_audio_id == "DAY_CLARIFY":
                receipt.pop("history_pair", None)
            lease = receipt.get("lease")
            if not lease:
                continue
            if (event_type == "AudioCompleted" and previous_state is not None
                    and previous_state.playback_lease == lease == payload.get("playback_lease")
                    and previous_state.active_audio_id == receipt["content_id"]
                    and payload.get("response_id", payload.get("content_id")) == receipt["content_id"]):
                receipt["delivered"] = True
                if kind in _PRIVATE_INFORMATION_LABELS:
                    label = _PRIVATE_INFORMATION_LABELS[kind]
                    pair = (f"[Событие приложения: вопрос о {label}]",
                            f"[Событие приложения: ответ о {label} завершён; личные значения не переданы в разговор]")
                else:
                    pair = (receipt.get("question", ""), receipt.get("text", ""))
                if all(pair):
                    context.history = self.bounded_s2s._bound_history(context.history + [pair], protect_last=True)
                    receipt["history_pair"] = pair
                receipt.pop("lease", None)
            elif state is None or state.playback_lease != lease:
                # A superseding scene/reply can retain source facts, but it
                # cannot turn an interrupted reply into a delivered one.
                receipt.pop("lease", None)

    @staticmethod
    def _weather_followup_query(text):
        value = " ".join(str(text or "").split()).strip(" .!?…")
        place = re.fullmatch(r"(?:а )?((?:в|во) .+)", value, re.I)
        if place is None:
            return None
        from .canonical_services import _named_weather_city
        query = f"Какая погода {place[1]}?"
        return query if _named_weather_city(query) is not None else None

    def _information_followup_kind(self, session_id, text):
        context = self._information_context(session_id)
        entries = self._current_information(session_id)
        if context is None or not entries or not context.history:
            return None
        kind, receipt = next(reversed(entries.items()))
        if (not receipt["delivered"] or tuple(context.history[-1]) != receipt.get("history_pair")):
            return None
        value = " ".join(str(text or "").casefold().replace("ё", "е").split()).strip(" .!?…")
        if any(mark in value for mark in ('"', "'", '«', '»', '“', '”', '‘', '’', '`')):
            return None
        repeated = re.fullmatch(r"(?:пожалуйста[, ]+)?(?:повтори(?:[, ]+пожалуйста)?(?: (?:ответ|это|еще раз))?|"
                               r"что ты (?:сказал|ответил)|я не (?:услышал|расслышал)а?)", value)
        if repeated:
            return kind
        if kind == "weather" and context.initiative is None and self._weather_followup_query(value):
            return "weather"
        if kind == "card_doctors" and re.fullmatch(r"(?:а )?(?:как (?:его|ее|их) зовут|какие имена)", value):
            return kind
        if kind in {"card_doctors", "schedule", "where_now", "what_next"}:
            if re.fullmatch(r"(?:а )?(?:во сколько|когда)(?: (?:прием|это|все|идти))?", value):
                return "what_next"
            if re.fullmatch(r"(?:а )?(?:где|куда|куда идти|в каком кабинете|какой кабинет)", value):
                return "where_now"
        return None

    def _drop_dialogue_context(self, session_id: str) -> None:
        self.conversation_contexts.pop(session_id, None)
        runtime = self.canonical_runtime
        state = runtime.sessions.get(session_id) if runtime is not None else None
        if state is not None:
            state.dialogue_memory.pending_spoken_prompt = None
        suspended = getattr(self, "_suspended_dialogue_contexts", None)
        if isinstance(suspended, dict):
            suspended.pop(session_id, None)
        task = self._dialogue_expiry_tasks.pop(session_id, None)
        if task is not None and not task.done():
            try:
                if task is not asyncio.current_task():
                    task.cancel()
            except RuntimeError:
                pass

    def expire_dialogue_memory(self) -> None:
        """Also run on ingress: a delayed timer never extends read authority."""
        now = self.monotonic_now()
        for sid, context in tuple(self.conversation_contexts.items()):
            deadline = getattr(context, "_ram_expires_at", None)
            if deadline is not None and now >= deadline:
                self._drop_dialogue_context(sid)

    def _schedule_dialogue_expiry(self, session_id: str, context) -> None:
        old = self._dialogue_expiry_tasks.pop(session_id, None)
        if old is not None:
            old.cancel()
        if not self.background_scheduler:
            return
        deadline = context._ram_expires_at

        async def expire() -> None:
            try:
                while self.monotonic_now() < deadline:
                    await asyncio.sleep(max(0.001, deadline - self.monotonic_now()))
                current = self.conversation_contexts.get(session_id)
                if current is not None and getattr(current, "_ram_expires_at", None) == deadline:
                    self._drop_dialogue_context(session_id)
            except asyncio.CancelledError:
                return
            finally:
                if self._dialogue_expiry_tasks.get(session_id) is asyncio.current_task():
                    self._dialogue_expiry_tasks.pop(session_id, None)

        self._dialogue_expiry_tasks[session_id] = asyncio.create_task(
            expire(), name="mishka-dialogue-ram-expiry-" + session_id
        )

    def _transition_dialogue_memory(self, session_id, event_type, previous_state,
                                    state, *, takes_ownership, exhibition_reset, event_payload=None):
        self.expire_dialogue_memory()
        if takes_ownership and state is not None:
            greeting_reset = (exhibition_reset or event_type in {"AnonymousStart", "SessionCancel", "SessionReset",
                "HardwareDisconnected", "ClientProfileCleared", "IdentityAuthorizationExpired"}
                or (event_type == "HandsetPlaced" and not state.interaction_open)
                or (previous_state is not None and (previous_state.profile_ref, previous_state.identity_request_id)
                    != (state.profile_ref, state.identity_request_id)))
            payload = event_payload or {}
            if greeting_reset:
                state.dialogue_memory.greeting_exchanged = False
                state.dialogue_memory.chat_invited = False
                state.dialogue_memory.named_interest = None
                current = self.conversation_contexts.get(session_id)
                if current is not None:
                    current.greeting_exchanged = False
            elif (event_type == "AudioCompleted" and previous_state is not None
                    and (previous_state.active_audio_id in {"PHRASE_001", "PERSONAL_WELCOME"}
                         or (previous_state.mode == "exhibition_name_question"
                             and previous_state.active_audio_id == "PHRASE_099"))
                    and previous_state.playback_lease
                    and payload.get("playback_lease") == previous_state.playback_lease
                    and payload.get("response_id", payload.get("content_id")) == previous_state.active_audio_id):
                state.dialogue_memory.greeting_exchanged = True
        caller = self._game_callers.get(session_id)
        restored_caller = False
        activity_modes = {"personal_story_theme", "personal_story_generating", "personal_story_validating",
                          "personal_story_playing", "schedule_weather", "support_menu", "support_intake", "awaiting_handset"}
        owner = (self._session_epochs.get(session_id, 0),
                 getattr(state, "profile_ref", None), getattr(state, "identity_request_id", None))
        if ((takes_ownership and (exhibition_reset or event_type in {"HandsetPlaced", "AnonymousStart", "SessionCancel", "SessionReset",
                "HardwareDisconnected", "InteractionIdleExpired"})) or state is None
                or state.safety_severity != "none" or (caller and caller["owner"] != owner)):
            self._game_callers.pop(session_id, None)
        elif (takes_ownership and previous_state is not None and previous_state.mode == "bear_dialogue"
                and state.mode != "bear_dialogue" and (state.game_return_mode == "bear_dialogue"
                    or state.activity_return_mode == "bear_dialogue")):
            context = self.conversation_contexts.pop(session_id, None)
            if context is not None:
                self._game_callers[session_id] = {"context": copy.deepcopy(context), "owner": owner,
                    "suspended_at": self.monotonic_now()}
        elif (takes_ownership and caller and previous_state is not None
                and state.mode not in {"game_menu", "game_active", "fixed_story_menu", "fixed_story_playing",
                    "story_speech_analysis", "story_pause_announcement", "story_paused", "story_resume_announcement", "fixed_story_choice_wave"}
                and not (state.mode in activity_modes and state.activity_return_mode == "bear_dialogue")):
            self._game_callers.pop(session_id, None)
            if state.mode == "bear_dialogue" and (previous_state.game_return_mode == "bear_dialogue"
                    or previous_state.activity_return_mode == "bear_dialogue"):
                context = caller["context"]
                context.started_at += max(0., self.monotonic_now() - caller["suspended_at"])
                self.conversation_contexts[session_id] = context
                restored_caller = True
        if takes_ownership:
            self._finish_information_delivery(session_id, event_type, previous_state, state, event_payload or {})
        current = self.conversation_contexts.get(session_id)
        if current is None or not takes_ownership:
            return
        identity = state.profile_ref if state is not None else None
        same_identity = getattr(current, "_owner", (None, None))[1] == identity
        authorization_live = not (
            self.optional_identity and state is not None and state.identity_request_id
            and not self._identity_scope_live(session_id, "personalize")
        )
        if (exhibition_reset or event_type in {"AnonymousStart", "SessionCancel", "SessionReset", "HardwareDisconnected"}
                or not same_identity or not authorization_live or state is None
                or state.dialogue_memory.status == "expired"):
            self._drop_dialogue_context(session_id)
            return
        # The first chat deadline moved to Home *within* this visit. Do not
        # start the clinical 300s RAM TTL or prune exhibition memory before
        # the actual end; independent identity/authorization checks above win.
        if (event_type == "InteractionIdleExpired" and state.mode == "root_menu"
                and not state.interaction_idle and previous_state is not None
                and previous_state.mode == "bear_dialogue"):
            return
        soft_idle = event_type == "InteractionIdleExpired"
        if soft_idle and self.canonical_runtime.exhibition_mode:
            self._drop_dialogue_context(session_id)
            return
        clinical_down = event_type in {"HandsetPlaced", "InteractionIdleExpired"} and not self.canonical_runtime.exhibition_mode
        if clinical_down:
            # Keep only completed turns. Providers work on detached copies and
            # cannot mutate this snapshot after hangup, replacement or reset.
            # A starter alone does not create a retained child conversation.
            # Once real turns exist, preserve the existing short clinical hook
            # interruption policy (including the actual delivered opener).
            if not any(question for question, _ in current.history):
                self._drop_dialogue_context(session_id)
                return
            current = copy.deepcopy(current)
            current.__dict__.pop('_starter_only_context', None)
            current._owner = (self._session_epochs.get(session_id, 0), identity)
            current._ram_suspended_at = self.monotonic_now()
            current._ram_expires_at = (getattr(current, "_ram_expires_at", None)
                if soft_idle and getattr(current, "_ram_expires_at", None) is not None
                else self.monotonic_now() + state.dialogue_memory.ttl_seconds)
            self.conversation_contexts[session_id] = current
            self._schedule_dialogue_expiry(session_id, current)
        elif (not restored_caller and previous_state is not None and previous_state.mode in {"bear_dialogue", "support_intake"}
              and state.mode != previous_state.mode):
            self._drop_dialogue_context(session_id)
        elif getattr(current, "_ram_expires_at", None) is not None and event_type in {"HandsetLifted", "ButtonPressed", "VoiceIntentReady"}:
            # Real interaction resets the inactivity clock; audio callbacks,
            # key releases and watchdog ticks cannot keep private RAM alive.
            current._ram_expires_at = self.monotonic_now() + state.dialogue_memory.ttl_seconds
            # Keep canonical suspension metadata on the same real-activity
            # clock; otherwise the next event could expire it prematurely.
            state.dialogue_memory.touch(self.now())
            state.timeout_at = state.dialogue_memory.expires_at
            self._schedule_dialogue_expiry(session_id, current)

    def _resume_dialogue_context(self, session_id: str, context) -> None:
        suspended = getattr(context, "_ram_suspended_at", None)
        if suspended is None:
            return
        # Retain the active conversational budget, not time spent on hook.
        context.started_at += max(0.0, self.monotonic_now() - suspended)
        del context._ram_suspended_at
        del context._ram_expires_at
        task = self._dialogue_expiry_tasks.pop(session_id, None)
        if task is not None:
            task.cancel()
