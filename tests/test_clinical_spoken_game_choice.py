"""Synthetic HID and PCM through the stand. ASR and the model are in-memory fixtures."""
import pytest

from app.foundation.game_engine import current_challenge
from test_conversation_catalogue_gateway import track_bound_requests
from test_dialogue_initiatives import wire as proposal
from test_dialogue_json_contract import wire
from test_dialogue_json_lifecycle import install
from test_pickup_owner_page_two import phone
from test_public_chat_continuity import pcm

pytestmark = pytest.mark.asyncio


@pytest.mark.parametrize("first_turn,reply,game", [
    ("Хочу поиграть", "Живой свет", "free_lights"),
    ("Хочу поиграть", "Игра со светом", "free_lights"),
    ("Хочу поиграть", "Давай в игру со светом", "free_lights"),
    ("Хочу поиграть", "Повтори свет", "repeat_pattern"),
    ("Хочу поиграть", "Вопросы Мишки", "quiz"),
    ("Хочу поиграть", "Да", None),
    ("Мне нравятся огоньки", "Давай", "free_lights"),
    ("Мне нравятся огоньки", "Да, но лучше про облака", None),
    (None, "Да", None),
])
async def test_current_spoken_game_choice(tmp_path, monkeypatch, first_turn, reply, game):
    def model(payload):
        text = payload["messages"][-1]["content"]
        if text == "Мне нравятся огоньки":
            return proposal("Хочешь поиграть в Живой свет?", kind="game", target="free_lights")
        if "облака" in text:
            return '{"type":"say","text":"Облака похожи на вату."}'
        return '{"type":"say","text":"Я тебя слушаю."}'

    requests = wire(monkeypatch, model)
    async with phone(tmp_path) as (h, tap, edge, advance, _):
        install(h)
        classifications = track_bound_requests(h)
        spoken = h.app.bounded_s2s.tts.texts
        starts = []
        start = h.app.canonical_runtime._start_game

        def observe_start(*args, **kwargs):
            decision = start(*args, **kwargs)
            starts.extend(e["game_id"] for e in decision["effects"] if e["type"] == "game_started")
            return decision

        monkeypatch.setattr(h.app.canonical_runtime, "_start_game", observe_start)
        await edge(0, False)
        await h.done()
        await tap(6)
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == "DIALOGUE_INTRO"
        await h.done()
        await advance(1.)
        spoken.clear()
        if first_turn:
            await pcm(h, first_turn, .99)
            if first_turn == "Хочу поиграть":
                assert not requests and classifications == [(first_turn, "open_catalog", "games")]
                assert h.state.mode == "game_menu" and h.state.active_audio_id == "MENU_GAME"
                assert "Один — Живой свет." in " ".join(spoken)
                await h.done()
                assert h.state.active_audio_id == "PHRASE_009"  # Repeat menu?
                await h.done()
                assert h.state.scene_menu_phase == "repeat_listen"
            else:
                assert len(requests) == 1 and h.state.active_audio_id == "INITIATIVE_OFFER"
                assert spoken[0].startswith("Хочешь поиграть в Живой свет?")
                await h.done()
            await advance(1.)
        assert not starts and not h.state.active_game_id
        spoken.clear()
        result = await pcm(h, reply, .99)
        if game is None:
            assert not starts and not h.state.active_game_id and not h.state.pending_initiative
            if first_turn == "Хочу поиграть":
                assert h.state.active_audio_id == "MENU_GAME" and result["reason"] == "scene_menu_repeat_yes"
            else:
                assert h.state.mode == "bear_dialogue"
                assert spoken == (["Облака похожи на вату."] if first_turn else ["Я тебя слушаю."])
            return

        assert result["reason"] == "game_started" and starts == [game]
        assert h.state.active_game_id == game and h.state.game_return_mode == "bear_dialogue"
        assert h.state.pending_game_offer is None and h.state.pending_initiative is None
        assert h.state.active_audio_id == "PHRASE_020"
        await h.done()
        assert h.state.active_audio_id == "GAME_PROMPT"
        await h.done()
        if game == "quiz":
            assert current_challenge(h.state.game_engine_state).prompt in spoken
        else:
            instruction = ("Нажимай кнопки и смотри, как расходится свет." if game == "free_lights"
                           else "Посмотри на огоньки. Потом повтори их порядок.")
            assert instruction in spoken
        assert len(requests) == int(first_turn != "Хочу поиграть")
        await tap(7, duration=1.8)
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == "DIALOGUE_RETURN"
        assert spoken[-1].startswith("Вернулись к разговору.")
        await h.done()
        await advance(1.)
        await pcm(h, "Давай", .99)
        assert h.state.mode == "bear_dialogue" and not h.state.active_game_id
        assert starts == [game]
