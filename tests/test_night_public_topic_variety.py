"""Finite public speech, actual ASR/native-owner transport; no child data or models."""
import asyncio
import json
from collections import Counter

import pytest

from app.foundation import public_chat_topics as topics
from app.foundation.canonical_contract import CanonicalState
from app.foundation.canonical_services import classify_intent
from app.foundation.clinic_content import ChatInvitations, FREE_CHAT_INTROS, declared_topic_intro
from app.foundation.owned_speech import _PUBLIC_DIALOGUE_INTROS
from app.foundation.validation import AsyncResponseValidator
from app.foundation.voice_controls import navigation_intent, opening_subject, resumed_public_chat_reply
from test_opening_subject_boundaries import drain, prepare, stored
from test_owned_menu_native_stream import close, setup
from test_public_chat_continuity import pcm
from test_public_dialogue_intro_stream import validation_calls


CASES = (
    ('пингвин', 'о пингвинах'), ('яблоко', 'про яблоко'), ('радуга', 'про радугу'),
    ('космос', 'про космос'), ('машинки', 'про машинки'), ('дракон', 'про драконов'),
    ('рисование', 'про рисование'), ('лампа', 'про лампу'), ('сквиш', 'про сквиш'),
    ('Майнкрафт', 'про игру Майнкрафт'), ('Леди Баг и Супер-Кот', 'про Леди Баг и Супер-Кота'),
    ('сикс-севен', 'про мем six-seven'), ('моггать', 'про моггать'),
)


@pytest.mark.asyncio
async def test_whole_finite_catalogue_stays_bounded_safe_and_not_navigation():
    validator = AsyncResponseValidator()
    exact = topics._OPENING_LINES
    assert len(exact) == 384 and set(topics._TOPIC_OPENINGS) == set(exact)
    assert len({line for pool in topics._TOPIC_OPENINGS.values() for line in pool}) == 384 * 4
    assert set(exact.values()) <= topics.PUBLIC_TOPIC_INTROS <= FREE_CHAT_INTROS <= _PUBLIC_DIALOGUE_INTROS
    for label, old in exact.items():
        variants = topics.topic_opening_variants(label)
        assert topics.spoken_topic_opening(label) == old
        assert len(variants) == 4 and len(set(variants)) == 4
        # First slot retains established wording except the long English game
        # title and the singular attention/interjection ambiguity «блин».
        if label not in {'Cut the Rope', 'блин'}:
            assert variants[0] == old
        for line in variants:
            assert line in _PUBLIC_DIALOGUE_INTROS and line in topics.PUBLIC_TOPIC_INTROS
            assert line.endswith('?') and line.count('?') == 1 and len(line.split()) <= 8
            assert ' или ' not in line.casefold() and 'ого' not in line.casefold().split()
            assert line.startswith('Блины.') if label == 'блин' else line.casefold().startswith(label.casefold())
            assert opening_subject(line) is None
            assert navigation_intent(line, mode='menu_ready') is None
            assert classify_intent(line, mode='menu_ready') != 'help_request'
            assert (await validator.validate_trusted(line)).allowed, (label, line)
    assert not topics.topic_opening_variants('СинтетикЧужой 000000')
    assert topics.spoken_topic_opening('СинтетикЧужой 000000') is None
    # New copy is genuinely category-grounded, not three other questions
    # copied for every noun. Keep both representative how/where and use.
    assert len({topics._topic_questions(label) for label in exact}) >= 20
    assert 'животные' in topics.topic_opening_variants('пингвин')[1]
    assert 'растёт' in topics.topic_opening_variants('яблоко')[1]
    assert 'мультфильме' in topics.topic_opening_variants('Леди Баг')[2]
    assert 'космосе' in topics.topic_opening_variants('ракета')[2]
    assert 'моггать' in topics.topic_opening_variants('моггать')[0].casefold()


@pytest.mark.parametrize('age', [2, 4, 7])
@pytest.mark.parametrize('label,phrase', CASES)
def test_phone_slot_bag_spans_visits_without_topics_or_identity_history(age, label, phrase):
    phone = ChatInvitations()
    request = 'Поговорим ' + phrase
    assert opening_subject(request) == label
    expected = topics.topic_opening_variants(label)
    assert declared_topic_intro(request) == topics.spoken_topic_opening(label)
    lines = []
    for i in range(60):
        state = CanonicalState('synthetic', age_years=age)
        line = phone.select(state, request)
        assert line in expected and (not lines or line != lines[-1])
        lines.append(line)
        before = phone._topic_last, phone._topic_remaining
        assert phone.select(state, 'Поговорим про мой номер телефона 000000') == 'Личное можно не рассказывать. О чём ещё поговорим?'
        assert phone.select(state, 'Поговорим про нуркадуль') == 'Расскажешь, что это такое?'
        assert (phone._topic_last, phone._topic_remaining) == before
    assert Counter(lines) == dict.fromkeys(expected, 15)
    assert phone._recent == phone._last == {}
    assert isinstance(phone._topic_last, int) and all(isinstance(i, int) for i in phone._topic_remaining)


@pytest.mark.parametrize('label', ['пингвин', 'кот', 'радуга', 'космос'])
def test_exact_old_and_new_prompt_tokens_cannot_be_native_seam_echo(label):
    for line in topics.topic_opening_variants(label):
        assert not resumed_public_chat_reply(line, line)
        assert not resumed_public_chat_reply(label, line)
        assert resumed_public_chat_reply('Самолёты', line)


@pytest.mark.asyncio
@pytest.mark.parametrize('label,phrase', CASES)
async def test_actual_native_verified_intro_bag_owns_first_pcm_terminal_and_no_cache(tmp_path, monkeypatch, label, phrase):
    h, requests = await prepare(tmp_path, monkeypatch, False)
    h, native, cache, sink = setup(h)
    native.release.set()
    trusted, semantic = validation_calls(h)
    lines = []
    try:
        for i in range(4):
            sink.finished.clear()
            sink.first.clear()
            sink.frames.clear()
            native.calls.clear()
            trusted.clear()
            before_cache = cache.snapshot()
            result = await pcm(h, 'Поговорим ' + phrase, .99)
            assert result['reason'] == 'voice_open_activity', (label, i, result['reason'])
            await asyncio.wait_for(sink.first.wait(), 2.)
            await asyncio.wait_for(sink.finished.wait(), 2.)
            assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'DIALOGUE_INTRO'
            line, = [entry[1] for entry in native.calls if isinstance(entry, tuple) and entry[0] == 'native']
            lines.append(line)
            assert line in topics.topic_opening_variants(label) and trusted == [line] and not semantic
            assert not requests and not sink.errors and sink.frames[0][1].samples == (.1, .2)
            assert all(owner.response_id == 'DIALOGUE_INTRO' for owner, _ in sink.frames)
            # Back legitimately caches the root menu. The public dialogue
            # intro itself must not read or populate that PCM cache.
            assert all(cache.snapshot()[field] == before_cache[field] for field in ('entries', 'hits'))
            assert stored(h)[1] == label and h.state.dialogue_memory.named_interest is None
            public = json.dumps(h.state.snapshot(), ensure_ascii=False)
            assert 'opening_subject' not in public and ('Поговорим '+phrase) not in public
            receipt = h.state.dialogue_memory.pending_spoken_prompt
            assert receipt.text == line and receipt.playback_id == sink.frames[0][0].playback_id
            await h.done()
            assert h.app.conversation_contexts['stand'].history[-1] == ('', line)
            assert h.app.conversation_contexts['stand'].turns == 0
            assert h.state.dialogue_memory.pending_spoken_prompt is None
            if i != 3:
                await h.key(7)
                await drain(h)
                h.harness.clock.advance(1.)
        assert set(lines) == set(topics.topic_opening_variants(label)), lines
    finally:
        await close(h, native, sink)


@pytest.mark.asyncio
@pytest.mark.parametrize('redirect', ['А что едят тигры?', 'Теперь поговорим про космос', 'Я люблю самолёты'])
async def test_actual_second_variant_redirect_removes_only_that_completed_intro(tmp_path, monkeypatch, redirect):
    from test_opening_subject import setup as model_setup, hear
    h, requests = await model_setup(monkeypatch, tmp_path)
    try:
        await hear(h, 'Давай поговорим о капибарах')
        await h.done()
        await h.key(7)
        if h.state.active_audio_id:
            await h.done()
        h.clock += 1
        await hear(h, 'Давай поговорим о капибарах')
        await h.done()
        line = h.app.conversation_contexts[h.state.session_id].history[-1][1]
        assert line in topics.topic_opening_variants('капибара')[1:]
        h.clock += 1
        assert await hear(h, redirect) == 'dialogue_turn'
        assert requests and 'капибар' not in json.dumps(requests, ensure_ascii=False).casefold()
        assert stored(h) is None
    finally:
        await h.close()
