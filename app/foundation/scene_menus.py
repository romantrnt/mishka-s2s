"""Canonical chooser ownership; menu text is derived only from public catalogues."""
import re
from dataclasses import replace
from .menu_content import build_menu_page
from .menu_questions import CHECK, PUBLIC_ANSWERS, control_reply, parse_menu_question
from .clinic_content import MENU_BACK_GUIDE, SUPPORT_SECTION_TEXT

MENU_PCM_MODES = {'MENU_FIXED_STORY': 'fixed_story_menu', 'MENU_GAME': 'game_menu', 'MENU_STORY_THEMES': 'personal_story_theme', 'MENU_DAY': 'schedule_weather', 'MENU_SUPPORT': 'support_menu'}
SCENE_AUDIO = {mode: audio for audio, mode in MENU_PCM_MODES.items()}
SECTION_PCM_MODES = {
    'SECTION_ROOT': frozenset({'root_menu', 'menu_ready', 'exhibition_menu_tutorial_buttons'}),
    'SECTION_GAME': frozenset({'game_menu'}),
    'SECTION_FIXED_STORY': frozenset({'fixed_story_menu'}),
    'SECTION_STORY_THEMES': frozenset({'personal_story_theme'}),
    'SECTION_DAY': frozenset({'schedule_weather'}),
    'SECTION_SUPPORT': frozenset({'support_menu'}),
}
SECTION_TEXTS = {
    'SECTION_ROOT': 'Ты в главном меню.',
    'SECTION_GAME': 'Ты в меню игр.',
    'SECTION_FIXED_STORY': 'Ты в меню сказок.',
    'SECTION_STORY_THEMES': 'Ты в меню историй.',
    'SECTION_DAY': 'Ты в меню «Мой день».',
    'SECTION_SUPPORT': SUPPORT_SECTION_TEXT,
}
SCENE_SECTION_AUDIO = {mode: audio for audio, modes in SECTION_PCM_MODES.items() for mode in modes}
CATALOGUE_CLARIFY = 'CATALOGUE_CLARIFY'
CATALOGUE_CLARIFY_TEXT = 'Назови один пункт или нажми его кнопку.'
HOME_CHOICE_TEXT = 'Выбери один раздел. Что попробуем сначала?'
HOME_LIST_HINTS = {
    'game_menu': 'Нажми один. Там можно выбрать игру по номеру.',
    'fixed_story_menu': 'Нажми два. Там можно выбрать сказку по номеру.',
    'personal_story_theme': 'Нажми три. Там можно выбрать тему по номеру.',
}
STORY_TOPIC_PROMPT = 'Про что хочешь сказку?'
STORY_TOPIC_CLARIFY_PROMPT = 'Назови героя или о чём придумать сказку.'
DAY_CLARIFY_TEXT = 'Здесь можно узнать расписание, дату или погоду. Стрелочка — назад.'
DAY_PERSON_TEXT = 'Я не знаю, кто где сейчас. Попроси взрослого рядом помочь.'
DAY_UNKNOWN_TEXT = 'Я не знаю. Можно спросить взрослого рядом.'
DAY_CANCEL_TEXT = 'Хорошо.'
MENU_CLARIFY_ROOT_TEXT = 'Выбери раздел кнопкой или скажи, что хочешь сделать.'
MENU_CLARIFY_SUPPORT_TEXT = 'Один — о клинике. Два — как сказать, что нужно. Три — как задать вопрос.'


def section_prompt(mode):
    content_id = SCENE_SECTION_AUDIO.get(mode)
    return ({'type': 'dialogue_prompt', 'content_id': content_id, 'text': SECTION_TEXTS[content_id]}
            if content_id else None)


STORY_GUIDE_ROOT = 'Нажми три. Там можно выбрать историю.'
STORY_GUIDE_NEW = 'Можно выбрать сказку или придумать свою. Для этого нажми три.'
STORY_GUIDE_CREATE = 'Нажми шесть и назови героя. Я придумаю сказку.'
STORY_GUIDE_PICK = 'Здесь можно выбрать готовую историю кнопкой.'
STORY_GUIDE_ASK = 'Я слушаю. Про какой пункт рассказать?'
STORY_GUIDES = (STORY_GUIDE_ROOT, STORY_GUIDE_NEW, STORY_GUIDE_CREATE, STORY_GUIDE_PICK, STORY_GUIDE_ASK, *PUBLIC_ANSWERS)


def _story_six_availability_changed(previous, current):
    """Only the optional generation control changed; every story slot stays owned."""
    return (current.get('scene') == 'personal_story_theme'
            and all(previous.get(key) == current.get(key)
                    for key in ('scene', 'page', 'page_count', 'items'))
            and set(previous.get('buttons', ())) ^ set(current.get('buttons', ())) == {6})


def _silent_story_six_changed(state, current):
    return (state.handset == 'down'
            and _story_six_availability_changed(state.scene_menu_descriptor, current))


_ROOT_GUIDE_MODES = frozenset({'root_menu', 'menu_ready', 'exhibition_menu_tutorial_buttons',
                               'exhibition_menu_replay_buttons'})
_REPEAT_GUIDE_MODES = frozenset({'exhibition_menu_repeat_prompt', 'exhibition_menu_repeat_listen'})
MENU_GUIDE_MODES = _ROOT_GUIDE_MODES | _REPEAT_GUIDE_MODES | frozenset(SCENE_AUDIO)


def _repeat_guide_phase(state):
    if state.mode == 'exhibition_menu_repeat_prompt':
        return state.active_audio_id == 'PHRASE_009' and bool(state.playback_lease)
    return state.mode == 'exhibition_menu_repeat_listen' and state.active_audio_id is None


def repeat_guide_followup_kind(text, state):
    if not _repeat_guide_phase(state):
        return None
    query = parse_menu_question(text)
    if query and (query.kind in {'wake', 'check'}
                  or (query.kind == 'question' and query.subject == 'story')):
        return query.kind
    return None


def _guide_query(text, state, *, repeat_followup=False):
    query = parse_menu_question(text)
    if not query or state is None:
        return query
    if state.mode in SCENE_AUDIO:
        if (state.substate == 'individual_story_topic' or state.scene_menu_refresh_required
                or state.scene_menu_active != state.mode or not state.scene_menu_descriptor.get('items')):
            return None
        if query.subject == 'compare_chat' or (query.subject == 'story' and state.mode != 'personal_story_theme'):
            return None
    elif state.mode in _REPEAT_GUIDE_MODES:
        # A follow-up costs exactly one separately verified native call.
        # Neither path is a repeat vote or general command authorization.
        if (not _repeat_guide_phase(state)
                or not (query.kind == 'addressed'
                        or (repeat_followup and query.kind == 'question' and query.subject == 'story'))):
            return None
    elif state.mode not in _ROOT_GUIDE_MODES:
        return None
    return query


def story_guide_request(text, state=None, *, repeat_followup=False):
    """Only rewrite the intent where the current page can answer it."""
    query = _guide_query(text, state, repeat_followup=repeat_followup)
    return query.kind if query else None


_GUIDE_FOLLOW_UP = 8.


def _guide_scope(state):
    return (getattr(state, '_navigation_epoch', 0), state.mode, state.scene_menu_generation,
            state.scene_menu_descriptor.get('page'), getattr(state, '_guide_owner', 0))


def defer_menu_call(state, owner, now, kind):
    """Carry *only* evidence of a current address to the overlapping turn.

    Starting playback here would cancel the child's second recording. Store
    no transcript and grant no command or safety action. Even the next
    recording must independently pass capture, recognition and safety.
    """
    state._deferred_menu_call = None
    if (kind in {'wake', 'check'} and state.audio_open and state.handset == 'up'
            and state.interaction_open and not state.interaction_idle
            and state.safety_severity == 'none'):
        state._guide_owner = owner
        state._deferred_menu_call = _guide_scope(state), now + _GUIDE_FOLLOW_UP


class SceneMenuMixin:
    def _story_menu_guide(self, state, text, now, *, repeat_followup=False):
        # The guide may explain a button on this exact menu, not press it.
        query = _guide_query(text, state, repeat_followup=repeat_followup)
        if not query:
            return None
        story = state.mode == 'personal_story_theme'
        submenu = state.mode in SCENE_AUDIO
        page = None
        if submenu:
            page = self._menu_page(state)
            if (page.as_dict() != state.scene_menu_descriptor
                    and not (story and _story_six_availability_changed(state.scene_menu_descriptor, page.as_dict()))):
                return self._session_action_noop(state, 'menu_guide_stale')
        # A single address during speech leaves room for a split request.
        # A deliberate check-in ("ты меня слышишь?") can obtain a short
        # answer. An ongoing answer must not recursively interrupt itself.
        previous, until, answered = getattr(state, '_guide_wake', (None, 0, False))
        scope = _guide_scope(state)
        awake = previous == scope and now < until
        pending = getattr(state, '_deferred_menu_call', None)
        state._deferred_menu_call = None
        if pending and pending[0] == scope and now < pending[1]:
            # One direct call, one continuation. Preserve later speech over
            # our own reply, even if ASR returned the first turn late.
            if query.kind == 'question':
                awake = True
            elif query.kind == 'wake':
                query = replace(query, kind='check')
        if query.kind in {'wake', 'check'}:
            if state.active_audio_id == 'STORY_GUIDE' or (awake and answered):
                return self._session_action_noop(state, 'menu_guide_waiting')
            if query.kind == 'wake' and state.active_audio_id:
                if not awake:
                    state._guide_wake = scope, now + _GUIDE_FOLLOW_UP, False
                return self._session_action_noop(state, 'menu_guide_waiting')
            reply = CHECK if query.kind == 'check' else STORY_GUIDE_ASK
        else:
            if query.kind == 'question' and not awake and not (
                    repeat_followup and state.mode in _REPEAT_GUIDE_MODES):
                return self._session_action_noop(state, 'menu_guide_unaddressed')
            if state.active_audio_id == 'STORY_GUIDE' and not (awake and answered):
                # Do not loop on an identical echo, or discard a different
                # fully addressed question just because the last reply plays.
                if query.kind != 'addressed' or getattr(state, '_guide_subject', None) in {
                        None, (_guide_scope(state), query.subject)}:
                    return self._session_action_noop(state, 'menu_guide_playing')
            state._guide_wake = None, 0, False
            capable = getattr(self, 'personal_story_individual_capable', False)
            if not submenu and query.subject in {'story', 3}:
                reply = STORY_GUIDE_NEW if capable else STORY_GUIDE_ROOT
            elif story and (query.subject == 'story' or
                            (query.subject == 6 and page.action_for(6) == ('individual_story', None))):
                reply = (STORY_GUIDE_CREATE if capable and page.action_for(6) == ('individual_story', None)
                         else STORY_GUIDE_PICK)
            else:
                reply = control_reply(query.subject, page)
                if reply is None:
                    return self._session_action_noop(state, 'menu_guide_stale')
        effects = [{'type': 'audio_stop'}, {'type': 'capture_close'}] if state.active_audio_id else []
        if submenu:
            state.scene_menu_phase = 'ready'
            effects.append({'type': 'scene_menu_page', 'descriptor': page.as_dict()})
        else:
            if state.mode.startswith('exhibition_menu_'):
                state.mode = 'menu_ready'
            state.root_listing_pending = False
            state.menu_lit_buttons = list(range(1, 8))
            state.expected_inputs = [f'button_{b}' for b in range(1, 8)] + ['speech', 'handset_down']
            effects.append({'type': 'lighting_preset', 'preset': 'ROOT_MENU'})
        state.state_version += 1
        effects.append(self._dialogue_prompt('STORY_GUIDE', reply))
        result = self._decision(state, effects, 'story_menu_guide', clear_audio=True)
        if state.active_audio_id == 'STORY_GUIDE':
            # _decision may advance the navigation epoch. Preserve precisely
            # one short follow-up on the destination page, not the old tour.
            state._guide_subject = _guide_scope(state), query.subject
            if query.kind in {'wake', 'check'}:
                state._guide_wake = _guide_scope(state), now + _GUIDE_FOLLOW_UP, True
        return result

    @staticmethod
    def _refresh_story_variant(state):
        # Keep the child's visible choices; age changes only the next retelling.
        from .demo_story_catalog import load_catalog
        catalog = {item['id']: item for item in load_catalog()}
        variant = 'young_text' if state.age_band == '1-3' else 'text'
        state.personal_story_selection = [
            {**item, 'text': catalog[item['id']][variant]} if item['id'] in catalog else item
            for item in state.personal_story_selection]

    def _menu_page(self, state):
        from .canonical_contract import IMMERSIVE_GAME_SPECS, ONHOOK_GAME_SPECS
        story_items = None
        if state.mode == 'personal_story_theme':
            from .demo_story_catalog import select_stories
            if not state.personal_story_selection:
                profile = state.visit_profile()
                # Supported age/gender change visit variety, never exclude a category.
                gender = profile.grammatical_gender if profile.grammatical_gender in {'masculine', 'feminine'} else 'neutral'
                state.personal_story_selection = select_stories(profile,
                    seed=f'{state.personal_story_seed}:{profile.age_band}:{gender}')
            self._refresh_story_variant(state)
            story_items = tuple((item['id'], item['title']) for item in state.personal_story_selection)
        page = build_menu_page(state.mode, state.age_band,
            state.scene_menu_pages.get(state.mode, 0), stories=self.stories,
            game_specs=ONHOOK_GAME_SPECS if state.handset == "down" else IMMERSIVE_GAME_SPECS,
            personal_story_available=getattr(self,'personal_story_capable',False),
            individual_story_available=getattr(self, 'personal_story_individual_capable', False),
            personal_story_items=story_items,
            day_items=getattr(self,'day_menu_items',lambda sid:(('date','Дата'),))(state.session_id))
        if state.mode == 'personal_story_theme' and page.items:
            page = replace(page, page=0, page_count=1)
        return replace(page, buttons=tuple(button for button in page.buttons
            if self.handset_button_available(state, button)))

    def refresh_silent_story_six(self, state, available):
        """Refresh only the optional control on the already committed, silent page."""
        previous = state.scene_menu_descriptor
        if (6 in previous['buttons']) == available:
            return available
        # No catalogue reads or new selection while the child considers a choice.
        current = build_menu_page(state.mode, state.age_band,
            personal_story_items=tuple((item['id'], item['title']) for item in previous['items']),
            individual_story_available=available).as_dict()
        if not _silent_story_six_changed(state, current):
            return False
        state.scene_menu_descriptor = current
        state.expected_inputs = [f'button_{button}' for button in current['buttons']] + [
            key for key in state.expected_inputs if not key.startswith('button_')]
        state.state_version += 1
        return available

    def _day_kind(self, state, item):
        # One visible schedule key can address a different, private source.
        # Resolve it exactly as for rendering, without exposing that source.
        resolve = getattr(self, "information_kind", None)
        return resolve(state.session_id, item) if callable(resolve) else item

    def _menu_selection(self, state, button):
        page = self._menu_page(state)
        current = page.as_dict()
        if state.scene_menu_descriptor != current and not _silent_story_six_changed(state, current):
            return None
        action = page.action_for(button)
        return action[1] if action and action[0] == 'select' else None

    @staticmethod
    def _recording_slots_changed(state, page):
        previous = getattr(state, '_recording_slots', ())
        return bool(previous) and previous != tuple((item.slot, item.id) for item in page.items)

    def _prepare_scene_menu(self, state, effects, reason, *, listing_requested=False):
        if (state.scene_menu_active in SCENE_AUDIO and
                (state.mode != state.scene_menu_active or reason in {
                    'typed_info_requested', 'schedule_requires_profile', 'typed_information_unavailable'})):
            effects = [{'type':kind} for kind in ('audio_stop','capture_close')
                       if not any(effect.get('type') == kind for effect in effects)] + effects
        if state.mode not in SCENE_AUDIO:
            state.scene_menu_refresh_required = False
            state.scene_menu_active = None
            state.scene_menu_phase = 'idle'
            if state.mode == 'fixed_story_choice_wave':
                # Pin the exact page shown during the optional animation. A later
                # catalogue change cannot silently remap an already visible slot.
                if any(e.get('pattern') == 'story_choice_wave' for e in effects):
                    page = self._menu_page(replace(state, mode='fixed_story_menu'))
                    state.scene_menu_descriptor = page.as_dict()
                    if self._recording_slots_changed(state, page):
                        # Do not assign an old number to a different recording
                        # during the short choice animation before the new list.
                        state.scene_menu_descriptor.update(items=[], buttons=[7])
                    state.expected_inputs = [f"button_{item['slot']}" for item in state.scene_menu_descriptor['items']] + [
                        'button_7', 'handset_down', 'story_choice_wave_complete']
            else:
                state.scene_menu_descriptor = {}
            return effects
        entering = state.scene_menu_active != state.mode
        redraw = entering or reason in {'scene_menu_page', 'panel_handset_lifted',
            'voice_open_activity', 'typed_menu_after_handset'}
        if entering:
            state.scene_menu_generation += 1
            if state.mode == 'game_menu':
                # Randomness belongs to an entry, never descriptor rendering.
                import uuid
                state.game_entry_seed = uuid.uuid4().int & ((1 << 63) - 1)
            state.scene_menu_active = state.mode
            state.scene_menu_phase = 'ready'
            if (state.selected_menu_button is not None and not state.scene_menu_held
                    and state.selected_menu_button in getattr(state, "accepted_buttons_down", ())):
                state.scene_menu_held = [state.selected_menu_button]
        page = self._menu_page(state)
        changed = (not entering and reason != 'scene_menu_page'
                   and bool(state.scene_menu_descriptor)
                   and state.scene_menu_descriptor != page.as_dict())
        redraw = redraw or state.scene_menu_descriptor != page.as_dict()
        already_seen = state.mode in state.scene_menu_seen
        if changed and _silent_story_six_changed(state, page.as_dict()):
            # Redraw the optional digit immediately. No spoken mapping changed,
            # and a silent chooser cannot complete a replacement narration.
            state.state_version += 1
            changed = False
        if (changed and state.mode == 'personal_story_theme'
                and (reason in {'personal_story_individual_unavailable', 'personal_story_topic_requested',
                               'story_menu_guide'}
                     or (state.playback_lease and state.active_audio_id in {'DIALOGUE_FINISH', 'PERSONAL_STORY_TOPIC'}))
                and _story_six_availability_changed(state.scene_menu_descriptor, page.as_dict())):
            # Slot 6 changed availability, not the mapping of prepared stories.
            # Redraw without replacing this answer with another listing.
            changed = False
        if changed:
            state.state_version += 1
            # A previously heard section normally redraws silently. But an
            # explicit replay still owns the old numbered map: never turn its
            # next key into a different title just because the section is seen.
            replaying_old_map = ((state.active_audio_id == SCENE_AUDIO.get(state.mode)
                                  and bool(state.playback_lease))
                                 or listing_requested
                                 or any(e.get('type') == 'narrate_scene_menu' for e in effects))
            if not already_seen or replaying_old_map:
                listing_requested = listing_requested or replaying_old_map
                # Revoke the old spoken mapping, not just its visual projection.
                # The triggering edge is consumed; a fresh edge may interrupt the
                # replacement narration but cannot silently select its new slot.
                state.scene_menu_refresh_required = reason not in {'panel_handset_lifted', 'voice_open_activity', 'typed_menu_after_handset'}
                state.scene_menu_phase = 'ready'
                effects = [e for e in effects if e.get('type') not in
                           {'narrate_scene_menu', 'typed_info_request', 'speak', 'capture_open'}]
                effects = [{'type':'audio_stop'}, {'type':'capture_close'}] + effects
            else:
                # Already heard in this session: keep seen memory and update layout without re-narrating.
                state.scene_menu_refresh_required = False
        if state.mode == 'personal_story_theme' and (redraw or reason in {
                'scene_menu_repeat_yes', 'scene_menu_audio_failed', 'scene_menu_orientation_failed',
                'personal_story_topic_requested', 'personal_story_topic_failed'}):
            # Only replacement choices/questions revoke this page's capture.
            # Natural listing/repeat completion keeps an already-started answer.
            state._personal_story_menu_generation = getattr(state, '_personal_story_menu_generation', 0) + 1
        state.scene_menu_descriptor = page.as_dict()
        # Legacy recordings and broad presets must not contradict this page.
        effects = [e for e in effects if e.get('phrase_id') not in {'PHRASE_054','PHRASE_055','PHRASE_075'}
            and not (e.get('type')=='typed_info_request' and e.get('kind')=='menu')
            and not (e.get('type') == 'lighting_preset' and e.get('preset') in {'GAME_MENU','STORY_MENU','PERSONAL_STORY','SCHEDULE_WEATHER'})]
        # Day stays on its page while the selected answer is being prepared.
        # Start the visual acknowledgement before awaiting any provider or TTS.
        # During the deferred pickup wave/ring, let handset_lift_wave hold the
        # panel warmly until the ring finishes and typed_info_after_handset runs.
        day = state.mode == "schedule_weather" and state.audio_open
        info = next((e for e in effects if e.get('type') == 'typed_info_request'), None) if day else None
        prompt = next((e for e in effects if e.get('type') == 'dialogue_prompt'), None)
        answer = info and info.get('kind')
        selected = next((item.slot for item in page.items
                         if answer and self._day_kind(state, item.id) == answer), None)
        if (reason != 'pickup_ring_before_deferred_action'
                and (info or redraw or (day and reason in {'typed_information_finished',
                     'typed_information_unavailable', 'schedule_requires_profile'})
                     or reason in {'scene_menu_audio_failed', 'scene_menu_skipped',
                                   'scene_menu_repeat_question', 'scene_menu_finished'})):
            frame = {'type': 'scene_menu_page', 'descriptor': page.as_dict()}
            if selected:
                frame['answer_button'] = selected
            if day or reason in {'panel_handset_lifted', 'voice_open_activity', 'typed_menu_after_handset'}:
                frame['transition_ms'] = 180
            anchor = info or prompt
            if anchor is not None:
                effects.insert(effects.index(anchor), frame)
            else:
                effects.append(frame)
        state.expected_inputs = ['button_'+str(b) for b in page.buttons] + ['handset_down']
        story_voice_ready = (
            state.mode == 'personal_story_theme'
            and getattr(self, 'personal_story_capable', False)
            and bool(page.items)
        )
        if ((state.mode in {'game_menu','fixed_story_menu','support_menu'} and page.items)
                or story_voice_ready
                or state.scene_menu_phase == 'repeat_listen'
                or (state.mode in {'personal_story_theme','schedule_weather'}
                    and state.scene_menu_phase=='ready' and page.items)):
            state.expected_inputs.append('speech')
        if state.mode == 'fixed_story_menu':
            if (reason in {'personal_story_failure_finished', 'personal_story_failure_audio_failed'}
                    and page.items and not already_seen):
                # The failure recording owned the new page's entry. Giving
                # only its section name afterwards leaves a first-time child
                # without the spoken numbered choices.
                listing_requested = True
            if reason in {'fixed_story_playback_failed', 'story_choice_wave_complete', 'story_choice_prompt_failed'}:
                if self._recording_slots_changed(state, page):
                    listing_requested = True
                    state.scene_menu_refresh_required = bool(page.items)
                elif reason == 'fixed_story_playback_failed':
                    # Never offer another title when the verified page has none.
                    if len(page.items) > 1:
                        effects.append({'type': 'speak', 'phrase_id': 'PHRASE_067'})
                    else:
                        listing_requested = True
            if reason == 'scene_menu_refresh' and state.scene_menu_refresh_required:
                listing_requested = True
        if reason == 'scene_menu_refresh' and state.scene_menu_refresh_required:
            # An interrupted or failed replacement map remains unconfirmed
            # even if a different layout was heard earlier in the visit.
            listing_requested = True
        should_prompt = (
            listing_requested
            or entering
            or (changed and not already_seen)
            or reason in {
                'voice_open_activity', 'typed_menu_after_handset', 'scene_menu_page',
                'personal_story_failure_finished', 'panel_audio_enabled', 'panel_handset_lifted',
            }
            or (reason == 'scene_menu_refresh' and not already_seen)
        )
        if (state.audio_open and (listing_requested or reason != 'story_choice_prompt_failed')
                and getattr(self,'menu_voice_capable',False)
                and not state.pickup_ring_pending
                and not any(e.get('type') in {'speak', 'play_asset', 'play_fixed_story', 'resume_fixed_story',
                    'play_placeholder', 'story_audio_resume', 'speak_dynamic', 'support_question', 'support_response',
                    'play_private_welcome', 'typed_info_request', 'play_personal_story', 'narrate_scene_menu',
                    'game_prompt', 'dialogue_prompt'} for e in effects)
                and should_prompt):
            narrate = (
                listing_requested
                or (entering and state.mode not in state.menu_entries and not already_seen)
                or (changed and not already_seen and reason not in {'panel_handset_lifted', 'voice_open_activity', 'typed_menu_after_handset'})
                or reason == 'scene_menu_page'
                or (reason == 'scene_menu_refresh' and not already_seen)
            )
            state.scene_menu_phase = 'narrating' if narrate else 'orienting'
            can_voice_interrupt = (
                state.mode in {'game_menu', 'fixed_story_menu', 'support_menu'}
                or (state.mode == 'schedule_weather' and bool(page.items))
                or story_voice_ready
            )
            effects.extend([{'type':'capture_open' if can_voice_interrupt else 'capture_close'},
                {'type':'narrate_scene_menu', 'content_id':SCENE_AUDIO[state.mode], 'scene':state.mode}
                if narrate else section_prompt(state.mode)])
        return effects

    def _scene_menu_button(self,state,event):
        button=int(event.payload['button_id'])
        if event.event_type == 'ButtonReleased':
            if button in state.scene_menu_held: state.scene_menu_held.remove(button)
            return None
        if state.mode not in SCENE_AUDIO: return None
        if event.event_type != 'ButtonPressed':
            return self._decision(state, [], 'scene_menu_hold_ignored')
        if button in state.scene_menu_held:
            return self._decision(state, [], 'scene_menu_release_required')
        state.scene_menu_held.append(button)
        if button == 6 and state.mode == 'personal_story_theme':
            page = self._menu_page(state)
            if _silent_story_six_changed(state, page.as_dict()):
                # Never start a ring from a press made while 6 was unavailable.
                reason = 'scene_menu_refresh' if 6 in page.buttons else 'story_topic_unavailable'
                return self._decision(state, [], reason)
            if (page.page_count == 1 and page.items and not state.scene_menu_refresh_required
                    and state.scene_menu_descriptor.get('items') == page.as_dict()['items']):
                # A tap can arrive during synthesis as well as during playback.
                if (state.audio_open and state.playback_lease and
                        state.active_audio_id in {'PERSONAL_STORY_TOPIC', 'DIALOGUE_FINISH'}):
                    return self._session_action_noop(state, 'story_topic_response_pending')
                if not state.audio_open and 6 not in page.buttons:
                    return self._session_action_noop(state, 'story_topic_unavailable')
                state.scene_menu_answers[state.mode] = 'skipped'
                return self._request_story_topic(state)
        if (state.mode == 'fixed_story_menu' and state.scene_menu_refresh_required
                and state.scene_menu_phase == 'narrating' and button != 7):
            return self._session_action_noop(state, 'scene_menu_refresh_required')
        if state.scene_menu_phase in {'orienting','invite','narrating','repeat_prompt','repeat_listen'}:
            page = self._menu_page(state)
            action = page.action_for(button)
            stable_back = (action == ('back', None) and state.scene_menu_descriptor.get('scene') == state.mode
                           and button in state.scene_menu_descriptor.get('buttons', ()))
            if state.scene_menu_descriptor != page.as_dict() and not stable_back:
                action = None
            if action and (action[0] == 'back' or not state.scene_menu_refresh_required):
                state.scene_menu_answers[state.mode]='skipped'
                state.scene_menu_phase='ready'
                if action[0] not in {'next_page', 'individual_story'}:return None
                # Paging below owns its replacement narration on this edge.
            else:
                state.scene_menu_phase='ready'
                state.scene_menu_answers[state.mode]='skipped'
                state.state_version+=1
                reopen = state.audio_open and state.interaction_open and state.mode in SCENE_AUDIO
                return self._decision(state,[{'type':'audio_stop'},{'type':'capture_close'}] +
                    ([{'type':'capture_open'}] if reopen else []),
                    'scene_menu_skipped',clear_audio=True)
        if state.scene_menu_refresh_required and button in ((1,2,3,4,5) if state.mode in {'game_menu','fixed_story_menu'} else (1,2,3,4)):
            return self._decision(state,[{'type':'audio_stop'},{'type':'capture_close'}],
                                  'scene_menu_refresh',clear_audio=True)
        if button==6:
            page=self._menu_page(state)
            if state.mode == 'personal_story_theme' and page.action_for(6) == ('individual_story', None):
                return self._request_story_topic(state)
            if page.page_count<=1:return self._decision(state,[],'scene_menu_no_next_page')
            state.scene_menu_pages[state.mode]=(page.page+1)%page.page_count
            state.state_version+=1
            return self._decision(state,[{'type':'audio_stop'}],'scene_menu_page',clear_audio=True)
        return None

    def _scene_menu_audio(self,state,event,response_id):
        if state.mode not in SCENE_AUDIO:return None
        if response_id == 'PHRASE_067' and state.mode == 'fixed_story_menu':
            if (state.active_audio_id != response_id or not state.playback_lease
                    or event.payload.get('playback_lease') != state.playback_lease):
                return self._session_action_noop(state, 'scene_menu_stale_audio')
            failed = event.event_type == 'AudioFailed'
            state.audio_status = 'failed' if failed else 'finished'
            state.audio_failure_code = str(event.payload.get('error_code') or 'audio_failed')[:80] if failed else None
            state.state_version += 1
            return self._decision(state, [{'type': 'capture_open'}],
                'story_notice_failed' if failed else 'story_notice_finished', clear_audio=True)
        if response_id in SECTION_PCM_MODES:
            if (state.mode not in SECTION_PCM_MODES[response_id] or state.scene_menu_phase != 'orienting'
                    or state.active_audio_id != response_id or not state.playback_lease
                    or event.payload.get('playback_lease') != state.playback_lease):
                return self._decision(state, [], 'scene_menu_stale_audio')
            state.state_version += 1
            state.scene_menu_phase = 'ready'
            state.audio_status = 'failed' if event.event_type == 'AudioFailed' else 'finished'
            if event.event_type == 'AudioFailed':
                state.scene_menu_answers[state.mode] = 'failed'
            return self._decision(state, [{'type':'capture_open'}] if state.interaction_open else [],
                'scene_menu_orientation_failed' if event.event_type == 'AudioFailed' else 'scene_menu_orientation_finished',
                clear_audio=True)
        if response_id == CATALOGUE_CLARIFY:
            if (state.mode not in SCENE_AUDIO
                    or state.active_audio_id != response_id or not state.playback_lease
                    or event.payload.get('playback_lease') != state.playback_lease):
                return self._decision(state, [], 'scene_menu_stale_audio')
            state.state_version += 1
            state.audio_status = 'failed' if event.event_type == 'AudioFailed' else 'finished'
            return self._decision(state, [{'type':'capture_open'}],
                                  'scene_menu_clarification_finished', clear_audio=True)
        if state.scene_menu_phase not in {'invite','narrating','repeat_prompt'}:return None
        expected=('PHRASE_019' if state.scene_menu_phase=='invite' else
                  SCENE_AUDIO[state.mode] if state.scene_menu_phase=='narrating' else 'PHRASE_009')
        if (response_id!=expected or not state.active_audio_id
                or not event.payload.get('playback_lease')
                or event.payload['playback_lease']!=state.playback_lease):
            return self._decision(state,[],'scene_menu_stale_audio')
        state.state_version+=1
        if event.event_type=='AudioFailed':
            state.scene_menu_phase='ready'
            state.scene_menu_answers[state.mode]='failed'
            if state.mode not in state.scene_menu_seen and state.mode in state.menu_entries:
                state.menu_entries.remove(state.mode)
            state.audio_status='failed'
            capture = 'capture_open' if state.audio_open and state.interaction_open and state.mode in SCENE_AUDIO else 'capture_close'
            return self._decision(state,[{'type':capture}],'scene_menu_audio_failed',clear_audio=True)
        state.audio_status='finished'
        if state.scene_menu_phase=='invite':
            state.scene_menu_phase='narrating'
            return self._decision(state,[{'type':'narrate_scene_menu',
                'content_id':SCENE_AUDIO[state.mode], 'scene':state.mode}],
                'game_menu_invitation_finished',clear_audio=True)
        if state.scene_menu_phase=='narrating':
            state.scene_menu_refresh_required=False
            if state.mode not in state.scene_menu_seen:
                state.scene_menu_seen.append(state.mode)
        if state.scene_menu_phase=='narrating' and state.scene_menu_answers.get(state.mode) not in {'yes', 'no', 'silence'}:
            state.scene_menu_phase='repeat_prompt'
            return self._decision(state,[{'type':'speak','phrase_id':'PHRASE_009'}],'scene_menu_repeat_question')
        if state.scene_menu_phase=='repeat_prompt':
            state.scene_menu_phase='repeat_listen'
            return self._decision(state,[{'type':'capture_open'}],'scene_menu_repeat_listen',clear_audio=True)
        state.scene_menu_phase='ready'
        reopen = state.audio_open and state.interaction_open and state.mode in SCENE_AUDIO
        return self._decision(state,[{'type':'capture_open'}] if reopen else [],
                              'scene_menu_finished',clear_audio=True)

    def _scene_menu_repeat_silence(self, state):
        if state.mode not in SCENE_AUDIO or state.scene_menu_phase != 'repeat_listen':
            return None
        state.scene_menu_answers[state.mode] = 'silence'
        state.scene_menu_phase = 'ready'
        state.state_version += 1
        effects = ([{'type': 'capture_open'}]
                   if state.audio_open and state.mode in {'game_menu', 'fixed_story_menu', 'personal_story_theme', 'schedule_weather','support_menu'}
                   else [{'type': 'capture_close'}])
        return self._decision(state, effects, 'scene_menu_repeat_silence', clear_audio=True)

    def _scene_menu_answer(self,state,intent,text,verified,admitted_descriptor=None, *, passive_capture=False):
        if state.mode not in SCENE_AUDIO:return None
        from .voice_controls import mishka_addressed
        addressed = mishka_addressed(text) if passive_capture else True
        if verified and intent == 'menu_back':
            return self._activity_back(state, 'scene_menu_back_by_voice')
        if verified and intent == 'menu_repeat':
            if state.mode == 'personal_story_theme' and state.substate == 'individual_story_topic':
                # Replaying the actual chooser is a new choice opportunity,
                # not an answer to the previous own-story topic question.
                state.substate = None
                state.voice_retry_count = 0
            state.scene_menu_answers[state.mode] = 'yes'
            state.scene_menu_phase = 'narrating'
            state.state_version += 1
            return self._decision(state, [{'type':'audio_stop'}, {'type':'capture_close'},
                {'type':'narrate_scene_menu', 'content_id':SCENE_AUDIO[state.mode], 'scene':state.mode}],
                'scene_menu_repeat_yes', clear_audio=True)
        if verified and (intent == 'menu_next' or str(intent).startswith('menu_select_')):
            page = self._menu_page(state)
            if (state.scene_menu_descriptor != page.as_dict()
                    or admitted_descriptor != state.scene_menu_descriptor):
                return self._decision(state, [], 'scene_menu_choice_stale')
            if intent in {'menu_next', 'menu_select_6'}:
                if state.mode == 'personal_story_theme' and page.action_for(6) == ('individual_story', None):
                    return self._request_story_topic(state)
                if page.page_count <= 1:
                    return self._decision(state, [], 'scene_menu_no_next_page')
                state.scene_menu_pages[state.mode] = (page.page + 1) % page.page_count
                state.state_version += 1
                return self._decision(state, [{'type':'audio_stop'}], 'scene_menu_page', clear_audio=True)
            match = re.fullmatch(r'menu_select_([1-5])', str(intent))
            action = page.action_for(int(match[1])) if match else None
            if action and action[0] == 'select' and not state.scene_menu_refresh_required:
                state.scene_menu_answers[state.mode] = 'skipped'
                state.scene_menu_phase = 'ready'
                if state.mode == 'game_menu':
                    return self._start_game(state, action[1], self.monotonic_now())
                if state.mode == 'fixed_story_menu':
                    return self._start_fixed_story(state, action[1])
                if state.mode == 'personal_story_theme' and getattr(self, 'personal_story_capable', False):
                    return self._request_personal_story(state, action[1])
                if state.mode == 'schedule_weather':
                    state.state_version += 1
                    return self._decision(state, [self._information_effect(state, action[1])], 'typed_info_requested')
                if state.mode == 'support_menu':
                    return self._start_support_conversation(state, action[1])
        if state.mode in {'game_menu','fixed_story_menu'} and verified and not state.scene_menu_refresh_required:
            from .menu_content import catalogue_choice
            from .game_engine import IMMERSIVE_GAME_SPECS
            named = catalogue_choice(text, state.mode, state.age_band, stories=self.stories, game_specs=IMMERSIVE_GAME_SPECS)
            selected = named
            if (named is None and admitted_descriptor != state.scene_menu_descriptor
                    and catalogue_choice(text, state.mode, state.age_band, stories=self.stories,
                        game_specs=IMMERSIVE_GAME_SPECS, descriptor=admitted_descriptor)):
                return self._decision(state, [], 'scene_menu_choice_stale')
            if selected is None and admitted_descriptor == state.scene_menu_descriptor:
                selected = catalogue_choice(text, state.mode, state.age_band, stories=self.stories,
                    game_specs=IMMERSIVE_GAME_SPECS, descriptor=admitted_descriptor)
            if selected:
                state.scene_menu_answers[state.mode] = 'skipped'
                state.scene_menu_phase = 'ready'
                return (self._start_game(state, selected, self.monotonic_now()) if state.mode == 'game_menu'
                        else self._start_fixed_story(state, selected))
            if str(text or '').casefold().strip(' .!?') in {'назад','отмена','вернись назад','выйти'}:
                return self._activity_back(state, 'scene_menu_back_by_voice')
            if re.fullmatch(r'(?:я )?(?:ничего не хочу|не хочу (?:играть|поиграть|игру|игры|сказку|сказки|слушать сказку|слушать сказки))',
                    str(text or '').casefold().strip(' .!?…')):
                return self._activity_back(state, 'scene_menu_declined')
            # A title containing "хочу" is not consent to repeat the menu.
            repeat_atom = r'(?:да|давай|ага|угу|конечно|хорошо|ладно|хочу|повтори|повторить|ещ[её] раз|пожалуйста|спасибо|нет|неа|не хочу|не надо|не нужно|не повторяй|достаточно|понятно)'
            repeat = re.fullmatch(repeat_atom + rf'(?:[\s,]+{repeat_atom}){{0,5}}',
                str(text or '').casefold().strip(' .!?…'))
            from .activity_requests import activity_alternatives
            if not repeat and (state.scene_menu_phase != 'repeat_listen' or activity_alternatives(text)):
                if not addressed:
                    return self._session_action_noop(state, 'background_speech_ignored')
                if state.active_audio_id == CATALOGUE_CLARIFY:
                    return self._decision(state, [], 'scene_menu_choice_clarification_waiting')
                state.scene_menu_answers[state.mode] = 'skipped'
                state.scene_menu_phase = 'ready'
                state.state_version += 1
                return self._decision(state, [{'type':'audio_stop'}, {'type':'capture_close'}, {'type':'capture_open'},
                    self._dialogue_prompt(CATALOGUE_CLARIFY, CATALOGUE_CLARIFY_TEXT)],
                    'scene_menu_choice_clarification', clear_audio=True)
        if (state.mode == 'personal_story_theme' and verified and not state.scene_menu_refresh_required
                and getattr(self, 'personal_story_capable', False)
                and (intent == '__custom_story__' or any(item['id'] == intent for item in state.personal_story_selection))):
            state.scene_menu_answers[state.mode] = 'skipped'
            state.scene_menu_phase = 'ready'
            state.state_version += 1
            return None
        if state.mode == 'schedule_weather' and verified and not state.scene_menu_refresh_required:
            from .canonical_services import day_information_intent, day_person_location
            if addressed and day_person_location(text or ''):
                state.scene_menu_answers[state.mode] = 'skipped'
                state.scene_menu_phase = 'ready'
                state.state_version += 1
                return self._decision(state, [{'type': 'audio_stop'}, {'type': 'capture_open'},
                    self._dialogue_prompt('DAY_CLARIFY', DAY_PERSON_TEXT)],
                    'day_person_location_unknown', clear_audio=True)
            if day_information_intent(text or '') is not None:
                state.scene_menu_answers[state.mode] = 'skipped'
                state.scene_menu_phase = 'ready'
                state.state_version += 1
                return None
        if state.mode == 'support_menu' and verified and not state.scene_menu_refresh_required:
            from .canonical_contract import normalize_exhibition_repeat_answer
            repeat_ans = normalize_exhibition_repeat_answer(text or '') or (intent if intent in {'yes', 'no'} else None)
            if state.scene_menu_phase != 'repeat_listen' or repeat_ans is None:
                if str(text or '').casefold().strip(' .!?') in {'назад', 'отмена', 'вернись назад', 'выйти'}:
                    return self._activity_back(state, 'scene_menu_back_by_voice')
                if str(text or '').strip():
                    if not addressed:
                        # Typed/explicit support choices were handled above; a
                        # stray open-mic sentence does not choose 'ask Mishka'.
                        return self._session_action_noop(state, 'background_speech_ignored')
                    state.scene_menu_answers[state.mode] = 'skipped'
                    state.scene_menu_phase = 'ready'
                    return self._start_support_conversation(state, 'ask', current_question=str(text))
        if state.scene_menu_phase in {'narrating','repeat_prompt'}:
            return self._decision(state,[],'scene_menu_not_listening')
        if state.scene_menu_refresh_required:
            return self._decision(state,[],'scene_menu_refresh_required')
        if state.scene_menu_phase!='repeat_listen':return None
        if not verified:return self._decision(state,[],'scene_menu_answer_unverified')
        from .canonical_services import day_information_intent
        from .personal_story import story_theme
        request = ((state.mode == 'schedule_weather' and day_information_intent(text or '') is not None)
                   or (state.mode == 'personal_story_theme' and getattr(self,'personal_story_capable',False)
                       and any(item['id'] == intent for item in state.personal_story_selection)))
        if request:
            state.scene_menu_answers[state.mode]='skipped'
            state.scene_menu_phase='ready'
            state.state_version+=1
            return None
        from .canonical_contract import normalize_exhibition_repeat_answer
        answer=normalize_exhibition_repeat_answer(text or '') or (intent if intent in {'yes','no'} else None)
        if answer is None:
            return self._decision(state, [], 'scene_menu_repeat_noise_ignored')
        state.scene_menu_answers[state.mode]=answer
        state.scene_menu_phase='narrating' if answer=='yes' else 'ready'
        state.state_version+=1
        effects=[{'type':'capture_close'}]
        if answer=='yes':effects.append({'type':'narrate_scene_menu','content_id':SCENE_AUDIO[state.mode],'scene':state.mode})
        elif state.audio_open and state.interaction_open and state.mode in SCENE_AUDIO:effects.append({'type':'capture_open'})
        return self._decision(state,effects,'scene_menu_repeat_'+answer,clear_audio=True)
