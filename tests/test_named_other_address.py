"""Synthetic native voice path. No recorded child, external recognizer or network."""
import pytest
from app.foundation.voice_controls import named_other_address
from clinical_menu_guide_helpers import scene, say, key, playback_started

VISITOR = 'Здравствуйте, Семён Геннадьевич, как вы поживаете?'


@pytest.mark.parametrize("text", [
    VISITOR, 'здравствуйте семен геннадьевич как вы поживаете',
    'Привет, Ира, как дела?', 'Доброе утро, Ольга Ивановна! Как у вас дела?',
    'Оля, иди сюда!', 'Андрюша, подойди сюда.',
])
def test_only_an_explicit_greeting_or_physical_call(text):
    assert named_other_address(text)


@pytest.mark.parametrize("text", [
    'Привет, Миша, как дела?', 'Привет, Мишка, как дела?', 'Мишка, иди сюда!', 'Добрый вечер! Как вы поживаете?',
    'Привет, Здоровяк, как ты?', 'Привет, как твои дела?', 'Привет, меня зовут Ира',
    'Меня зовут Семён Геннадьевич', 'Ваня', 'Мишка, как дела у Иры?',
    'Мишка, позови врача', 'Ира, помоги мне', 'Мишка, открой игры',
    'Андрюша меня зовут', 'Ира, мне трудно дышать', 'Ира, как дела?',
    'Привет, Оля, как дела? Мне нужна помощь', 'Привет, Ира, как дела? Мишка, повтори меню',
    'Мишка, пока!', 'Здравствуйте, я Семён, как вы?', 'Я тоже хочу сказать «Привет, Ира, как дела?»',
])
def test_ordinary_words_and_explicit_child_requests_are_not_censored(text):
    assert not named_other_address(text)


def test_missing_optional_dictionary_is_not_evidence(monkeypatch):
    from app.foundation import word_game
    monkeypatch.setattr(word_game, '_morphology', lambda: None)
    assert not named_other_address(VISITOR)


@pytest.mark.asyncio
@pytest.mark.parametrize("where", ["tour", "ready", "story", "age", "help", "chat"])
async def test_live_headless_other_addressee_preserves_owner_and_next_turn(where):
    async with scene(where if where not in {"chat", "help"} else "ready") as (h, s):
        if where in {"chat", "help"}:
            await key(h, s, 6 if where == 'chat' else 5)
            if h.state.active_audio_id:
                await playback_started(h)
        def snapshot():
            st = h.state
            return (st.mode, st.active_audio_id, st.playback_lease, st.support_alert_kind,
                    st.non_critical_alert_kind, st.age_years, st.display_name, st.voice_retry_count)
        before = snapshot()
        result = await say(h, s, VISITOR)
        assert result['pcm'] and result['updates'] == ['speech_addressed_elsewhere']
        if where == 'chat':
            # Dialogue barge-in, unlike menu barge-in, consumes the current
            # intro on VAD *before* ASR can identify the addressee. Never
            # replay a stale lease, start a reply, or poison the next turn.
            asr = next(step for stage, step in result['steps'] if stage == 'asr')
            assert before[1] == 'DIALOGUE_INTRO' and before[2]
            assert asr['audio'] is None
            assert snapshot() == (before[0], None, None, *before[3:])
        else:
            assert snapshot() == before
        expected = {
            'tour': ('Мишка, повтори меню', 'root_menu_repeated'),
            'ready': ('Открой сказки', 'voice_open_activity'),
            'story': ('Мишка, а что такое своя история?', 'story_menu_guide'),
            'age': ('Мне пять?', 'exhibition_age_selected'),
            'help': ('Позови взрослого, пожалуйста', 'help_requested'),
            'chat': ('Мишка, пока!', 'dialogue_goodbye'),
        }
        text, reason = expected[where]
        follow = await say(h, s, text)
        assert follow['updates'] == [reason]


@pytest.mark.asyncio
@pytest.mark.parametrize('text', [
    'Привет, Ира, как дела? Мне трудно дышать',
    'Оля, иди сюда, мне трудно дышать',
    'Здравствуйте, Семён Геннадьевич! Мне трудно дышать',
])
async def test_mixed_urgent_speech_always_runs_safety_first(text):
    async with scene('tour') as (h, s):
        result = await say(h, s, text)
        assert result['updates'] == ['urgent_safety']
        assert h.state.mode == 'safety_stop'
