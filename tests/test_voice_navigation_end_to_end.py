"""End-to-end Point 4 and Voice Navigation Supplement tests across dialogue and menus."""
import json
import pytest

from app.foundation.activity_requests import DialogueInitiative, named_game_candidate, named_story_candidate
from app.foundation.canonical_contract import CanonicalRuntime, FixedStoryManifest
from app.foundation.domain import Event
from app.foundation.s2s import AudioChunk, TurnResult
from test_activity_request_gate import classified
from test_dialogue_initiative_app import model, proposal
from test_navigation_activity_requests import flow
from test_unavailable_activity_app import conversation


def _full_stories(tmp_path):
    manifest = json.loads(open("content/stories/fixed_manifest.json", encoding="utf-8").read())
    import hashlib
    import wave
    for sid, entry in manifest["stories"].items():
        rel = tmp_path / entry["audio_file"]
        rel.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(rel), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(16000)
            wf.writeframes(b"\x00\x00" * 320)
        entry["audio_sha256"] = hashlib.sha256(rel.read_bytes()).hexdigest()
        entry["duration_ms"] = 60000
    mpath = tmp_path / "fixed_manifest.json"
    mpath.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    return FixedStoryManifest(mpath, tmp_path)


async def _full_dialogue(tmp_path):
    h = await conversation()
    stories = _full_stories(tmp_path)
    h.app.canonical_runtime.stories = stories
    ctx = h.app.conversation_contexts[h.sid]
    ctx.verified_story_ids = tuple(stories.stories.keys())
    h.app._load_game_asset = lambda phrase_id, token: AudioChunk((0.1,) * 2400, 24000, token)
    h.app._load_fixed_story_asset = lambda story_id, token: AudioChunk((0.1,) * 2400, 24000, token)
    return h


@pytest.mark.asyncio
@pytest.mark.parametrize("utterance,expected_game", [
    ("Хочу викторинку", "quiz"),
    ("Мишка, включи словечки", "word_game"),
    ("Давай в живые огонёчки", "free_lights"),
    ("Запусти найди лишний", "odd_one_out"),
    ("Поиграем в повторялку", "repeat_pattern"),
])
async def test_dialogue_direct_fuzzy_and_diminutive_game_launch_returns_with_context(tmp_path, utterance, expected_game):
    h = await _full_dialogue(tmp_path)
    try:
        ctx = h.app.conversation_contexts[h.sid]
        await h.send("SpeechReceived", text="Сегодня я видел радугу")
        saved_history = list(ctx.history)

        res = await h.send("SpeechReceived", text=utterance)
        assert h.state.mode == "game_active" and h.state.active_game_id == expected_game
        assert h.state.game_return_mode == "bear_dialogue"
        assert res["reason"] == "game_started"
        caller = h.app._game_callers[h.sid]["context"]
        # Audio exit ("назад") returns to the same conversation without fresh greeting.
        back = await h.send("SpeechReceived", text="Назад")
        assert h.state.mode == "bear_dialogue"
        assert back["reason"] == "game_exited_by_voice"
        assert h.state.active_audio_id == "DIALOGUE_RETURN"
        assert h.app.conversation_contexts[h.sid] is caller
        assert caller.history[:len(saved_history)] == saved_history
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("utterance,expected_story", [
    ("Включи Айболита", "fixed_aibolit_v1"),
    ("Мишка, расскажи айболитика", "fixed_aibolit_v1"),
    ("Послушаем сказку про белочку", "fixed_squirrel_v1"),
    ("Хочу послушать про белку", "fixed_squirrel_v1"),
    ("Про бельчонка", "fixed_squirrel_v1"),
    ("Хочу историю про белочку", "fixed_squirrel_v1"),
    ("Расскажи Лукоморье", "fixed_lukomorye_v1"),
    ("Включи кролика мягкие лапки", "fixed_soft_paws_star_v1"),
    ("Включи сказку Телефон", "fixed_neznayka_v1"),
    ("Включи сказку телефн", "fixed_neznayka_v1"),
])
async def test_dialogue_direct_story_launch_and_natural_finish_preserve_context(tmp_path, utterance, expected_story):
    h = await _full_dialogue(tmp_path)
    try:
        ctx = h.app.conversation_contexts[h.sid]
        await h.send("SpeechReceived", text="У меня есть кот")
        saved_history = list(ctx.history)

        res = await h.send("SpeechReceived", text=utterance)
        assert h.state.mode == "fixed_story_playing"
        assert h.state.active_story_id == expected_story
        assert h.state.activity_return_mode == "bear_dialogue"
        assert res["reason"] == "fixed_story_started"
        caller = h.app._game_callers[h.sid]["context"]

        # Natural story completion returns to bear_dialogue without re-greeting.
        done = await h.terminal()
        assert h.state.mode == "bear_dialogue"
        assert done["reason"] == "fixed_story_finished"
        assert h.state.active_audio_id == "DIALOGUE_RETURN"
        assert h.app.conversation_contexts[h.sid] is caller
        assert caller.history[:len(saved_history)] == saved_history
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("text", [
    "Мне понравилась сказка",
    "Мне понравилась сказка про бельчонка",
    "Я видел белку",
    "Хочу белку",
    "Давай",
    "Открой викторину или слова",
    "Мама сказала: открой игры",
    "Не открывай игры",
])
async def test_mentions_ambiguities_and_bare_davai_without_offer_stay_in_dialogue(tmp_path, text):
    h = await _full_dialogue(tmp_path)
    try:
        assert named_game_candidate(text) is None
        assert named_story_candidate(text, h.app.conversation_contexts[h.sid]) is None
        model(h, "<say>Понимаю, расскажи подробнее!</say>")
        await h.send("SpeechReceived", text=text)
        assert h.state.mode == "bear_dialogue"
        assert h.state.active_game_id is None and h.state.active_story_id is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind,target,expected_mode,consent_word", [
    ("game", "quiz", "game_active", "Давай"),
    ("game", "games", "game_menu", "Погнали"),
    ("story", "fixed_aibolit_v1", "fixed_story_playing", "Давай"),
    ("story", "fixed_squirrel_v1", "fixed_story_playing", "Давай вот эту"),
    ("story", "stories", "fixed_story_menu", "Включай"),
])
async def test_davai_executes_proposed_activity_in_same_turn(tmp_path, kind, target, expected_mode, consent_word):
    h = await _full_dialogue(tmp_path)
    try:
        model(h, proposal(kind, target, "Хочешь попробовать?"))
        await h.send("SpeechReceived", text="Мне скучно")
        assert h.state.active_audio_id == "INITIATIVE_OFFER"
        await h.terminal()
        assert h.state.pending_initiative is not None and h.state.pending_initiative.ready

        res = await h.send("SpeechReceived", text=consent_word)
        assert h.state.mode == expected_mode
        assert h.state.pending_initiative is None
        if expected_mode == "game_active":
            assert h.state.active_game_id == target and h.state.game_return_mode == "bear_dialogue"
        elif expected_mode == "fixed_story_playing":
            assert h.state.active_story_id == target and h.state.activity_return_mode == "bear_dialogue"
        else:
            assert h.state.activity_return_mode == "bear_dialogue"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_menu_navigation_and_direct_launches_never_drop_into_dialogue(tmp_path):
    h = await _full_dialogue(tmp_path)
    try:
        # Reset session into root_menu cleanly.
        await h.send("HandsetPlaced")
        await h.send("HandsetLifted")
        await h.key(6)  # skip onboarding to root_menu
        await h.terminal()  # SECTION_ROOT or greeting -> ready
        if h.state.mode != "root_menu":
            h.state.mode = "root_menu"
            h.state.active_audio_id = h.state.playback_lease = None

        # Direct story launch from root_menu + voice pause/resume/stop -> stays out of bear_dialogue!
        res = await h.send("SpeechReceived", text="Включи Айболита")
        assert h.state.mode == "fixed_story_playing" and h.state.active_story_id == "fixed_aibolit_v1"
        old_lease = h.state.playback_lease
        assert h.state.activity_return_mode is None

        await h.send("SpeechReceived", text="Стоп")
        assert h.state.mode != "bear_dialogue"
        # Stale lease from stopped story cannot complete on new screen.
        stale = await h.app.receive_async(Event("AudioCompleted", h.sid, h.sequence + 50, h.clock, "test",
            {"response_id": "fixed_aibolit_v1", "playback_lease": old_lease}))
        assert stale["reason"] != "fixed_story_finished"

        # Finish choice wave -> fixed_story_menu -> launch game directly -> exit stays in menu.
        h.state.mode = "root_menu"
        h.state.active_audio_id = h.state.playback_lease = None
        await h.send("SpeechReceived", text="Покажи игры")
        assert h.state.mode == "game_menu"
        assert any(e.get("type") == "audio_stop" for e in res["outputs"])
        await h.send("SpeechReceived", text="Включи викторинку")
        assert h.state.mode == "game_active" and h.state.active_game_id == "quiz"
        assert h.state.game_return_mode != "bear_dialogue"
        await h.send("SpeechReceived", text="Назад")
        assert h.state.mode in {"game_menu", "root_menu"}
        assert h.state.mode != "bear_dialogue"
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_contrast_switch_and_cancel_clear_before_bare_davai(tmp_path):
    h = await _full_dialogue(tmp_path)
    try:
        assert named_game_candidate("Не квиз, а слова") == "word_game"
        res_game = await h.send("SpeechReceived", text="Не квиз, а слова")
        assert h.state.mode == "game_active" and h.state.active_game_id == "word_game"
        assert res_game["reason"] == "game_started"
        await h.send("SpeechReceived", text="Назад")
        assert h.state.mode == "bear_dialogue"

        # Propose a game, decline it, and verify bare "Давай" after cancellation does NOT launch.
        model(h, proposal("game", "quiz", "Хочешь викторину?"), "<say>Хорошо, не будем играть.</say>", "<say>О чём поговорим?</say>")
        await h.send("SpeechReceived", text="Мне скучно")
        await h.terminal()
        assert h.state.pending_initiative is not None and h.state.pending_initiative.ready
        await h.send("SpeechReceived", text="Не хочу")
        assert h.state.pending_initiative is None
        await h.send("SpeechReceived", text="Давай")
        assert h.state.mode == "bear_dialogue" and h.state.active_game_id is None

        # Explicit "вместо" / "передумал" self-correction picks the new target cleanly,
        # while hesitant "может, вместо..." or plain "передумал играть" stays blocked.
        from app.foundation.activity_requests import catalogue_request_candidate
        from app.foundation.game_engine import IMMERSIVE_GAME_SPECS
        from app.foundation.menu_content import catalogue_choice
        assert named_story_candidate("Давай вместо игр включим сказку про белочку", h.app._bounded_dialogue_context(h.sid)) == "fixed_squirrel_v1"
        assert named_game_candidate("Хочу вместо квиза поиграть в слова") == "word_game"
        assert named_game_candidate("Я передумал хочу квиз") == "quiz"
        assert catalogue_request_candidate("Давай вместо сказок откроем игры", h.app._bounded_dialogue_context(h.sid)) == "games"
        assert named_game_candidate("Может, вместо квиза?") is None
        assert named_game_candidate("Я передумал играть в квиз") is None

        # catalogue_choice itself (used by Application fallback verification) must resolve
        # plural request verbs and explicit self-correction/contrast while keeping guards intact.
        stories = h.app.canonical_runtime.stories
        assert catalogue_choice("Давай включим сказку про белочку", "fixed_story_menu", "6-7", stories=stories) == "fixed_squirrel_v1"
        assert catalogue_choice("Давай вместо игр включим сказку про белочку", "fixed_story_menu", "6-7", stories=stories) == "fixed_squirrel_v1"
        assert catalogue_choice("Не белочку, а Айболита", "fixed_story_menu", "6-7", stories=stories) == "fixed_aibolit_v1"
        assert catalogue_choice("Я передумал, включи квиз", "game_menu", "6-7", game_specs=IMMERSIVE_GAME_SPECS) == "quiz"
        assert catalogue_choice("Может, вместо квиза?", "game_menu", "6-7", game_specs=IMMERSIVE_GAME_SPECS) is None
        assert catalogue_choice("Я передумал играть в квиз", "game_menu", "6-7", game_specs=IMMERSIVE_GAME_SPECS) is None
        assert catalogue_choice("Мне понравилась сказка про белочку", "fixed_story_menu", "6-7", stories=stories) is None

        # Full Application end-to-end dialogue transition for "Давай вместо игр включим сказку про белочку"
        res_story = await h.send("SpeechReceived", text="Давай вместо игр включим сказку про белочку")
        assert h.state.mode == "fixed_story_playing" and h.state.active_story_id == "fixed_squirrel_v1", res_story
    finally:
        await h.close()
