"""Synthetic HID and PCM through the stand. ASR and the model are in-memory fixtures."""
import asyncio

import pytest

from app.foundation.game_content import build_deck
from app.foundation.game_engine import current_challenge
from app.foundation.s2s import AudioChunk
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
        if game == "quiz":
            # Exercise a numeric question from the mixed deck through the real menu.
            h.state.game_entry_seed = next(seed for seed in range(4096)
                if build_deck("quiz", h.state.age_band, seed=seed)[0].id == "quiz-4-5-24")

        # Prewarming can synthesize text that never reaches the handset. Mark
        # each synthetic segment and collect only PCM consumed by the player.
        delivered = []
        markers = {}
        synthesize = h.app.bounded_s2s.tts.synthesize
        play = h.stand.playback.play_stream

        async def marked(text, token, cancelled):
            await synthesize(text, token, cancelled)
            sample = (len(markers) + 1) / 64
            markers[sample] = text
            return AudioChunk((sample, -sample), 24000, token)

        recording = None
        if game in {"free_lights", "repeat_pattern"}:
            phrase = "PHRASE_037" if game == "free_lights" else "PHRASE_040"
            recording = await h.app._to_24k_chunk(h.app._load_game_asset(phrase, 0), 0, lambda: True)

        async def observe(chunks, **kwargs):
            async def consume():
                async for part in chunks:
                    if recording and part.samples == recording.samples:
                        delivered.append(phrase)
                    else:
                        delivered.append(markers[part.samples[0]])
                    yield part
            return await play(consume(), **kwargs)

        if game:
            monkeypatch.setattr(h.app.bounded_s2s.tts, "synthesize", marked)
            monkeypatch.setattr(h.stand.playback, "play_stream", observe)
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
        previous = set(h.stand._response_audio_tasks)
        await h.done()
        assert h.state.active_audio_id == "GAME_PROMPT"
        # Completion itself may stop the stream during final cleanup.
        finished, pending = await asyncio.wait(h.stand._response_audio_tasks - previous, timeout=5)
        assert not pending
        for task in finished:
            if not task.cancelled():
                task.result()
        assert h.state.substate == "game_prompt_finished", delivered
        if game == "quiz":
            question = current_challenge(h.state.game_engine_state)
            assert question.id == "quiz-4-5-24"
            assert delivered == [
                "Нажимай нужный цвет или цифру. А если захочешь выйти, удерживай стрелочку, пока не загорятся все кнопки.",
                question.prompt,
            ]
        else:
            assert delivered == [phrase, "А если захочешь выйти, удерживай стрелочку, пока не загорятся все кнопки."]
        # The non-streaming warmup must not generate a different set of rules
        # or duplicate a recording already approved in the voice manifest.
        assert spoken == [text for text in delivered if not text.startswith("PHRASE_")]
        assert len(requests) == int(first_turn != "Хочу поиграть")
        await tap(7, duration=1.8)
        assert h.state.mode == "bear_dialogue" and h.state.active_audio_id == "DIALOGUE_RETURN"
        assert spoken[-1].startswith("Вернулись к разговору.")
        await h.done()
        await advance(1.)
        await pcm(h, "Давай", .99)
        assert h.state.mode == "bear_dialogue" and not h.state.active_game_id
        assert starts == [game]
