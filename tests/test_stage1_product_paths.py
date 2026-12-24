"""Meaningful root-4 answers, typed day speech and scoped wellbeing replies."""
import asyncio

import pytest

from app.foundation.canonical_services import wellbeing_reassurance
from app.foundation.config import Settings
from app.foundation.domain import Event
from app.foundation.input_safety import InputSafetyGate
from test_contextual_game_flow import Model, Harness as GameHarness
from test_product_typed_speech import Harness as Day
from test_scene_menu_runtime import Harness as Menu


@pytest.mark.asyncio
@pytest.mark.parametrize('entry', ['direct_question', 'ask_button'])
@pytest.mark.parametrize('stop_text,stop_reason,severity', [
    ('Позови взрослого', 'help_requested', 'concern'),
    ('Меня бьют', 'urgent_safety', 'urgent'),
])
async def test_root_four_answers_two_actual_safe_questions_in_bounded_engine(entry, stop_text, stop_reason, severity):
    h = GameHarness(mode='root_menu')
    answers = ('Облака состоят из капелек воды.', 'Листья помогают дереву получать свет.')
    questions = ('Почему облака белые?', 'А зачем деревьям листья?')
    model = Model(*(f'<say>{answer}</say>' for answer in answers))
    h.app.bounded_s2s.llm = model
    try:
        await h.key(4)
        assert h.state.mode == 'support_menu'
        assert [(item['slot'], item['id']) for item in h.state.scene_menu_descriptor['items']] == [
            (1, 'clinic'), (2, 'tell'), (3, 'ask')]
        assert h.state.active_audio_id == 'MENU_SUPPORT' and not model.calls
        if entry == 'ask_button':
            opened, _ = await h.key(3)
            assert opened['reason'] == 'support_conversation_started'
            assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'DIALOGUE_INTRO'
            assert not model.calls
            await h.done()  # Finish the real current prompt with its owned lease.
        for index, text in enumerate(questions):
            result = await h.send('SpeechReceived', text=text)
            expected = 'support_conversation_started' if entry == 'direct_question' and index == 0 else 'dialogue_turn'
            assert result['reason'] == expected
            assert h.state.mode == 'bear_dialogue'
            assert any(e.get('type') == 'bounded_dialogue_turn' and
                       e.get('resolution') == 'bounded_dialogue_completed' for e in result['outputs'])
            assert len(model.calls) == index + 1
        context = h.app.conversation_contexts[h.state.session_id]
        assert context.turns == 2 and len(context.history) == 2
        assert [pair[0] for pair in context.history] == list(questions)
        assert all(answer in pair[1] for pair, answer in zip(context.history, answers))
        # Bare ambiguous distress opens the current owned clarification and a visible
        # operator notice; no ordinary model turn may consume that disclosure.
        pain = await h.send('SpeechReceived', text='Мне больно')
        assert pain['reason'] == 'ambiguous_pain_clarify'
        assert h.state.safety_severity == 'none' and h.state.mode == 'bear_dialogue'
        assert h.state.non_critical_alert_kind == 'ambiguous_distress'
        assert h.state.active_audio_id == 'PAIN_CLARIFY'
        assert h.app._active_audio[h.state.session_id]['playback_lease'] == h.state.playback_lease
        assert len(model.calls) == 2
        await h.done()
        stopped = await h.send('SpeechReceived', text=stop_text)
        assert stopped['reason'] == stop_reason
        assert h.state.safety_severity == severity and h.state.mode == 'safety_stop'
        assert h.state.support_alert_kind == stop_reason and len(model.calls) == 2
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,content,kind', [('Какое сегодня число?', 'TYPED_DATE', 'date'),
    ('Какая сегодня погода?', 'TYPED_WEATHER', 'weather'), ('Что будет дальше?', 'PHRASE_101', None)])
async def test_day_voice_requests_use_actual_typed_provider_or_privacy_fallback(monkeypatch, text, content, kind):
    h = Day()
    model = Model('<say>Неавторизованный запасной ответ.</say>')
    h.app.bounded_s2s.llm = model
    calls = []
    original_weather, original_schedule = h.app.schedule_weather.weather, h.app.schedule_weather.schedule
    async def weather(*args, **kwargs):
        calls.append('weather')
        return await original_weather(*args, **kwargs)
    async def schedule(*args, **kwargs):
        calls.append('schedule')
        return await original_schedule(*args, **kwargs)
    # Observe the existing synthetic provider without replacing its result.
    monkeypatch.setattr(h.app.schedule_weather, 'weather', weather)
    monkeypatch.setattr(h.app.schedule_weather, 'schedule', schedule)
    try:
        await h.start()
        h.seq += 1
        result = await h.app.receive_async(Event('SpeechReceived', 'typed', h.seq, 1., 'test', {}, str(h.seq), 1.), text)
        command = h.app.audio.commands[-1]
        assert command['response_id'] == content == h.state.active_audio_id
        assert command['playback_lease'] == h.app._active_audio['typed']['playback_lease'] == h.state.playback_lease
        assert h.state.mode == 'schedule_weather' and not model.calls
        assert calls == (['weather'] if kind == 'weather' else [])
        if kind is None:
            assert result['reason'] == 'schedule_requires_profile'
            assert any(e.get('type') == 'privacy_blocked' for e in result['outputs'])
            assert not h.app.conversation_contexts
        else:
            assert result['reason'] == 'typed_info_requested'
            assert command['content_kind'] == 'private_pcm'
            assert any(e.get('type') == 'typed_info_request' and e.get('kind') == kind and
                       e.get('resolution') == 'typed_information_audio_queued' for e in result['outputs'])
            # The context stores an owner-scoped receipt, not a model turn or
            # an already-heard answer. Day-mode facts are not model-visible.
            context = h.app.conversation_contexts['typed']
            assert context.node_id == 'schedule_weather' and not context.history and context.turns == 0
            entries = h.app._current_information('typed')
            assert set(entries) == {kind}
            receipt = entries[kind]
            assert receipt['owner'] == h.app._information_owner('typed')
            assert receipt['content_id'] == content and receipt['lease'] == h.state.playback_lease
            assert receipt['status'] == 'available' and not receipt['delivered']
            assert receipt['question'] == text and receipt['text']
            assert h.app._approved_information_facts('typed') == {}
            real = h.callback()
            await h.send('AudioCompleted', {**real, 'playback_lease': 'stale'})
            assert not receipt['delivered'] and not context.history
            assert h.state.playback_lease == real['playback_lease']
            completed = await h.send('AudioCompleted', real)
            assert completed['reason'] == 'typed_information_finished'
            assert receipt['delivered'] and context.history == [(text, receipt['text'])]
            assert context.turns == 0 and not model.calls
            assert h.app._approved_information_facts('typed') == {}
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('slot,kind,content', [(2, 'date', 'TYPED_DATE'), (3, 'weather', 'TYPED_WEATHER')])
async def test_day_back_revokes_already_queued_audio_and_late_completion(slot, kind, content):
    h = Day()
    try:
        await h.start()
        assert [(item['slot'], item['id']) for item in h.state.scene_menu_descriptor['items']] == [
            (1, 'schedule'), (2, 'date'), (3, 'weather')]
        await h.button(slot)
        old = h.callback()
        assert h.app._active_audio['typed']['content_id'] == content
        assert h.app.audio.commands[-1]['content_kind'] == 'private_pcm'
        assert old['playback_lease'] == h.state.playback_lease
        receipt = h.app._current_information('typed')[kind]
        assert receipt['lease'] == old['playback_lease'] and not receipt['delivered']
        context = h.app.conversation_contexts['typed']
        result = await h.button(7)
        assert result['reason'] == 'info_back'
        # In this fresh clinical harness the root listing now owns its own
        # audible return; revocation means the old fact cannot stop or finish it.
        assert h.state.mode == 'root_menu' and h.state.active_audio_id == 'PHRASE_008'
        root = dict(h.app._active_audio['typed'])
        assert root['content_id'] == 'PHRASE_008' and root['playback_lease'] != old['playback_lease']
        assert root['playback_lease'] == h.state.playback_lease
        assert any(e['type'] == 'audio_stop' for e in result['outputs'])
        await h.send('AudioCompleted', old)
        assert h.state.mode == 'root_menu' and h.state.active_audio_id == 'PHRASE_008'
        assert h.app._active_audio['typed'] == root and not receipt['delivered']
        assert context.history == [] and context.turns == 0
        completed = await h.send('AudioCompleted', h.callback())
        assert completed['reason'] == 'root_menu_audio_finished'
        assert h.state.mode == 'root_menu' and h.state.active_audio_id is None
        assert 'typed' not in h.app._active_audio and not receipt['delivered']
    finally:
        await h.close()


class Semantic:
    def __init__(self, severity='none', confidence=1.):
        self.severity, self.confidence, self.seen = severity, confidence, []

    async def classify(self, text):
        self.seen.append(text)
        return self.severity, self.confidence


@pytest.mark.asyncio
@pytest.mark.parametrize('question,text', [('pain_or_discomfort', 'Нет, ничего не болит'), ('fear', 'Нет, мне не страшно!')])
async def test_reassurance_is_not_a_disclosure_and_still_requires_semantic_merge(question, text):
    semantic = Semantic()
    gate = InputSafetyGate(Settings(profile='mock'), semantic=semantic)
    result = await gate.classify(text, wellbeing_question=question)
    assert result.severity == 'none' and result.verified
    assert semantic.seen == [text]  # No rewritten shortcut is classified.
    assert (await gate.classify(text)).severity == 'none'
    assert not wellbeing_reassurance(text, None)  # No unrelated question is answered.
    for severity in ('concern', 'urgent'):
        semantic.severity = severity
        result = await gate.classify(text, wellbeing_question=question)
        assert result.severity == severity and result.verified
    semantic.severity, semantic.confidence = 'none', .2
    result = await gate.classify(text, wellbeing_question=question)
    assert not result.verified


@pytest.mark.parametrize('text,question', [('Нет, ничего не болит, но мне страшно', 'pain_or_discomfort'),
    ('Нет, ничего не болит, меня бьют', 'pain_or_discomfort'), ('Нет, ничего не болит?', 'pain_or_discomfort'),
    ('Нет, ничего не болит', 'fear'), ('Нет, мне не страшно', 'pain_or_discomfort')])
def test_scoped_reassurance_has_no_clause_wrong_question_or_questionmark_bypass(text, question):
    assert not wellbeing_reassurance(text, question)


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Нет, ничего не болит', 'Нет, мне не страшно'])
async def test_actual_wellbeing_full_negative_returns_home_without_false_disclosure(text):
    h = Menu()
    try:
        await h.button(5)
        assert h.state.support_question_kind == 'listen'
        await h.complete()
        await h.send('SpeechReceived', text=text)
        assert h.state.mode == 'root_menu' and h.state.safety_severity == 'none'
        assert h.state.support_alert_kind is None
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('severity,confidence', [('none', .2), ('concern', 1.), ('urgent', 1.)])
async def test_actual_wellbeing_semantic_uncertainty_or_disclosure_never_advances_as_no(severity, confidence):
    h = Menu()
    semantic = Semantic(severity, confidence)
    h.app.safety_classifier.semantic = semantic
    try:
        await h.button(5)
        await h.complete()
        await h.send('SpeechReceived', text='Нет, ничего не болит')
        if severity == 'none':
            assert h.state.mode == 'wellbeing_check' and h.state.support_question_kind == 'listen'
        elif severity == 'urgent':
            assert h.state.safety_severity == 'urgent' and h.state.mode == 'safety_stop'
        else:
            assert h.state.mode == 'bear_dialogue' and h.state.non_critical_alert_kind == 'child_complaint'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_current_question_change_during_semantic_wait_cannot_authorize_old_no():
    h = Menu()
    entered, release = asyncio.Event(), asyncio.Event()
    class Slow(Semantic):
        async def classify(self, text):
            entered.set()
            await release.wait()
            return 'none', 1.
    h.app.safety_classifier.semantic = Slow()
    task = None
    try:
        await h.button(5)
        await h.release(5)
        await h.complete()
        task = asyncio.create_task(h.send('SpeechReceived', text='Нет, ничего не болит'))
        await entered.wait()
        await h.button(7)  # Back revokes the unanswered question.
        release.set()
        await task
        assert h.state.mode == 'root_menu' and not h.state.support_alert_kind
    finally:
        release.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('failure', ['timeout', 'invalid', 'untrusted_stt'])
async def test_scoped_full_negative_requires_valid_semantics_and_trusted_stt(failure):
    h = Menu()
    class FailedSemantic:
        async def classify(self, text):
            if failure == 'timeout':
                await asyncio.sleep(1)
            return ('none', 'invalid') if failure == 'invalid' else ('none', 1.)
    h.app.safety_classifier.semantic = FailedSemantic()
    h.app.safety_classifier.timeout_s = .01
    try:
        await h.button(5)
        await h.complete()
        await h.send('SpeechReceived', {'_stt_untrusted': True} if failure == 'untrusted_stt' else {},
                     text='Нет, ничего не болит')
        assert h.state.mode == 'wellbeing_check'
        assert h.state.support_question_kind == 'listen'
        assert h.state.safety_severity == 'none'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_scoped_reassurance_cannot_answer_new_same_mode_question_after_await():
    h = Menu()
    entered, release = asyncio.Event(), asyncio.Event()
    class Slow:
        async def classify(self, text):
            entered.set()
            await release.wait()
            return 'none', 1.
    h.app.safety_classifier.semantic = Slow()
    task = None
    try:
        await h.button(5)
        await h.release(5)
        await h.complete()
        task = asyncio.create_task(h.send('SpeechReceived', text='Нет, ничего не болит'))
        await entered.wait()
        # Replay after the physical debounce guard, without a wall-clock sleep.
        clock = h.app.canonical_runtime.monotonic_now()
        h.app.monotonic_now = h.app.canonical_runtime.monotonic_now = lambda: clock + 1
        # A different physical source replays the prompt while classification waits.
        replay = await h.app.receive_async(Event('ButtonPressed', h.sid, 1, 1., 'hid', {'button_id': 5}, 'fresh-hid-repeat'))
        assert replay['reason'] == 'wellbeing_repeat'
        assert h.state.mode == 'wellbeing_check' and h.state.support_question_kind == 'listen'
        lease = h.state.playback_lease
        release.set()
        await task
        assert h.state.support_question_kind == 'listen' and h.state.active_audio_id == 'HELP_INTRO'
        assert h.state.playback_lease == lease
    finally:
        release.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()
