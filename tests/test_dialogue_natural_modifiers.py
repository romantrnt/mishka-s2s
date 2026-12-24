"""Regression tests for natural Russian modifiers in conversation focus and worker lifecycle."""
from app.foundation.system_prompt import (
    conversation_focus,
    grounded_rewording,
    social_repair,
    unclear_reference,
)


def test_bear_growl_request_allows_natural_bear_adjectives():
    for phrase in (
        "Порычи как настоящий медведь!",
        "Порычи как большой мишка",
        "Покажи, как рычит лесной медвежонок",
        "Можешь порычать как добрый медведь?",
    ):
        focus = conversation_focus(phrase, [], name=None, young=False, older=False)
        assert focus is not None and focus.speech == "growl", phrase
        repaired = social_repair(
            focus.speech, "Гав-гав! А ты любишь медведей?",
            young=False, older=False, retry=False, request=phrase, offer=False, name=None,
        )
        assert repaired and "Грр!" in repaired and "Гав" not in repaired

    # Other animals must still not trigger bear-growl focus.
    for other in ("Порычи как лев", "Порычи как тигр", "Полай как собака"):
        focus = conversation_focus(other, [], name=None, young=False, older=False)
        assert focus is None or focus.speech != "growl", other


def test_sadness_focus_and_singular_reference_handle_degree_adverbs():
    phrase = "Мне немного грустно, потому что мой друг уехал."
    focus = conversation_focus(phrase, [], name=None, young=False, older=True)
    assert focus is not None
    assert "откликнись на переживание" in focus.instruction
    assert "Не предлагай молчать или развлечься" in focus.instruction

    # Singular friend in modified sadness utterance still prevents inventing a pair.
    assert unclear_reference(
        "Они друзья?",
        [(phrase, "Понимаю, когда друг уезжает, бывает грустно. Хочешь рассказать о нём?")],
        name=None,
    ) is True


def test_skill_focus_catches_temporal_adverbs_and_unseen_drawing_praise():
    bike = conversation_focus("Я сегодня научился кататься на велосипеде!", [], name=None, young=False, older=True)
    assert bike is not None and bike.anchor is not None and bike.anchor[0] == "skill"
    assert grounded_rewording(bike, "Это здорово! Я рад за тебя.", name=None) is not None

    dragons = conversation_focus("А ещё я умею рисовать драконов!", [], name=None, young=False, older=True)
    assert dragons is not None and dragons.anchor is not None and dragons.anchor[0] == "skill"
    repaired = grounded_rewording(
        dragons, "Какие красивые драконы! Хочешь рассказать, как ты их рисуешь?", name=None
    )
    assert repaired is not None
    assert "красивые" not in repaired.lower()
    assert "медвежат" not in repaired.lower()


def test_experimental_tts_worker_arms_parent_death_signal():
    import scripts.experimental_tts_worker as worker
    assert callable(worker._arm_parent_death_signal)
