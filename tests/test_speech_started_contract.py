"""Confirmed near-end speech interrupts output without completing its question."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from app.foundation.canonical_contract import CanonicalEvent, CanonicalRuntime
from app.foundation.game_engine import current_challenge
from app.scenarios.canonical_graph import CanonicalLangGraphAuthorizer


@pytest.mark.parametrize('mode', [
    'root_menu', 'game_menu', 'fixed_story_menu', 'personal_story_theme', 'schedule_weather',
    'support_intake', 'wellbeing_check', 'exhibition_name_capture', 'exhibition_name_question',
    'exhibition_age_prompt', 'exhibition_age_selection', 'exhibition_menu_tutorial_buttons',
    'exhibition_menu_repeat_prompt', 'exhibition_menu_replay_buttons',
    'fixed_story_playing', 'story_speech_analysis', 'personal_story_playing',
])
def test_noisy_onset_does_not_disturb_non_dialogue_audio(mode):
    h = SpeechOnset(mode, 'PHRASE_099', noisy=True)
    before = deepcopy(h.state.snapshot())
    result = h.interrupt()
    assert result['reason'] == 'speech_started_background' and result['effects'] == []
    assert h.state.snapshot() == before


@pytest.mark.parametrize('game_id', ['word_game', 'quiz', 'odd_one_out', 'repeat_pattern'])
def test_noisy_onset_neither_answers_a_game_nor_skips_its_prompt(game_id):
    h = SpeechOnset(content=None, noisy=True)
    h.game_prompt(game_id)
    before = deepcopy(h.state.snapshot())
    result = h.interrupt()
    assert result['reason'] == 'speech_started_background' and result['effects'] == []
    assert h.state.snapshot() == before


def test_noisy_policy_still_accepts_an_authorized_dialogue_interruption():
    h = SpeechOnset(noisy=True)
    result = h.interrupt()
    assert result['reason'] == 'speech_started_interrupted'
    assert h.state.mode == 'bear_dialogue' and not h.state.playback_lease
    assert {'type': 'audio_stop'} in result['effects']


class SpeechOnset:
    def __init__(self, mode='bear_dialogue', content='DIALOGUE_INTRO', *, start_audio=True, noisy=False):
        # A confirmed onset can cut playback only in the interruptible
        # profile. The noisy profile also runs on the Clinical stand and
        # keeps the owner until recognition outside ordinary dialogue.
        self.runtime = CanonicalRuntime(exhibition_mode=noisy, monotonic_now=lambda: 10.)
        self.state = self.runtime._new_state('speech-onset', None)
        self.state.mode, self.state.handset = mode, 'up'
        self.state.expected_inputs = ['speech', 'button_5', 'button_7', 'handset_down']
        self.runtime.sessions[self.state.session_id] = self.state
        self.sequence = 0
        if content:
            self.runtime._decision(self.state, [{'type': 'dialogue_prompt', 'content_id': content}], 'fixture')
            if start_audio:
                self.started()

    def send(self, kind='SpeechStarted', payload=None, *, authorized=True, text=None, version=None, **kwargs):
        self.sequence += 1
        return self.runtime.handle(CanonicalEvent(kind, self.state.session_id, self.sequence,
            self.state.state_version if version is None else version, 'test', payload or {},
            f'onset:{self.sequence}', 100., 10.), speech_started_authorized=authorized,
            transient_text=text, **kwargs)

    def interrupt(self, **kwargs):
        return self.send(payload={'playback_lease': self.state.playback_lease}, **kwargs)

    def started(self):
        return self.send('AudioStarted', {'response_id': self.state.active_audio_id,
            'playback_lease': self.state.playback_lease})

    def game_prompt(self, game_id, *, start_audio=True):
        self.runtime._start_game(self.state, game_id, 10.)
        self.send('AudioCompleted', {'response_id': self.state.active_audio_id,
            'playback_lease': self.state.playback_lease})
        assert self.state.active_audio_id == 'GAME_PROMPT'
        if start_audio:
            self.started()


@pytest.mark.parametrize('source', ['audio', 'nearend', 'server', 'speech_started_authorized'])
def test_source_or_payload_cannot_authorize_speech_started(source):
    h = SpeechOnset()
    before = deepcopy(h.state.snapshot())
    sequences, correlations = dict(h.state.last_sequence_by_source), set(h.state.seen_correlations)
    event = CanonicalEvent('SpeechStarted', h.state.session_id, 1, h.state.state_version,
        source, {'playback_lease': h.state.playback_lease, 'speech_started_authorized': True,
                 'authorized': True}, 'forged', 100., 10.)
    result = h.runtime.handle(event)
    assert result['reason'] == 'speech_started_untrusted'
    assert result['effects'] == [] and h.state.snapshot() == before
    assert h.state.last_sequence_by_source == sequences and h.state.seen_correlations == correlations


@pytest.mark.parametrize('mutation', ['down', 'idle', 'idle_mode', 'closed', 'safety', 'safety_stop',
    'wrong_lease', 'missing_lease', 'queued'])
def test_ineligible_or_unstarted_output_is_unchanged(mutation):
    h = SpeechOnset()
    payload = {'playback_lease': h.state.playback_lease}
    if mutation == 'down': h.state.handset = 'down'
    if mutation == 'idle': h.state.interaction_idle = True
    if mutation == 'idle_mode': h.state.mode = 'idle'
    if mutation == 'closed': h.state.interaction_route = None
    if mutation == 'safety': h.state.safety_severity = 'concern'
    if mutation == 'safety_stop': h.state.mode, h.state.safety_severity = 'safety_stop', 'urgent'
    if mutation == 'wrong_lease': payload['playback_lease'] = 'old-output'
    if mutation == 'missing_lease': payload.clear()
    if mutation == 'queued': h.state.audio_status = 'queued'
    before = deepcopy(h.state.snapshot())
    result = h.send(payload=payload)
    assert result['effects'] == [] and h.state.snapshot() == before


def test_stale_version_duplicate_and_old_output_cannot_interrupt_a_successor():
    h = SpeechOnset()
    old_lease = h.state.playback_lease
    before = deepcopy(h.state.snapshot())
    assert h.interrupt(version=h.state.state_version + 1)['reason'] == 'stale_state_version'
    assert h.state.snapshot() == before
    h.runtime._decision(h.state, [{'type': 'dialogue_prompt', 'content_id': 'DIALOGUE_RETURN'}], 'replacement')
    h.started()
    before = deepcopy(h.state.snapshot())
    assert h.send(payload={'playback_lease': old_lease})['effects'] == []
    assert h.state.snapshot() == before
    h.interrupt()
    before = deepcopy(h.state.snapshot())
    assert h.send(payload={'playback_lease': old_lease})['effects'] == []
    assert h.state.snapshot() == before


@pytest.mark.parametrize('game_id', ['quiz', 'odd_one_out'])
def test_playing_prompt_opens_the_same_question_without_advancement(game_id):
    h = SpeechOnset(content=None)
    h.game_prompt(game_id)
    engine = h.state.game_engine_state
    version = h.state.state_version
    lease = h.state.playback_lease
    question = current_challenge(engine)
    result = h.interrupt()
    assert result['reason'] == 'speech_started_interrupted'
    assert h.state.game_engine_state.phase == 'playing' and h.state.game_audio_stage == 'playing'
    assert h.state.game_engine_state.round == engine.round
    assert current_challenge(h.state.game_engine_state) == question
    assert h.state.state_version == version
    assert h.state.active_audio_id is None and h.state.playback_lease is None
    assert h.state.audio_status == 'cancelled'
    assert {'type': 'audio_stop'} in result['effects']
    assert not any(e['type'] in {'game_prompt', 'speak', 'dialogue_prompt'} for e in result['effects'])
    assert h.send('AudioCompleted', {'response_id': 'GAME_PROMPT', 'playback_lease': lease})['effects'] == []
    assert h.state.game_engine_state.round == engine.round
    result = h.send('VoiceIntentReady', {'intent': 'free_speech'}, text=str(question.answer))
    assert result['reason'] == 'game_progress'
    assert h.state.game_engine_state.round == engine.round + 1


def test_clinical_word_prompt_needs_a_verified_word_to_yield_not_raw_onset():
    h = SpeechOnset(content=None)
    h.game_prompt('word_game')
    before = deepcopy(h.state.snapshot())
    lease = h.state.playback_lease
    assert h.interrupt()['reason'] == 'speech_started_game_waiting'
    assert h.state.snapshot() == before
    result = h.send('VoiceIntentReady', {'intent': 'free_speech'}, text='Тигр')
    assert result['reason'] == 'word_game_prompt_waiting' and h.state.playback_lease == lease
    # The application has separately verified the exact current word and
    # admission/ownership; the reducer can commit that turn, not raw onset.
    result = h.send('VoiceIntentReady', {'intent': 'free_speech'}, text='Тигр',
        early_word_authorized=True, personal_welcome_answer_verified=True)
    assert result['reason'] == 'word_game_turn'
    assert {'type':'audio_stop'} in result['effects']
    assert h.state.playback_lease is None and h.state.game_engine_state.round == 0
    assert h.send('AudioCompleted', {'response_id':'GAME_PROMPT', 'playback_lease':lease})['effects'] == []


@pytest.mark.parametrize('game_id', ['word_game', 'quiz', 'odd_one_out', 'repeat_pattern'])
def test_queued_prompt_does_not_open_answers_or_start_demonstration(game_id):
    h = SpeechOnset(content=None)
    h.game_prompt(game_id, start_audio=False)
    before = deepcopy(h.state.snapshot())
    assert h.interrupt()['effects'] == []
    assert h.state.snapshot() == before


def test_interrupted_repeat_instruction_does_not_pretend_demonstration_was_heard():
    h = SpeechOnset(content=None)
    h.game_prompt('repeat_pattern')
    engine = h.state.game_engine_state
    h.interrupt()
    assert h.state.game_engine_state == engine
    assert h.state.game_engine_state.phase == 'instruction'
    assert h.state.game_engine_state.demonstration_deadline is None
    assert h.state.game_audio_stage == 'playing'
    repeat = h.send('VoiceIntentReady', {'intent': 'free_speech'}, text='Повтори')
    assert repeat['reason'] == 'game_voice_repeated'
    assert h.state.game_engine_state.phase == 'instruction'
    assert h.state.active_audio_id == 'GAME_PROMPT'


def test_generated_word_tail_preserves_engine_and_reserved_answer():
    h = SpeechOnset(content=None)
    h.game_prompt('word_game')
    h.send('AudioCompleted', {'response_id': 'GAME_PROMPT', 'playback_lease': h.state.playback_lease})
    engine, version = h.state.game_engine_state, h.state.state_version
    h.sequence += 1
    answer = CanonicalEvent('VoiceIntentReady', h.state.session_id, h.sequence, version,
        'answer', {'intent': 'free_speech'}, 'word-answer', 100., 10.)
    receipt, rejected = h.runtime.reserve_voice(answer)
    assert rejected is None
    result = h.send()
    assert result['reason'] == 'speech_started_interrupted'
    assert h.state.game_engine_state == engine and h.state.state_version == version
    handled = h.runtime.handle(answer, transient_text='машина', _voice_admission=receipt)
    assert handled['reason'] == 'word_game_turn'


@pytest.mark.parametrize('ready', [False, True])
def test_name_confirmation_readiness_and_pending_name_survive_interruption(ready):
    h = SpeechOnset('exhibition_name_capture', 'NAME_CONFIRMATION', noisy=True)
    h.state.pending_name, h.state.name_confirmation_ready = 'Аня', ready
    h.interrupt()
    assert h.state.pending_name == 'Аня' and h.state.name_confirmation_ready is ready
    if not ready:
        result = h.send('VoiceIntentReady', {'intent': 'yes'}, text='Да')
        assert result['reason'] == 'exhibition_name_confirmation_waiting'
        assert h.state.mode == 'exhibition_name_capture' and not h.state.onboarding_name_collected


def test_name_question_becomes_ambient_capture_without_a_replacement_prompt():
    h = SpeechOnset('exhibition_name_question', 'PHRASE_099')
    version = h.state.state_version
    result = h.interrupt()
    assert h.state.mode == 'exhibition_name_capture' and h.state.state_version == version + 1
    assert {'type': 'lighting_preset', 'preset': 'NAME_LISTENING'} in result['effects']
    assert {'type': 'capture_open'} in result['effects']
    assert not any(e['type'] in {'speak', 'dialogue_prompt'} for e in result['effects'])


@pytest.mark.parametrize('mode', ['exhibition_age_prompt', 'exhibition_age_hint'])
def test_age_prompt_keeps_its_existing_terminal_boundary(mode):
    h = SpeechOnset(mode, 'PHRASE_108', noisy=True)
    before = deepcopy(h.state.snapshot())
    assert h.interrupt()['effects'] == []
    assert h.state.snapshot() == before
    result = h.send('VoiceIntentReady', {'intent': 'age'}, text='Мне пять лет')
    assert h.state.mode == mode and h.state.age_band_source == 'anonymous_default'
    assert result['reason'] != 'exhibition_age_selected'


@pytest.mark.parametrize("mode,target,content", [
    ("exhibition_age_prompt", "exhibition_age_selection", "PHRASE_108"),
    ("exhibition_menu_repeat_prompt", "exhibition_menu_repeat_listen", "PHRASE_009"),
    ("exhibition_menu_tutorial_buttons", "root_menu", "PHRASE_008"),
    ("exhibition_menu_replay_buttons", "root_menu", "PHRASE_008"),
])
def test_interruptible_profile_and_graph_agree_on_the_opening_transition(mode, target, content):
    h = SpeechOnset(mode, content)
    assert h.interrupt()["reason"] == "speech_started_interrupted"
    assert h.state.mode == target and not h.state.active_audio_id
    assert "speech" in h.state.expected_inputs


def test_age_selection_interrupts_in_place():
    h = SpeechOnset('exhibition_age_selection', 'AGE_CLARIFY')
    version = h.state.state_version
    h.interrupt()
    assert h.state.mode == 'exhibition_age_selection' and h.state.state_version == version
    assert h.state.age_clarification_issued is False and 'speech' in h.state.expected_inputs


@pytest.mark.parametrize('noisy', [True, False])
@pytest.mark.parametrize('verified', [True, False])
def test_help_listening_preserves_the_same_reserved_turn_without_fabricating_a_verdict(noisy, verified):
    h = SpeechOnset('wellbeing_check', 'HELP_INTRO', noisy=noisy)
    h.state.support_question_kind = 'listen'
    version = h.state.state_version
    h.sequence += 1
    answer = CanonicalEvent('VoiceIntentReady', h.state.session_id, h.sequence, version,
        'answer', {'intent': 'wellbeing_repeat'}, 'wellbeing-answer', 100., 10.)
    receipt, rejected = h.runtime.reserve_voice(answer)
    assert rejected is None
    onset = h.interrupt()
    assert onset['reason'] == ('speech_started_background' if noisy else 'speech_started_interrupted')
    assert h.state.support_question_kind == 'listen' and h.state.state_version == version
    result = h.runtime.handle(answer, transient_text='Повтори', _voice_admission=receipt,
                              personal_welcome_answer_verified=verified)
    assert result['reason'] == ('wellbeing_repeat' if verified else 'help_listening')
    assert h.state.mode == 'wellbeing_check' and h.state.support_question_kind == 'listen'
    assert h.state.support_alert_kind is None and h.state.safety_severity == 'none'
    if verified:
        assert h.state.active_audio_id == 'HELP_INTRO'
    else:
        assert not result['effects']


@pytest.mark.parametrize('content', ['INITIATIVE_OFFER', 'DIALOGUE_OFFER'])
def test_stopping_an_offer_cannot_grant_consent_readiness(content):
    h = SpeechOnset(content=content)
    h.state.pending_game_offer, h.state.game_offer_id, h.state.game_offer_ready = 'quiz', 'offer-1', False
    offer = SimpleNamespace(ready=False)
    h.state.pending_initiative = offer
    version = h.state.state_version
    h.interrupt()
    assert h.state.pending_game_offer == 'quiz' and not h.state.game_offer_ready
    assert h.state.pending_initiative is offer and not offer.ready
    assert h.state.state_version == version


@pytest.mark.parametrize('mode', ['root_menu', 'game_menu', 'fixed_story_menu',
    'personal_story_theme', 'schedule_weather', 'support_intake', 'bear_dialogue'])
def test_menu_or_dialogue_interruption_stays_in_the_same_phase(mode):
    h = SpeechOnset(mode, 'SECTION_ROOT' if mode == 'root_menu' else 'DIALOGUE_INTRO')
    phase, version = h.state.scene_menu_phase, h.state.state_version
    result = h.interrupt()
    assert result['reason'] == 'speech_started_interrupted'
    assert h.state.mode == mode and h.state.scene_menu_phase == phase and h.state.state_version == version
    assert h.state.active_audio_id is None and {'type': 'capture_open'} in result['effects']


@pytest.mark.parametrize('mode,story', [('fixed_story_playing', 'fixed_aibolit_v1'),
    ('story_speech_analysis', 'fixed_aibolit_v1'), ('personal_story_playing', 'PERSONAL_STORY')])
def test_story_speech_started_does_not_pause_playing_story(mode, story):
    h = SpeechOnset(mode, story)
    h.state.active_story_id = story
    lease = h.state.playback_lease
    result = h.interrupt()
    assert result['reason'] == 'speech_started_ineligible' and h.state.mode == mode
    assert h.state.playback_lease == lease and h.state.active_audio_id == story
    assert not result['effects']


def test_graph_authorizes_only_the_expected_onboarding_speech_transitions():
    graph = CanonicalLangGraphAuthorizer()
    for mode in ('fixed_story_playing', 'personal_story_playing', 'story_speech_analysis'):
        assert not graph.authorize(mode, 'story_paused', 'SpeechStarted')['ok']
        assert not graph.authorize(mode, 'root_menu', 'SpeechStarted')['ok']
    assert graph.authorize('exhibition_name_question', 'exhibition_name_capture', 'SpeechStarted')['ok']
    assert graph.authorize('exhibition_age_prompt', 'exhibition_age_selection', 'SpeechStarted')['ok']
    assert graph.authorize('exhibition_menu_repeat_prompt', 'exhibition_menu_repeat_listen', 'SpeechStarted')['ok']
    for mode in ('exhibition_menu_tutorial_buttons', 'exhibition_menu_replay_buttons'):
        assert graph.authorize(mode, 'root_menu', 'SpeechStarted')['ok']
        assert not graph.authorize(mode, 'exhibition_age_selection', 'SpeechStarted')['ok']
    assert not graph.authorize('exhibition_name_question', 'exhibition_age_selection', 'SpeechStarted')['ok']
    assert not graph.authorize('safety_stop', 'story_paused', 'SpeechStarted')['ok']


@pytest.mark.parametrize('mode,content,game_id', [
    ('exhibition_name_question', 'PHRASE_099', None),
    ('exhibition_name_capture', 'NAME_CONFIRMATION', None),
    ('wellbeing_check', 'PHRASE_084', None),
    ('root_menu', 'SECTION_ROOT', None),
    ('game_active', None, 'word_game'),
    ('game_active', None, 'quiz'),
    ('game_active', None, 'odd_one_out'),
])
def test_real_owned_audio_started_ack_opens_interruption_without_changing_the_question(mode, content, game_id):
    h = SpeechOnset(mode, content, start_audio=False)
    if game_id:
        h.game_prompt(game_id, start_audio=False)
    assert h.state.audio_status == 'queued'
    before = deepcopy(h.state.snapshot())
    started = h.started()
    assert started['reason'] == 'audio_playback_started' and started['effects'] == []
    assert h.state.audio_status == 'playing'
    before['audio_status'] = 'playing'
    assert h.state.snapshot() == before
    expected = 'speech_started_game_waiting' if game_id == 'word_game' else 'speech_started_interrupted'
    assert h.interrupt()['reason'] == expected


@pytest.mark.parametrize('mutation', ['down', 'closed', 'wrong_id', 'wrong_lease', 'missing_lease',
    'no_audio', 'paused'])
def test_unowned_or_late_audio_started_ack_cannot_change_state(mutation):
    h = SpeechOnset(start_audio=False)
    payload = {'response_id': h.state.active_audio_id, 'playback_lease': h.state.playback_lease}
    if mutation == 'down': h.state.handset = 'down'
    if mutation == 'closed': h.state.interaction_route = None
    if mutation == 'wrong_id': payload['response_id'] = 'old-content'
    if mutation == 'wrong_lease': payload['playback_lease'] = 'old-lease'
    if mutation == 'missing_lease': payload.pop('playback_lease')
    if mutation == 'no_audio': h.state.active_audio_id = h.state.playback_lease = None
    if mutation == 'paused': h.state.audio_status = 'paused'
    before = deepcopy(h.state.snapshot())
    result = h.send('AudioStarted', payload)
    assert result['effects'] == [] and h.state.snapshot() == before
