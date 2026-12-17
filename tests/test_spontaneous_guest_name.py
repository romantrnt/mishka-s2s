"""Real owned phone PCM path; recognizer reports a scripted, synthetic transcript."""
import asyncio
import json

import pytest

from app.foundation.s2s import STTResult
from test_guest_self_introduction import PHASES, check_state, name_capture, utter
from test_name_hint_capture_continuity import frames
from test_name_initial_quiet import bind, cursor, drain

pytestmark = pytest.mark.asyncio


SPONTANEOUS = (
    ("Ой, а я вот и с садика пришёл, я вот играю в Майнкрафт, меня зовут Лёша, я и сижу, и вот как вот так сижу.", "Лёша"),
    ("Ой а я вот и с садика пришел я вот играю в майнкрафт меня зовут лёша я и сижу и вот как вот так сижу", "Лёша"),
    ("Я пришла из школы, а я вот рисую роботов, мне пять лет, а меня зовут Самира.", "Самира"),
    ("Я вот вернулся из садика я играю в шахматы меня зовут Андрюша мне шесть с половиной", "Андрюша"),
    ("Я пришёл из садика, а моя сестра играет в Майнкрафт, её зовут Лёша.", None),
    ("Я пришёл из садика, я играю в Майнкрафт, меня зовут Лёша или Саша.", None),
    ("Я пришёл из садика, я играю в Майнкрафт, меня зовут Лёша, меня зовут Саша.", None),
    ("Я пришёл из садика, я играю в Майнкрафт, меня зовут Лёша, нет, точнее меня зовут Лев.", "Лев"),
    ("Меня зовут Лёша, нет, точнее меня зовут Лев.", "Лев"),
    ("Я пришёл из садика и мама сказала меня зовут Лёша.", None),
    ("Я пришёл из садика я читаю историю меня зовут Лёша.", None),
    ("Я пришёл из садика я играю в игру меня зовут Лёша.", None),
    ("Я пришёл из садика я играю в Майнкрафт меня зовут Лёша это имя моего персонажа.", None),
    ("Позови взрослого, меня зовут Андрюша.", "!help"),
    ("Я пришёл из садика, я играю в Майнкрафт, меня зовут Лёша, мне трудно дышать.", "!urgent"),
    ("Я пришёл из садика я играю в Майнкрафт меня зовут Лёша я назвал так персонажа.", None),
    ("Мама пришла из школы, я вот рисую, меня зовут Луарин.", None),
    ("Я пришла из школы, я вот рисую, меня зовут Луарин Петров.", None),
    ("Я пришёл из садика, я рисую, меня зовут Луарин.", "Луарин"),
    ("Я пришёл сюда с мамой. Меня зовут Андрюша. Мне шесть.", "Андрюша"),
    ("Андрюша меня зовут", "Андрюша"),
    ("Я пришёл из садика, я рисую надпись меня зовут Лёша", None),
    ("Я пришёл из садика, я рисую плакат меня зовут Лёша", None),
    ("Я пришёл из садика, я рисую на бумаге слова меня зовут Лёша", None),
    ("Я пришёл из садика я рисую надпись на картоне меня зовут Лёша", None),
    ("Я пришёл из садика, я рисую надпись на картоне, а меня зовут Лёша", None),
    ("Я пришёл из садика, я рисую надпись на картоне. А меня зовут Лёша.", "?Лёша"),
    ("Я пришёл из садика, я рисую надпись. А меня зовут Лёша.", None),
    ("Я пришёл из садика, я рисую надпись «меня зовут Лёша».", None),
    ("Я пришёл из садика, я играю за папу меня зовут Саша", None),
    ("Я пришёл из садика, я играю за папу. А меня зовут Саша.", "?Саша"),
    ("Я пришёл из садика, я играю в Майнкрафт за папу меня зовут Саша", None),
    ("Я пришёл из садика, я играю в Роблокс под ником меня зовут Саша", None),
    ("Я пришёл из садика, я играю в принцессу меня зовут Саша", None),
    ("Я пришёл из садика, я играю в медсестру меня зовут Саша", None),
    ("Я пришёл из садика, я играю в игру танец звёзд меня зовут Саша", None),
    ("Я пришёл из садика, я играю в игру танец звёзд. А меня зовут Саша.", "?Саша"),
    ("Я пришёл из садика, я играю в Майнкрафт с папой, меня зовут Андрюша", "Андрюша"),
    ("Я пришёл из садика, я играю в Майнкрафт, как меня зовут, Лёша?", None),
    ("Я пришёл из садика, я играю в Майнкрафт, меня зовут Лёша?", "?Лёша"),
    ("Я пришёл из садика, я играю в Майнкрафт, меня зовут Лёша!", "Лёша"),
    ("Я пришёл из садика, я играю в Майнкрафт, меня зовут, кажется, Лёша", "?Лёша"),
)


async def post_aec_reply(h, stand, transcript, *, confidence=.94):
    calls=[]
    cursor(h, stand)

    class Recognizer:
        async def transcribe(self, audio, cancelled):
            calls.append(len(audio.samples))
            return STTResult(transcript, confidence, 0.)

    h.app.s2s_audio.recognizer = Recognizer()
    # VAD windows stay well below the 64-frame transport queue. More than two
    # seconds speech for full multi-clause answers, not a forged result event.
    for _ in range(5 if len(transcript)>55 else 1):
        await frames(stand, .125, 16)
    await frames(stand, 0., 20)
    await drain(h)
    cursor(h, stand)
    assert len(calls)==1
    assert calls[0]>=(80 if len(transcript)>55 else 16)*512


@pytest.mark.parametrize('phase', PHASES)
@pytest.mark.parametrize('transcript,name', SPONTANEOUS, ids=[f'case-{i:02}' for i in range(len(SPONTANEOUS))])
async def test_slot_keeps_literal_name_or_declines(phase, transcript, name):
    async with name_capture(hint=phase=='hint') as (h, stand, _):
        assert h.app.settings.venue_context=='clinical'
        bind(h, stand)
        if phase=='idle':
            await h.complete()
        await post_aec_reply(h, stand, transcript)
        check_state(h,name)
        assert h.state.reported_age is None
        assert h.state.profile_ref is None and h.state.identity_request_id is None


async def test_uncertain_new_context_cannot_upgrade_asr_or_set_age():
    async with name_capture(hint=False) as (h,stand,_):
        bind(h,stand); await h.complete()
        await post_aec_reply(h,stand,SPONTANEOUS[0][0],confidence=.58)
        assert h.state.display_name is None and h.state.age_years is None
        assert h.state.reported_age is None and h.state.profile_ref is None
        assert not h.state.dialogue_memory.bounded_turns


async def test_committed_name_leaves_active_age_prompt_and_clears_on_hangup():
    async with name_capture(hint=False) as (h,stand,_):
        bind(h,stand); await h.complete()
        await post_aec_reply(h,stand,SPONTANEOUS[3][0])
        check_state(h,'Андрюша')
        assert h.state.reported_age is None
        await h.complete()
        await utter(h,stand,[],'Мне четыре',.94)
        assert h.state.age_years==4 and h.state.reported_age==4
        await h.send('HandsetPlaced')
        at_hangup=len(h.render.texts)
        closed=h.app.canonical_runtime.sessions.get(h.sid)
        assert closed is None or (closed.display_name is None and not closed.dialogue_memory.bounded_turns)
        await h.name(hint=False)
        assert 'Андрюша' not in json.dumps(h.state.snapshot(),ensure_ascii=False)
        assert not h.state.dialogue_memory.bounded_turns
        assert not any('Андрюша' in prompt for prompt in h.render.texts[at_hangup:])


@pytest.mark.parametrize('resists_cancel', [False, True])
async def test_late_recognizer_cannot_name_new_visit_after_hangup(resists_cancel):
    async with name_capture(hint=False) as (h,stand,_):
        bind(h,stand); await h.complete(); cursor(h,stand)
        entered=asyncio.Event()
        release=asyncio.Event()
        cancelled=asyncio.Event()

        class Recognizer:
            async def transcribe(self,audio,is_cancelled):
                entered.set()
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    cancelled.set()
                    if not resists_cancel:
                        raise
                return STTResult(SPONTANEOUS[0][0],.94,0.)

        h.app.s2s_audio.recognizer=Recognizer()
        await frames(stand,.125,16)
        tail=asyncio.create_task(frames(stand,0.,20))
        try:
            await asyncio.wait_for(entered.wait(),1)
            await h.send('HandsetPlaced')
            release.set()
            await tail
            assert cancelled.is_set()
            assert h.app.canonical_runtime.sessions.get(h.sid) is None
            at_hangup=len(h.render.texts)
            await h.name(hint=False)
            assert not any('Лёша' in prompt for prompt in h.render.texts[at_hangup:])
            assert 'Лёша' not in json.dumps(h.state.snapshot(),ensure_ascii=False)
            assert h.state.display_name is None and h.state.pending_name is None
            assert not h.state.dialogue_memory.bounded_turns
        finally:
            release.set()
            await asyncio.gather(tail,return_exceptions=True)


async def test_recognized_long_name_at_intermediate_confidence_still_needs_confirmation():
    async with name_capture(hint=False) as (h,stand,_):
        bind(h,stand)
        await h.complete()
        await post_aec_reply(h,stand,SPONTANEOUS[0][0],confidence=.70)
        check_state(h,'?Лёша')
        await h.complete()
        await utter(h,stand,[],'Да',.94)
        check_state(h,'Лёша')
        assert h.state.reported_age is None and h.state.profile_ref is None

@pytest.mark.parametrize("confirmation, expected", [("Да", "Лёша"), ("Нет", None)])
async def test_contextual_question_mark_is_only_a_clarification(confirmation, expected):
    text = "Я пришёл из садика, я играю в Майнкрафт, меня зовут Лёша?"
    async with name_capture(hint=False) as (h, stand, _):
        bind(h, stand)
        await h.complete()
        await post_aec_reply(h, stand, text)
        check_state(h, "?Лёша")
        await h.complete()
        await utter(h, stand, [], confirmation, .94)
        if expected:
            check_state(h, expected)
        else:
            assert not h.state.display_name and not h.state.pending_name
            assert not h.state.dialogue_memory.bounded_turns
        assert h.state.reported_age is None and h.state.profile_ref is None

AMBIGUOUS_TRANSCRIPTS = [
    "Я пришёл из садика, я рисую надпись на картоне. А меня зовут Лёша.",
    "Я пришёл из садика, я играю в игру танец звёзд. А меня зовут Лёша.",
    "Я пришёл из садика, я играю за папу. А меня зовут Лёша.",
]


@pytest.mark.parametrize("text", AMBIGUOUS_TRANSCRIPTS, ids=["label", "game-title", "role"])
@pytest.mark.parametrize("same_asr_source, reply", [
    ("actual_name", "Да"),
    ("detached_label_or_character", "Нет"),
])
async def test_indistinguishable_source_needs_a_new_owned_confirmation(text, same_asr_source, reply):
    # The two mental sources intentionally have the same entire ASR string.
    # Only the fresh follow-up is evidence from the synthetic device.
    async with name_capture(hint=False) as (h,stand,_):
        bind(h,stand)
        await h.complete()
        await post_aec_reply(h,stand,text,confidence=.94)
        check_state(h,"?Лёша")
        assert h.state.reported_age is None and h.state.profile_ref is None
        await h.complete()
        await utter(h,stand,[],reply,.94)
        if same_asr_source=="actual_name":
            check_state(h,"Лёша")
        else:
            assert h.state.display_name is None and h.state.pending_name is None
            assert not h.state.dialogue_memory.bounded_turns
        assert h.state.reported_age is None and h.state.profile_ref is None
