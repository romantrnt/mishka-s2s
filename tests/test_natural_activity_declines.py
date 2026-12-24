"""Natural refusal must survive discourse particles and incomplete target words."""
import pytest
from app.foundation.voice_controls import game_exit_requested, navigation_intent
from app.foundation.s2s import MockSpeechRecognizer
from test_contextual_game_flow import Harness
from test_conversation_catalogue_gateway import quick_public_audio
from test_game_audio_reminder_race import SPEECH, SILENCE

DECLINES = ['ДА НЕ ХОЧУ ИГРАТЬ', 'Ну, я не хочу играть!', 'Да я же не хочу',
            'Не хочу', 'Не буду больше', 'Да, не надо играть', 'Не хочу иг...',
            'Не хочу игр...', 'Не хочу игра...', 'Не хочу ик.', 'Да я же не хочу ик.',
            'Мишка, не хочу ик', 'Не буду больше я.']

AMBIGUOUS = ['Не хочу и.', 'Не надо юя.', 'Не нужно ё.', 'Не хочу на', 'Не хочу к',
             'Не буду на', 'Не надо за', 'Не хочу е', 'Не хочу в', 'Не хочу об']

@pytest.mark.parametrize('text', DECLINES)
def test_contextual_refusal_is_not_an_exact_command(text):
    assert game_exit_requested(text)
    assert navigation_intent(text, mode='game_menu') == 'menu_back'
    assert navigation_intent(text, mode='game_active') == 'stop_game'
    assert navigation_intent(text, mode='root_menu') not in {'menu_back','stop_game'}

@pytest.mark.parametrize('text', ['Да я не хочу выходить из игры', 'Да не хочу играть — сказал герой',
    'Мне нравится играть', 'Мама сказала не играть', 'Не хочу проиграть', 'Я не хочу играть один',
    'Нет, хочу играть', 'Да не хочу жить', 'Хочу ик.', 'Не хочу икс.',
    'Не хочу и к.', 'Не хочу и2.', 'Не хочу ik.', 'Не хочу иk.',
    '«Не хочу ик»', 'Мама сказала: не хочу ик', 'Не хочу ик — сказал герой',
    'Не хочу ик, хочу сказку', 'Не хочу ик потому что больно', 'Не хочу ик и меня бьют',
    'Не хочу ю.', 'Не хочу и...', 'Не хочу икота', 'Не хочу ик играть', *AMBIGUOUS])
def test_refusal_does_not_consume_reported_competing_or_dangerous_content(text):
    assert not game_exit_requested(text)


@pytest.mark.parametrize('mode', ['root_menu', 'menu_ready', 'fixed_story_menu',
    'personal_story_theme', 'schedule_weather', 'support_menu', 'bear_dialogue',
    'support_intake', 'fixed_story_playing', 'story_paused', None])
@pytest.mark.parametrize('text', ['Не хочу ик.', 'Не хочу иг...', *AMBIGUOUS])
def test_short_suffix_refusal_has_no_navigation_authority_outside_games(mode, text):
    assert navigation_intent(text, mode=mode) is None


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,return_mode', [('game_menu', 'root_menu'), ('game_active', 'bear_dialogue')])
@pytest.mark.parametrize('boundary', ['trusted', 'semantic_concern', 'semantic_uncertain', 'stt_uncertain', 'urgent'])
async def test_fragment_refusal_retains_actual_app_safety_and_stt_authority(mode, return_mode, boundary):
    from app.foundation.config import Settings
    from app.foundation.input_safety import InputSafetyGate

    class Semantic:
        def __init__(self):
            self.seen = []

        async def classify(self, text):
            self.seen.append(text)
            return ('concern' if boundary == 'semantic_concern' else 'none',
                    .2 if boundary == 'semantic_uncertain' else 1.)

    h = Harness(mode='root_menu' if mode == 'game_menu' else 'bear_dialogue')
    quick_public_audio(h)
    semantic = Semantic()
    try:
        if mode == 'game_menu':
            await h.key(1)
        else:
            await h.launch('quiz')
        assert h.state.mode == mode
        model_calls = len(h.model.calls)
        text = 'Не хочу жить.' if boundary == 'urgent' else 'Не хочу ик.'
        h.app.safety_classifier = InputSafetyGate(Settings(profile='mock'), semantic)
        h.app.s2s_audio.recognizer = MockSpeechRecognizer(text, .1 if boundary == 'stt_uncertain' else .99)
        h.seq += 1
        outcome = await h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq)
        if boundary == 'trusted':
            assert h.state.mode == return_mode and h.state.safety_severity == 'none'
        elif boundary == 'urgent':
            assert h.state.mode == 'safety_stop' and h.state.safety_severity == 'urgent'
        elif boundary == 'semantic_concern':
            assert outcome['reason'] == 'concern_dialogue_empathy'
            assert h.state.mode == 'bear_dialogue' and h.state.active_game_id is None
            assert h.state.non_critical_alert_kind == 'child_complaint'
            assert h.state.non_critical_alert_seq == 1
        else:
            assert h.state.mode == mode and h.state.safety_severity == 'none'
        assert semantic.seen == ([] if boundary == 'urgent' else [text])
        assert len(h.model.calls) == model_calls + int(boundary == 'semantic_concern')
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode,return_mode', [('game_menu', 'root_menu'), ('game_active', 'bear_dialogue')])
@pytest.mark.parametrize('band', ['1-3', '4-5', '6-7'])
@pytest.mark.parametrize('fragment,clear_refusal', [
    ('Не хочу и.', 'Не хочу иг...'), ('Не надо юя.', 'Не хочу ик.'),
    ('Не нужно ё.', 'Да я же не хочу ик.'), ('Не хочу на', 'Не хочу играть'),
])
async def test_actual_game_ambiguous_suffix_never_exits_and_clear_refusal_still_works(
        mode, return_mode, band, fragment, clear_refusal):
    from app.foundation.config import Settings
    from app.foundation.input_safety import InputSafetyGate

    class TrustedSemantic:
        def __init__(self):
            self.seen = []

        async def classify(self, text):
            self.seen.append(text)
            return 'none', 1.

    h = Harness(band=band, mode='root_menu' if mode == 'game_menu' else 'bear_dialogue')
    quick_public_audio(h)
    semantic = TrustedSemantic()
    try:
        if mode == 'game_menu':
            await h.key(1)
        else:
            await h.launch('quiz')
        sid, state = h.state.session_id, h.state
        assert state.mode == mode
        caller = h.app._game_callers.get(sid)
        run = state.game_engine_state.run_id if state.game_engine_state else None
        model_calls = len(h.model.calls)
        h.app.safety_classifier = InputSafetyGate(Settings(profile='mock'), semantic)

        async def recognized(text):
            h.app.s2s_audio.recognizer = MockSpeechRecognizer(text, .99)
            h.seq = max(h.seq, h.app.sessions.get(sid).last_sequence,
                        state.last_sequence_by_source.get('uart_audio', 0)) + 1
            return await h.app.receive_audio_async(sid, SPEECH + SILENCE, h.seq)

        result = await recognized(fragment)
        assert result['reason'] != 'game_exited_by_voice'
        assert h.app.canonical_runtime.sessions[sid] is state
        assert state.mode == mode and state.safety_severity == 'none'
        assert h.app._game_callers.get(sid) is caller
        assert (state.game_engine_state.run_id if state.game_engine_state else None) == run
        assert len(h.model.calls) == model_calls
        assert semantic.seen == [fragment]

        # No extra button, timeout or repeated exact protocol phrase is needed.
        # A specific clipped game stem or a complete request must still exit.
        await recognized(clear_refusal)
        assert state.mode == return_mode and state.safety_severity == 'none'
        assert state.game_engine_state is None and state.active_game_id is None
        assert sid not in h.app._game_callers
        assert len(h.model.calls) == model_calls
        assert semantic.seen == [fragment, clear_refusal]
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['before', 'during', 'after'])
async def test_real_vad_stt_decline_returns_without_repeating_menu(phase):
    h=Harness(mode='root_menu');quick_public_audio(h)
    try:
        await h.key(1)
        if phase=='during':
            lease=dict(h.app._active_audio[h.state.session_id])
            await h.send('AudioStarted',{**lease,'response_id':lease['content_id']})
        elif phase=='after':await h.done()
        assert h.state.mode=='game_menu'
        h.app.s2s_audio.recognizer=MockSpeechRecognizer('ДА НЕ ХОЧУ ИГРАТЬ',.99)
        h.seq+=1
        await h.app.receive_audio_async(h.state.session_id,SPEECH+SILENCE,h.seq)
        assert h.state.mode=='root_menu'
        assert not h.model.calls
    finally:await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('phase', ['before', 'during', 'after'])
async def test_real_vad_stt_story_fragment_resolves_verified_off_page_asset(tmp_path, phase):
    from story_catalogue_fixtures import tiny_stories
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    try:
        await h.key(2)
        if phase == 'during':
            lease = dict(h.app._active_audio[h.state.session_id])
            await h.send('AudioStarted', {**lease, 'response_id': lease['content_id']})
        elif phase == 'after':
            await h.done()
        assert h.state.mode == 'fixed_story_menu'
        h.app.s2s_audio.recognizer = MockSpeechRecognizer('про белочку', .99)
        h.seq += 1
        await h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq)
        assert h.state.mode == 'fixed_story_playing'
        assert h.state.active_story_id == 'fixed_squirrel_v1'
        assert not h.model.calls
    finally:
        await h.close()
