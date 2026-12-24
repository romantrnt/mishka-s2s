"""App-owned waiting inactivity, distinct from identity leases and clinical RAM.

The default 120-second window starts only after real engagement.
Free chat returns to Home after 60s of silence, then ends the visit after 60s there.
Provider/playback occupancy suspends waiting; completion is not user activity.
"""
import asyncio
import re
import uuid
from .domain import Event
from .age_policy import POLICIES
from .clinic_content import FREE_CHAT_INTROS

# Seconds of quiet after completed playback in free chat only.
_CHAT_PAUSE = {'1-3': 9, '3-5': 8, '4-5': 8, '5-7': 7, '6-7': 7}


class EngagementIdleMixin:
    def _init_engagement_idle(self):
        self._engagement_owners = {}
        self._engagement_pressed = {}
        self._engagement_task = None
        self._engagement_ingress = {}
        self.engagement_wait_seconds = 120.0
        self.dialogue_wait_seconds = 60.0

    def _engagement_work_busy(self, sid):
        state = self.canonical_runtime.sessions.get(sid)
        engine = getattr(state, 'game_engine_state', None)
        story=self._personal_stories.get(sid)
        story_busy=bool(story and self._personal_story_scope(sid,story) and story.task is not None and not story.task.done())
        bounded=self.bounded_s2s
        active=getattr(bounded,'is_active',None)
        response_busy=bool(callable(active) and active(sid))
        for registry in ('pending_tasks','active_tasks'):
            task=getattr(bounded,registry,{}).get(sid)
            response_busy=response_busy or bool(task is not None and not task.done())
        transfer = self._public_story_transfer(sid)
        return bool(self._active_audio.get(sid) or response_busy
            or (transfer is not None and transfer['resume'])
            or (engine is not None and engine.phase in {'instruction','demonstrate'})
            or any(not task.done() and getattr(task,'_mishka_session_id',None)==sid
                   and callable(getattr(task,'_mishka_owner_current',None))
                   and task._mishka_owner_current() for task in self._owned_text_jobs)
            or story_busy)

    def _engagement_busy(self, sid):
        # VAD/STT occupies ingress but does not yet prove user activity.
        return bool(self._engagement_work_busy(sid) or self._session_has_active_work(sid)
            or getattr(getattr(self.s2s_audio,'ingress',{}).get(sid),'active',False))

    def _engagement_scope(self, sid):
        state = self.canonical_runtime.sessions.get(sid)
        if state is None: return None
        return (self._session_epochs.get(sid,0), state.identity_request_id)

    def _drop_engagement(self, sid, *, keys=False):
        self._engagement_owners.pop(sid,None)
        if keys: self._engagement_pressed.pop(sid,None)

    def _engagement_event(self, event, decision, *, accepted, game_play=False, voice_activity=False, voice_text=None):
        sid=event.session_id
        state=self.canonical_runtime.sessions.get(sid)
        reason=decision.get('reason','')
        # Releases remain meaningful while parked: they re-arm a fresh press,
        # but never create an owner or extend waiting. Admission rejects stale edges.
        if event.event_type=='ButtonReleased' and not any(word in reason for word in ('stale','duplicate','untrusted','invalid','rejected')):
            self._engagement_pressed.get(sid,set()).discard(event.payload.get('button_id'))
        if (state is None or state.interaction_idle or state.safety_severity=='urgent'
                or state.mode in {'idle','soft_end','session_closed','safety_stop'}):
            self._drop_engagement(sid)
            return
        if accepted and event.event_type in {'ClientProfileReady','ClientProfileCleared','IdentityReadyExpired','IdentityAuthorizationExpired','SessionReset','SessionCancel','HardwareDisconnected'}:
            self._drop_engagement(sid,keys=True)
            return
        if accepted and event.event_type=='HandsetPlaced' and not self.canonical_runtime.exhibition_mode and state.mode!='game_active':
            self._drop_engagement(sid)
            return  # suspended clinical RAM keeps its independent 300-second clock
        rejected = (not accepted or any(word in reason for word in ('stale','duplicate','untrusted','ignored','held','invalid','rejected','already')))
        fresh=False
        keys=self._engagement_pressed.setdefault(sid,set())
        if not rejected and event.event_type=='ButtonPressed':
            button=event.payload.get('button_id')
            fresh=button not in keys
            keys.add(button)
        elif event.event_type=='ButtonReleased' and 'stale' not in reason and 'duplicate' not in reason:
            keys.discard(event.payload.get('button_id'))
            # The contextual short seven commits play only upon release.
            # Ordinary release acknowledgements never extend waiting.
            fresh=not rejected and game_play
        elif not rejected and ((event.event_type in {'HandsetLifted','SessionStarted','SessionAudioEnabled','InterviewSkipped'} or voice_activity)
                or (event.event_type=='HandsetPlaced' and state.mode=='game_active')):
            fresh=True
        # The initial physical six press is still in idle; only its admitted
        # completed hold opens the quiet visit. The timer/release that commits
        # that real gesture starts waiting exactly once, including when the
        # guest never makes a subsequent selection. Mere release/repeat does not.
        if (accepted and reason == 'silent_hold_6_started'
                and event.event_type in {'SilentHoldTick', 'ButtonReleased'}):
            fresh = True
        now=self.monotonic_now()
        owner=self._engagement_owners.get(sid)
        scope=self._engagement_scope(sid)
        if owner is not None and owner['scope']!=scope:
            self._drop_engagement(sid);owner=None
        awaiting_first = owner is not None and owner.get('dialogue_hint', (None,))[0] == 0
        # A verified voice command can itself open chat. Only a new, owned
        # free-chat prompt qualifies (4 also uses DIALOGUE_INTRO).
        opening = (accepted and state.mode == 'bear_dialogue'
                   and state.active_audio_id == 'DIALOGUE_INTRO'
                   and any(e.get('type') == 'dialogue_prompt'
                           and e.get('content_id') == 'DIALOGUE_INTRO'
                           and e.get('text') in FREE_CHAT_INTROS
                           and e.get('playback_lease') == state.playback_lease
                           for e in decision.get('effects', ())))
        # Public home reached by inactivity is still an interactive visit.
        # Rotate the nonce on either transition; a queued proposal for the
        # first deadline cannot close the second stage.
        home_grace = accepted and reason == 'dialogue_idle_menu'
        free_chat = (state.mode == 'bear_dialogue' and state.safety_severity == 'none'
                     and not state.support_conversation_choice
                     and (opening or reason == 'bear_dialogue_started'
                          or (owner and owner.get('stage') == 'chat')
                          or (accepted and any(e.get('content_id') == 'DIALOGUE_RETURN'
                                             for e in decision.get('effects', ())))))
        stage = 'chat' if free_chat else 'home' if home_grace else None
        reset_stage = bool(owner and owner.get('stage') == 'chat' and not free_chat)
        if fresh or opening or home_grace or reset_stage:
            # A new reply gets a fresh deadline and nonce, never an old timer
            # or lease. Remember only that this same guest was offered a skip.
            offered = (owner and voice_activity and state.mode == 'exhibition_name_capture'
                       and owner.get('name_skip_offered') == self._profile_context_generations.get(sid, 0))
            wait = self.dialogue_wait_seconds if stage else self.engagement_wait_seconds
            owner={'scope':scope,'nonce':uuid.uuid4().hex,'deadline':now+wait,
                   'stage':stage,'wait':wait,'busy':False,'busy_resets_wait':not home_grace,
                   'completed_work':False}
            if offered:
                owner['name_skip_offered'] = self._profile_context_generations.get(sid, 0)
            self._engagement_owners[sid]=owner
            if (awaiting_first and reason == 'dialogue_turn'
                    and re.match(r'^(?:мишка[,! ]+)?(?:расскажи|объясни|почему|зачем|как|что|где|когда)\b',
                                 (voice_text or '').strip(), re.I)
                    and not re.search(r'\b(?:не|нет|стоп|хватит|потом|помолчим|пока)\b', voice_text, re.I)):
                # A verified turn cancels the invitation. Only an explicitly
                # empty response may leave one closing cue after its fallback.
                owner['awaiting_answer'] = True
        if owner is not None:
            if (event.event_type=='GameTimer' or (event.event_type in {'SpeechReceived','VoiceIntentReady'} and not voice_activity)) and not owner['busy']:
                owner['busy_resets_wait']=False
            if event.source == 'dialogue_asr':
                owner['busy_resets_wait'] = False
            if (state.mode != 'bear_dialogue' or state.safety_severity != 'none'
                    or not state.audio_open or reason == 'input_safety_retry'
                    or (accepted and not opening and event.event_type in {'SpeechStarted', 'VoiceIntentReady', 'AudioFailed'})):
                owner.pop('dialogue_hint', None)
                owner.pop('awaiting_answer', None)
            elif reason == 'dialogue_recovery_prompt' or reason == 'dialogue_fallback':
                empty = (event.source == 'bounded_dialogue'
                         and event.payload.get('reason') == 'accepted_turn_without_audio'
                         and owner.get('awaiting_answer'))
                owner.pop('awaiting_answer', None)
                if (event.source == 'dialogue_asr' and awaiting_first) or empty:
                    owner['dialogue_hint'] = (2, None)
                else:
                    owner.pop('dialogue_hint', None)
            elif opening:
                owner['dialogue_hint'] = (0, None)
            elif reason == 'dialogue_hint':
                owner['busy_resets_wait'] = False
                if event.source == 'dialogue_wait':
                    # Consume only an accepted cue; ingress can get busy
                    # while the proposed event awaits a lifecycle gate.
                    if event.payload.get('step') == 0:
                        owner['dialogue_hint'] = (1, None)
                    else:
                        owner.pop('dialogue_hint', None)
            elif event.event_type == 'AudioCompleted' and 'dialogue_hint' in owner:
                step, due = owner['dialogue_hint']
                expected = {0: ('DIALOGUE_INTRO',), 1: ('DIALOGUE_RECOVERY',),
                            2: ('DIALOGUE_RECOVERY', 'PHRASE_104')}
                if (due is None and event.payload.get('response_id') in expected[step]
                        and reason in {'dialogue_prompt_finished', 'dialogue_recovery_finished'}):
                    delay = POLICIES.get(state.age_band, POLICIES['3-5']).first_hint_after_seconds
                    pause = delay if step == 1 else _CHAT_PAUSE.get(state.age_band, 8)
                    owner['dialogue_hint'] = (step, now + pause)
            self._name_wait_event(sid, state, event, reason, owner, accepted, now)
            self._observe_engagement_busy(sid,owner,now)
            self._start_engagement_monitor()

    def _observe_engagement_busy(self,sid,owner,now):
        busy=self._engagement_busy(sid)
        work_busy=self._engagement_work_busy(sid)
        if work_busy and owner.get('busy_resets_wait',True):
            owner['completed_work']=True
        # End the meaningful-work clock at its own completion, even while
        # unrelated input occupancy is still draining.
        if not work_busy and owner.get('completed_work',False) and not owner.get('preserve_deadline',False):
            owner['deadline']=now+owner.get('wait',self.engagement_wait_seconds)
            owner['nonce']=uuid.uuid4().hex
        if not work_busy:
            owner['completed_work']=False
        owner['busy']=busy

    def _engagement_due(self,sid,nonce):
        owner=self._engagement_owners.get(sid)
        state=self.canonical_runtime.sessions.get(sid)
        return bool(owner and owner['nonce']==nonce and owner['scope']==self._engagement_scope(sid)
            and state is not None and not state.interaction_idle and state.safety_severity!='urgent'
            and state.mode!='safety_stop' and not self._engagement_ingress.get((sid,self._engagement_scope(sid)),0) and not owner['busy'] and not self._engagement_busy(sid)
            and self.monotonic_now()>=owner['deadline'])

    async def expire_engagement_sessions(self):
        # Authorization expiry always wins, including during busy playback.
        await self.expire_identity_leases()
        self.expire_dialogue_memory()
        results=[]
        for sid,owner in tuple(self._engagement_owners.items()):
            if owner['scope']!=self._engagement_scope(sid):
                self._drop_engagement(sid);continue
            self._observe_engagement_busy(sid,owner,self.monotonic_now())
            nonce=owner['nonce']
            if not self._engagement_due(sid,nonce): continue
            state=self.canonical_runtime.sessions[sid]
            sequence=state.last_sequence_by_source.get('internal_interaction_idle',0)+1
            results.append(await self._receive_canonical_event(Event('InteractionIdleExpired',sid,sequence,
                self.now(),'internal_interaction_idle',{},'interaction-idle:'+nonce,self.monotonic_now()),
                interaction_idle_authorized=True,_interaction_nonce=nonce))
        return results

    def _name_wait_event(self, sid, state, event, reason, owner, accepted, now):
        # The clock belongs to the terminal playback callback, not scheduling,
        # synthesis, first PCM, or an estimate of the length of the question.
        if (state.mode != 'exhibition_name_capture' or state.profile_status != 'anonymous'
                or state.safety_severity != 'none' or state.handset != 'up'
                or not state.audio_open or state.interaction_idle or state.onboarding_name_collected
                or state.display_name or state.name_confirmation_return_to_age):
            owner.pop('name_wait', None)
            owner.pop('name_ack', None)
            owner.pop('name_skip_offered', None)
            return
        if reason == 'guest_name_wait_requested':
            # Retain this exact interview and its microphone. One explicit
            # pause buys a fresh quiet window; repeated noise cannot extend it.
            wait = owner.get('name_wait')
            if (wait and not wait.get('asked_wait') and wait['stage'] in {-1, 0}
                    and wait['version'] == state.state_version and not state.active_audio_id
                    and wait['generation'] == self._profile_context_generations.get(sid, 0)):
                wait['asked_wait'] = True
                wait.pop('quiet_pcm', None)
                wait['due'] = now + (5.0 if wait['stage'] == -1 else 8.0)
            return
        if not accepted:
            return
        generation = self._profile_context_generations.get(sid, 0)
        if (reason == 'exhibition_name_capture_started' and event.event_type == 'AudioCompleted'
                and event.payload.get('response_id') == 'PHRASE_099' and not state.active_audio_id):
            owner['name_wait'] = dict(stage=-1, version=state.state_version,
                generation=generation, due=now + 5.0)
            return
        if reason == 'optional_name_ack' and state.active_audio_id == 'NAME_BUTTON_HINT':
            owner.pop('name_wait', None)
            owner['name_ack'] = (state.playback_lease, generation)
            owner['name_skip_offered'] = generation
            return
        if state.active_audio_id:
            if owner.get('name_ack') != (state.playback_lease, generation):
                owner.pop('name_ack', None)
            owner.pop('name_wait', None)
            return
        terminal = event.event_type in {'AudioCompleted','AudioFailed'} and reason in {
            'exhibition_name_hint_finished', 'exhibition_name_hint_failed', 'exhibition_name_question_failed',
            'exhibition_name_retry_ready', 'exhibition_name_confirmation_ready', 'stt_busy_retry_ready',
            'name_answer_finished'}
        if not terminal and reason != 'exhibition_name_correction_requested':
            return
        was_ack = owner.pop('name_ack', None)
        if was_ack and was_ack != (event.payload.get('playback_lease'), generation):
            return
        # A late reply can produce its own retry. Wait for the child again,
        # but never play a second skip cue within this interview.
        offered = owner.get('name_skip_offered') == generation
        owner['name_wait'] = dict(stage=int(offered), version=state.state_version,
            generation=generation, due=now + (.25 if was_ack else 8.0))

    def _note_unusable_name_answer(self, sid, state, guard):
        # A failed endpoint already occupied a turn. Allow a fresh answer before
        # giving the skip cue, but do not reset the clock for every noise burst.
        owner = self._engagement_owners.get(sid)
        wait = owner.get('name_wait') if owner else None
        if (wait and (wait['stage'] == -1 or (not wait['stage'] and not wait.get('had_retry')))
                and guard is not None and guard()
                and owner['scope'] == self._engagement_scope(sid)
                and state is not None and state.mode == 'exhibition_name_capture'
                and wait['generation'] == self._profile_context_generations.get(sid, 0)
                and state.state_version == wait['version'] and not state.active_audio_id):
            wait['had_retry'] = True
            wait.pop('quiet_pcm', None)
            wait['due'] = self.monotonic_now() + (5.0 if wait['stage'] == -1 else 3.0)

    async def _flush_name_wait(self, sid, owner):
        wait = owner.get('name_wait')
        if not wait:
            return
        if wait['stage'] == -1:
            pipeline = getattr(self.s2s_audio, 'ingress', {}).get(sid)
            mic = getattr(self, '_mic_unavailable_probe', None)
            if (self._engagement_busy(sid) or getattr(pipeline, '_dialogue_cut', False)
                    or sid in getattr(self.s2s_audio, '_background_queued', {})
                    or (mic and mic())):
                # A child still speaking, a captured answer awaiting a verdict
                # or an unavailable input does not count as a quiet listener.
                wait['due'] = self.monotonic_now() + 5.0
                wait.pop('quiet_pcm', None)
                return
        if self.monotonic_now() < wait['due']:
            return
        state = self.canonical_runtime.sessions.get(sid)
        drain_current = None

        def current(*, check_transport=True):
            now = self.monotonic_now()
            if not (self._engagement_owners.get(sid) is owner and owner.get('name_wait') is wait
                    and self._engagement_scope(sid) == owner['scope'] and wait['due'] <= now < owner['deadline']
                    and self.canonical_runtime.sessions.get(sid) is state and state is not None
                    and state.mode == 'exhibition_name_capture' and state.state_version == wait['version']
                    and state.profile_status == 'anonymous' and not self._profile_replacing(sid)
                    and wait['generation'] == self._profile_context_generations.get(sid, 0)
                    and state.safety_severity == 'none' and state.handset == 'up' and state.audio_open
                    and not state.active_audio_id and not state.interaction_idle
                    and not self._engagement_ingress.get((sid, owner['scope']))
                    and sid not in self._session_reset_waiters and not self._engagement_busy(sid)
                    and sid not in getattr(self.s2s_audio, '_background_queued', {})):
                return False
            pipeline = getattr(self.s2s_audio, 'ingress', {}).get(sid)
            if (getattr(pipeline, '_dialogue_cut', False)
                    or (any(getattr(pipeline, '_vad_pending', ())) and now < wait['due'] + .5)):
                return False
            mic = getattr(self, '_mic_unavailable_probe', None)
            ready = getattr(self, '_optional_name_ready', None)
            if mic and mic():
                return False
            if not check_transport:
                return True
            transport_ready = getattr(self, '_dialogue_hint_transport_ready', None)
            return ((not ready or ready(sid))
                    and (transport_ready is None or transport_ready(sid))
                    and (drain_current is None or drain_current()))
        if not current():
            # A healthy native FIFO can be nonempty at every monitor tick.
            # Wait for its existing bounded drain receipt, never by time alone,
            # then still require the exact name wait and its own quiet evidence.
            wait_for_drain = getattr(self, '_await_dialogue_hint_capture_drain', None)
            if wait_for_drain is None or not current(check_transport=False):
                return
            drain_current = await wait_for_drain(sid, owner['deadline'])
            if drain_current is None or not current():
                return
        await self._receive_canonical_event(Event('DialogueFallback', sid,
            state.last_sequence_by_source.get('name_wait', 0) + 1, self.now(),
            'name_wait', {'reason': 'optional_name_wait', 'step': wait['stage']},
            'name-wait:' + uuid.uuid4().hex, self.monotonic_now()),
            dialogue_fallback_authorized=True, _action_guard=current)

    async def flush_dialogue_hints(self):
        # Only the monitor may speak. Ingress also polls expiry, before it admits
        # a button or a PCM frame, and must never race that input with a hint.
        for sid, owner in tuple(self._engagement_owners.items()):
            if 'name_wait' in owner:
                await self._flush_name_wait(sid, owner)
            step, due = owner.get('dialogue_hint', (0, None))
            if due is None:
                continue
            state = self.canonical_runtime.sessions.get(sid)
            ingress = getattr(self.s2s_audio, 'ingress', {}).get(sid)
            if getattr(ingress, 'active', False) or getattr(ingress, '_dialogue_cut', False):
                # A possible onset or a pause inside an utterance buys a full
                # quiet window. Do not extend the session's idle deadline.
                owner['dialogue_hint'] = (step, max(due, self.monotonic_now() +
                    _CHAT_PAUSE.get(getattr(state, 'age_band', None), 8)))
                continue
            if self.monotonic_now() < due:
                continue

            drain_current = None

            def current(*, check_transport=True):
                transport_ready = getattr(self, '_dialogue_hint_transport_ready', None)
                return (self._engagement_owners.get(sid) is owner
                    and owner.get('dialogue_hint') == (step, due)
                    and self._engagement_scope(sid) == owner['scope']
                    and self.canonical_runtime.sessions.get(sid) is state
                    and state is not None and state.audio_open and state.mode == 'bear_dialogue'
                    and state.handset == 'up' and not state.interaction_idle
                    and state.safety_severity == 'none' and not state.active_audio_id
                    and not state.pending_game_offer and not state.pending_initiative
                    and not self._engagement_ingress.get((sid, owner['scope']))
                    and not getattr(getattr(self.s2s_audio, 'ingress', {}).get(sid), '_dialogue_cut', False)
                    and not self._engagement_busy(sid) and self.monotonic_now() < owner['deadline']
                    and (not check_transport or (drain_current() if drain_current is not None
                           else transport_ready is None or transport_ready(sid))))
            if not current():
                wait = getattr(self, '_await_dialogue_hint_capture_drain', None)
                if wait is None or not current(check_transport=False):
                    continue
                drain_current = await wait(sid, owner['deadline'])
                if drain_current is None or not current():
                    continue
            await self._receive_canonical_event(Event('DialogueFallback', sid,
                state.last_sequence_by_source.get('dialogue_wait', 0) + 1, self.now(),
                'dialogue_wait', {'reason': 'dialogue_hint', 'step': step},
                'dialogue-wait:' + uuid.uuid4().hex, self.monotonic_now()),
                dialogue_fallback_authorized=True, _action_guard=current)

    def _start_engagement_monitor(self):
        if not self.background_scheduler or self._engagement_task is not None: return
        async def monitor():
            try:
                while self._engagement_owners:
                    await asyncio.sleep(.25)
                    await self.expire_engagement_sessions()
                    await self.flush_dialogue_hints()
            except asyncio.CancelledError: pass
            finally:
                if self._engagement_task is asyncio.current_task(): self._engagement_task=None
        self._engagement_task=asyncio.create_task(monitor(),name='mishka-engagement-idle')

    def _refresh_engagement_busy(self,sid):
        owner=self._engagement_owners.get(sid)
        if owner is not None and owner['scope']==self._engagement_scope(sid):
            self._observe_engagement_busy(sid,owner,self.monotonic_now())
