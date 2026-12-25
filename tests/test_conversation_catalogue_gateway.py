"""Actual conversation controls and audio choices reach the verified catalogue."""
import asyncio
import pytest

from app.foundation.s2s import MockSpeechRecognizer
from app.foundation.activity_requests import ActivityRequestGate
from app.foundation.menu_content import STORY_TITLES, GAME_ALIASES
from test_contextual_game_flow import Harness
from test_game_audio_reminder_race import SPEECH, SILENCE
from test_game_audio_reminder_race import DelayedRecognizer
from app.foundation.s2s import ResponseTagParser
from app.foundation.domain import Event
from test_scene_menu_runtime import Render
from story_catalogue_fixtures import tiny_stories


def quick_public_audio(h):
    render = Render()
    h.app.bounded_s2s.tts = h.app.bounded_s2s.voice = render
    return render


def track_bound_requests(h):
    calls=[]
    class ApprovedRequests:
        async def classify(self,text,action,target):
            calls.append((text,action,target[0]))
            return True
    h.app.bounded_s2s.activity_request_gate=ActivityRequestGate(ApprovedRequests())
    return calls


def owned_pause_checkpoint(h,offset_ms=1000):
    """Synthetic playback port reports progress only for its exact current lease."""
    lease=dict(h.app._active_audio[h.state.session_id])
    assert lease['content_id']==h.state.active_story_id
    def pause():
        assert h.app._active_audio[h.state.session_id]==lease
        return {'story_id':lease['content_id'],'offset_ms':offset_ms}
    h.app.audio.pause=pause
    return lease


@pytest.mark.asyncio
@pytest.mark.parametrize('text', ['Айболита или Телефон', 'Хочу Красную Шапочку'])
async def test_ready_unknown_or_ambiguous_story_choice_gets_one_short_owned_clarification(text):
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        await h.key(2)
        await h.done()
        await h.done()
        await h.send('SpeechReceived', text='Нет')
        assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
        descriptor = dict(h.state.scene_menu_descriptor)
        generation = h.state.scene_menu_generation
        result = await h.send('SpeechReceived', text=text)
        assert result['reason'] == 'scene_menu_choice_clarification'
        assert h.state.active_audio_id == 'CATALOGUE_CLARIFY'
        assert h.state.mode == 'fixed_story_menu' and h.state.scene_menu_descriptor == descriptor
        assert h.state.scene_menu_generation == generation and not h.model.calls
        lease = dict(h.app._active_audio[h.state.session_id])
        await h.send('SpeechReceived', text=text)
        assert h.app._active_audio[h.state.session_id] == lease
        if text == 'Хочу Красную Шапочку':
            h.app.s2s_audio.recognizer = MockSpeechRecognizer('Хочу Телефон', .99)
            h.seq += 1
            await h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq)
        else:
            await h.send('SpeechReceived', text='Хочу Телефон')
        assert h.state.active_story_id == 'fixed_neznayka_v1'
        await h.send('AudioCompleted', {**lease, 'response_id':'CATALOGUE_CLARIFY'})
        assert h.state.active_story_id == 'fixed_neznayka_v1' and h.state.active_audio_id == 'fixed_neznayka_v1'
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_ambiguous_choice_during_first_catalogue_is_not_consent_to_repeat_whole_menu():
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        await h.key(2)
        assert h.state.scene_menu_phase == 'narrating'
        assert h.state.active_audio_id == 'MENU_FIXED_STORY'
        result = await h.send('SpeechReceived', text='Хочу Айболита или Телефон')
        assert result['reason'] == 'scene_menu_choice_clarification'
        assert h.state.active_audio_id == 'CATALOGUE_CLARIFY' and h.state.scene_menu_phase == 'ready'
        old = dict(h.app._active_audio[h.state.session_id])
        await h.key(7)
        current = dict(h.app._active_audio[h.state.session_id])
        await h.send('AudioCompleted', {**old,'response_id':'CATALOGUE_CLARIFY'})
        assert h.state.mode == 'root_menu' and h.state.active_audio_id == 'SECTION_ROOT'
        assert h.app._active_audio[h.state.session_id] == current
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('catalogue,text', [('stories', 'Не хочу сказку'), ('games', 'Не хочу играть'),
    ('stories', 'Ничего не хочу')])
async def test_complete_catalogue_decline_returns_to_saved_caller_without_clarification(catalogue, text):
    h = Harness()
    quick_public_audio(h)
    requests=track_bound_requests(h)
    try:
        text_request='Хочу '+('сказку' if catalogue == 'stories' else 'поиграть')
        await h.send('SpeechReceived', text=text_request)
        assert h.app._game_callers
        caller=h.app._game_callers[h.state.session_id]['context']
        assert requests==[(text_request,'open_catalog',catalogue)]
        await h.send('SpeechReceived', text=text)
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'DIALOGUE_RETURN'
        assert not h.app._game_callers and not h.model.calls
        assert h.app.conversation_contexts[h.state.session_id] is caller
        assert h.app._active_audio[h.state.session_id]['content_id']=='DIALOGUE_RETURN'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('answer,repeat', [('Повтори меню', True),
    ('Какие сказки?', True), ('Ещё раз', True), ('Повтори варианты, пожалуйста', True),
    ('Да, давай', False), ('Нет, спасибо', False), ('Нет, не повторяй', False),
    ('Мама сказала «повтори меню»', False)])
async def test_ready_catalogue_repeats_only_for_a_current_explicit_request(answer, repeat):
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        await h.key(2)
        await h.done()
        await h.done()
        await h.send('SpeechReceived',text='Нет')  # Decline the actual PHRASE_009 repeat question.
        assert h.state.scene_menu_phase == 'ready' and h.state.active_audio_id is None
        rendered = len(h.app.bounded_s2s.tts.texts)
        result = await h.send('SpeechReceived', text=answer)
        assert not h.model.calls and h.state.mode == 'fixed_story_menu'
        if repeat:
            assert result['reason'] == 'scene_menu_repeat_yes'
            assert h.state.active_audio_id == 'MENU_FIXED_STORY'
            assert len(h.app.bounded_s2s.tts.texts) == rendered + 1
        else:
            assert h.state.active_audio_id in {None, 'CATALOGUE_CLARIFY'}
            new_speech = h.app.bounded_s2s.tts.texts[rendered:]
            assert len(new_speech) <= 1
            assert not any(text == h.state.scene_menu_descriptor['spoken_text'] for text in new_speech)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('change', ['none', 'failure', 'choice', 'asset_failed', 'descriptor', 'entry'])
async def test_clarification_actual_stand_pcm_rechecks_catalogue_receipt_after_drain(change):
    from app.foundation.config import Settings
    from app.foundation.domain import PlaybackHandle
    from app.foundation.stand import HardwareIntegrationStand, HeadlessAudioOutput
    from test_owned_private_pcm import Playback
    from app.foundation.validation import AsyncResponseValidator, OllamaMiniLLMValidator
    import json
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    stand = HardwareIntegrationStand(settings=Settings(profile='mock'), background_scheduler=False)
    original_app = stand.application
    release, draining = asyncio.Event(), asyncio.Event()
    async def previous_audio():
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            draining.set()
            await release.wait()
    previous = None
    try:
        await h.key(2)
        await h.done()
        await h.done()
        await h.send('SpeechReceived', text='Нет')
        semantic_requests = []
        mini = OllamaMiniLLMValidator()
        async def request(payload):
            semantic_requests.append(payload)
            return json.dumps({'message':{'content':json.dumps({'decision':'allow','confidence':1.})}}).encode()
        mini._request_bytes = request
        h.app.bounded_s2s.response_validator = AsyncResponseValidator(mini)
        stand.application, stand.active_session_id = h.app, h.state.session_id
        stand.playback = Playback('error' if change == 'failure' else 'success')
        output = HeadlessAudioOutput()
        output.on_pcm_play = stand._headless_pcm_play
        assets = []
        def play_asset(content, path, token, offset, handle):
            assets.append((content, handle.response_id, offset))
            if change == 'asset_failed' and content == 'fixed_aibolit_v1':
                raise OSError('synthetic unavailable recording')
        output.on_asset_play = play_asset
        h.app.audio = output
        previous = asyncio.create_task(previous_audio())
        await asyncio.sleep(0)
        stand._response_audio_tasks.add(previous)
        await h.send('SpeechReceived', text='Айболита или Телефон')
        await asyncio.wait_for(draining.wait(), 1)
        lease = dict(h.app._active_audio[h.state.session_id])
        handle = PlaybackHandle(h.state.session_id, lease['generation'], lease['playback_id'],
            lease['playback_lease'], lease['content_id'], lease['token'])
        assert stand._pcm_owner_current(handle, None)
        assert stand._headless_audio_accepting()  # A fresh voice choice may interrupt this prompt.
        assert not semantic_requests and not h.model.calls
        assert await h.app._render_typed_audio(h.state.session_id, 'Произвольный текст.',
            {'content_id':'CATALOGUE_CLARIFY', 'playback_lease':lease['playback_lease']},
            lease['token'], lambda:True) is None
        assert not semantic_requests
        if change in {'choice', 'asset_failed'}:
            await h.key(1)
            assert assets[0] == ('fixed_aibolit_v1', 'fixed_aibolit_v1', 0)
            if change == 'choice':
                assert h.state.active_story_id == 'fixed_aibolit_v1'
            else:
                assert not h.state.active_story_id
                assert h.state.mode == 'fixed_story_menu'
        elif change == 'descriptor':
            # Keep the exact lease to isolate its admitted descriptor guard.
            h.state.scene_menu_descriptor = {**h.state.scene_menu_descriptor, 'page':999}
        elif change == 'entry':
            # Same catalogue and descriptor, different entry (ABA).
            h.state.scene_menu_generation += 1
        if change not in {'none', 'failure'}:
            assert not stand._pcm_owner_current(handle, None)
        release.set()
        await asyncio.gather(*tuple(stand._response_audio_tasks))
        assert len(stand.playback.played) == (1 if change in {'none', 'failure'} else 0)
        if change in {'none', 'failure'}:
            assert h.state.mode == 'fixed_story_menu' and h.state.scene_menu_phase == 'ready'
            assert h.state.active_audio_id is None and h.state.session_id not in h.app._active_audio
        elif change == 'choice':
            assert h.state.mode == 'fixed_story_playing' and len(assets) == 1
        elif change == 'asset_failed':
            assert h.state.mode == 'fixed_story_menu'
            assert h.state.active_audio_id == 'PHRASE_067'
            assert sum(entry[0] == 'fixed_aibolit_v1' for entry in assets) == 1
    finally:
        release.set()
        if previous:
            previous.cancel()
            await asyncio.gather(previous, return_exceptions=True)
        stand.application = original_app
        await stand.aclose()
        await h.close()


@pytest.mark.asyncio
async def test_fresh_choice_cancels_pending_clarification_render_without_late_pcm():
    h = Harness(mode='root_menu')
    render = quick_public_audio(h)
    pending = None
    try:
        await h.key(2)
        await h.done()
        await h.done()
        await h.send('SpeechReceived', text='Нет')
        render.entered.clear()
        render.block = asyncio.Event()
        pending = asyncio.create_task(h.send('SpeechReceived', text='Хочу Красную Шапочку'))
        await asyncio.wait_for(render.entered.wait(), 2)
        assert h.state.active_audio_id == 'CATALOGUE_CLARIFY'
        await h.key(1)
        render.block.set()
        await pending
        assert h.state.mode == 'fixed_story_playing' and h.state.active_story_id == 'fixed_aibolit_v1'
        assert h.app._active_audio[h.state.session_id]['content_id'] == 'fixed_aibolit_v1'
        assert not any(command.get('response_id') == 'CATALOGUE_CLARIFY' for command in h.app.audio.commands)
    finally:
        if render.block:
            render.block.set()
        if pending:
            await asyncio.gather(pending, return_exceptions=True)
        await h.close()


@pytest.mark.parametrize('action', [
    '<action type="open_catalog" catalog="games"/>',
    '<action type="open_catalog" catalog="stories"/>',
    '<action type="play_story" story_id="fixed_neznayka_v1"/>',
    '<action type="request_information" kind="where_now"/>',
])
def test_catalogue_action_parser_stays_closed(action):
    parser = ResponseTagParser()
    assert len(parser.parse(action)) == 1
    with pytest.raises(ValueError):
        parser.parse(action.replace('/>', ' path="arbitrary.wav"/>'))
    with pytest.raises(ValueError):
        parser.parse(action.replace('games', 'anything').replace('stories', 'anything')
            .replace('fixed_neznayka_v1', 'unknown').replace('where_now', 'invent_fact'))


@pytest.mark.asyncio
@pytest.mark.parametrize('catalogue,target', [('games', 'game_menu'), ('stories', 'fixed_story_menu')])
async def test_bound_general_request_narrates_one_owned_catalogue_without_main_model(catalogue, target):
    h = Harness()
    render=quick_public_audio(h)
    requests=track_bound_requests(h)
    try:
        text='Хочу поиграть' if catalogue == 'games' else 'Хочу сказку'
        result=await h.send('SpeechReceived', text=text)
        assert h.state.mode == target
        assert not h.model.calls and h.app._game_callers
        assert requests==[(text,'open_catalog',catalogue)]
        assert h.state.scene_menu_descriptor['items']
        menu='MENU_GAME' if catalogue=='games' else 'MENU_FIXED_STORY'
        assert h.state.active_audio_id==menu and h.state.scene_menu_phase=='narrating'
        assert render.texts==[h.state.scene_menu_descriptor['spoken_text']]
        assert h.app._active_audio[h.state.session_id]['content_id']==menu
        assert sum(e.get('type')=='narrate_scene_menu' for e in result['outputs'])==1
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_bound_named_story_uses_existing_recording_without_full_menu_or_main_model():
    h = Harness()
    requests=track_bound_requests(h)
    try:
        result = await h.send('SpeechReceived', text='Хочу послушать Айболита')
        assert h.state.mode == 'fixed_story_playing' and h.state.active_story_id == 'fixed_aibolit_v1'
        effect = next(effect for effect in result['outputs'] if effect.get('type') == 'play_fixed_story')
        assert effect['asset'] == 'assets/stories/01_Айболит_prepared.wav'
        assert not h.model.calls and h.app._game_callers
        assert requests==[('Хочу послушать Айболита','play_story','fixed_aibolit_v1')]
        assert h.app._active_audio[h.state.session_id]['content_id']=='fixed_aibolit_v1'
        assert not any(e.get('type')=='narrate_scene_menu' for e in result['outputs'])
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_actual_vad_stt_named_game_interrupts_current_catalogue_narration():
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        await h.key(1)
        assert h.state.scene_menu_phase == 'narrating' and h.state.active_audio_id == 'MENU_GAME'
        h.app.s2s_audio.recognizer = MockSpeechRecognizer('Хочу игру в слова', .99)
        h.seq += 1
        result = await h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq)
        assert h.state.mode == 'game_active' and h.state.active_game_id == 'word_game'
        assert sum(effect.get('type') == 'game_started' for effect in result['outputs']) == 1
        assert any(effect.get('type') == 'audio_stop' for effect in result['outputs'])
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_explicit_stop_while_recorded_story_paused_leaves_playback():
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    try:
        await h.key(2)
        await h.key(1)
        first=owned_pause_checkpoint(h)
        await h.key(6)
        assert h.state.active_audio_id=='PHRASE_062' and h.state.story_checkpoint_confirmed
        await h.done()
        assert h.state.mode == 'story_paused'
        assert h.state.dialogue_memory.story_checkpoint=={'story_id':first['content_id'],'offset_ms':1000}
        await h.send('SpeechReceived',text='Продолжи сказку')
        assert h.app._active_audio[h.state.session_id]['content_id']=='PHRASE_064'
        await h.done()
        resumed=dict(h.app._active_audio[h.state.session_id])
        assert h.state.mode=='fixed_story_playing' and resumed['playback_lease']!=first['playback_lease']
        assert h.app.audio.commands[-1]['offset_ms']==1000
        await h.send('AudioCompleted',{**first,'response_id':first['content_id']})
        assert h.app._active_audio[h.state.session_id]==resumed
        owned_pause_checkpoint(h,2000)
        await h.key(6)
        await h.done()
        assert h.state.mode=='story_paused' and h.state.story_checkpoint_confirmed
        await h.send('SpeechReceived', text='Останови сказку')
        assert h.state.mode == 'root_menu'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('story_id', list(STORY_TITLES))
@pytest.mark.parametrize('ending', ['natural','button','paused_stop'])
@pytest.mark.parametrize('return_terminal',['AudioCompleted','AudioFailed'])
async def test_every_named_recording_preserves_caller_across_its_owned_lifecycle(story_id, ending, return_terminal):
    title = STORY_TITLES[story_id][0]
    h = Harness('<say>Я слушаю тебя.</say>', '<say>Поговорим про облака.</say>')
    render=quick_public_audio(h)
    requests=track_bound_requests(h)
    try:
        await h.send('SpeechReceived', text='Хочу рассказать про своего кота')
        history = list(h.app.conversation_contexts[h.state.session_id].history)
        assert len(h.model.calls)==1
        request_text='Хочу послушать '+title
        result = await h.send('SpeechReceived', text=request_text)
        assert h.state.mode == 'fixed_story_playing' and h.state.active_story_id == story_id
        expected = h.app.canonical_runtime.stories.get_verified(story_id)
        effect = next(e for e in result['outputs'] if e.get('type') == 'play_fixed_story')
        assert effect['asset'] == expected['audio_file'] and effect['duration_ms'] == expected['duration_ms']
        assert len(h.model.calls)==1 and requests==[('Хочу послушать '+title,'play_story',story_id)]
        parked=h.app._game_callers[h.state.session_id]
        caller=parked['context']  # Activity suspension deliberately snapshots committed history.
        expected_history=history+[(request_text,'')]  # A bound control turn has no main-model speech.
        assert caller.history==expected_history
        started=caller.started_at
        suspended_at=parked['suspended_at']
        old = dict(h.app._active_audio[h.state.session_id])
        if ending == 'natural':
            h.clock += 300
            returned_at=h.clock
            await h.done()
        elif ending == 'button':
            returned_at=h.clock
            await h.key(7)
        else:
            owned_pause_checkpoint(h)
            await h.key(6)
            assert h.state.active_audio_id=='PHRASE_062' and h.state.story_checkpoint_confirmed
            await h.done()
            assert h.state.mode == 'story_paused'
            returned_at=h.clock
            await h.send('SpeechReceived', text='Останови сказку')
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'DIALOGUE_RETURN'
        restored = h.app.conversation_contexts[h.state.session_id]
        assert restored is caller and restored.history==expected_history and not h.app._game_callers
        assert restored.started_at==pytest.approx(started+max(0,returned_at-suspended_at))
        memory=dict(h.state.dialogue_memory.last_story)
        assert memory['story_id']==story_id and memory['kind']=='recorded' and memory['caller']=='bear_dialogue'
        assert memory['outcome']==('completed' if ending=='natural' else 'cancelled')
        assert not memory['playback_completed']  # RecordingAudio never reports actual playback onset.
        returned=dict(h.app._active_audio[h.state.session_id])
        receipt=h.state.dialogue_memory.pending_spoken_prompt
        spoken_return=render.texts[-1]
        assert receipt.text==spoken_return and receipt.playback_id==returned['playback_id']
        assert receipt.playback_lease==returned['playback_lease'] and returned['content_id']=='DIALOGUE_RETURN'
        turns=restored.turns
        for stale in ('AudioCompleted','AudioFailed'):
            await h.send(stale, {**old, 'response_id':story_id})
            assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'DIALOGUE_RETURN'
            assert h.app._active_audio[h.state.session_id]==returned
            assert h.state.dialogue_memory.last_story==memory
            assert (restored.history,restored.turns)==(expected_history,turns)
        await h.send(return_terminal,{**returned,'response_id':'DIALOGUE_RETURN'})
        # Only the actual owned natural return is the assistant's speech.
        expected_after=expected_history+([('',spoken_return)] if return_terminal=='AudioCompleted' else [])
        assert (restored.history,restored.turns)==(expected_after,turns)
        for replay in ('AudioCompleted','AudioFailed'):
            await h.send(replay,{**returned,'response_id':'DIALOGUE_RETURN'})
            assert (restored.history,restored.turns)==(expected_after,turns)
        assert h.state.dialogue_memory.last_story==memory
        await h.send('SpeechReceived', text='А теперь про облака')
        assert h.state.mode == 'bear_dialogue' and len(h.model.calls) == 2
        current=h.app.conversation_contexts[h.state.session_id]
        assert current.history==expected_after+[('А теперь про облака','Поговорим про облака.')]
        assert current.started_at==restored.started_at and current.turns==turns+1
        messages=h.model.calls[-1]
        assert ({'role':'assistant','content':spoken_return} in messages)==(return_terminal=='AudioCompleted')
        assert all(m['content'] for m in messages if m['role']=='user')
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('game', list(GAME_ALIASES))
async def test_generic_game_catalogue_named_voice_choice_and_exit_restore_same_caller(game):
    h = Harness('<action type="open_catalog" catalog="games"/>')
    try:
        await h.send('SpeechReceived', text='Хочу поиграть')
        assert h.state.mode == 'game_menu'
        await h.send('SpeechReceived', text='Хочу '+GAME_ALIASES[game][0])
        assert h.state.active_game_id == game and h.state.game_return_mode == 'bear_dialogue'
        await h.key(7, duration=5.1)
        assert h.state.mode == 'bear_dialogue' and not h.app._game_callers
        assert h.state.active_audio_id == 'DIALOGUE_RETURN'
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('catalogue,text', [('games','Не хочу играть'), ('stories','Назад')])
async def test_catalogue_voice_cancel_returns_its_conversation_caller(catalogue, text):
    h = Harness('<say>Люблю слушать про котят.</say>', f'<action type="open_catalog" catalog="{catalogue}"/>')
    try:
        await h.send('SpeechReceived', text='У меня котёнок')
        history = list(h.app.conversation_contexts[h.state.session_id].history)
        await h.send('SpeechReceived', text='Хочу поиграть' if catalogue == 'games' else 'Хочу сказку')
        await h.send('SpeechReceived', text=text)
        assert h.state.mode == 'bear_dialogue' and h.state.active_audio_id == 'DIALOGUE_RETURN'
        assert h.app.conversation_contexts[h.state.session_id].history[:1] == history
        assert not h.app._game_callers
    finally:
        await h.close()


@pytest.mark.asyncio
async def test_pending_catalogue_slot_semantics_cannot_remap_to_a_new_page(tmp_path):
    h = Harness(mode='root_menu', band='1-3')
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    entered, release = asyncio.Event(), asyncio.Event()
    task = None
    original = h.app.safety_classifier.classify
    async def delayed(text, **kwargs):
        entered.set()
        await release.wait()
        return await original(text, **kwargs)
    try:
        await h.key(2)
        h.app.safety_classifier.classify = delayed
        task = asyncio.create_task(h.send('SpeechReceived', text='Один'))
        await asyncio.wait_for(entered.wait(), 2)
        await h.app.receive_async(Event('ButtonPressed', h.state.session_id, 1, 1., 'hid', {'button_id':6}, 'page-hid', h.clock))
        assert h.state.scene_menu_descriptor['items'][0]['id'] == 'fixed_squirrel_v1'
        release.set()
        result = await task
        assert result['reason'] == 'scene_menu_choice_stale'
        assert h.state.mode == 'fixed_story_menu' and h.state.active_story_id is None
    finally:
        release.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('button,scene,named', [(1,'game_menu','Хочу игру в слова'), (2,'fixed_story_menu','Хочу Телефон')])
@pytest.mark.parametrize('slot', [False, True])
async def test_actual_audio_selection_cannot_revive_after_back_and_same_catalogue_reentry(button, scene, named, slot):
    h = Harness(mode='root_menu')
    entered, release = asyncio.Event(), asyncio.Event()
    task = None
    original = h.app.safety_classifier.classify
    async def delayed(text, **kwargs):
        result = await original(text, **kwargs)
        entered.set()
        await release.wait()
        return result
    try:
        await h.key(button)
        h.app.s2s_audio.recognizer = MockSpeechRecognizer('Один' if slot else named, .99)
        h.app.safety_classifier.classify = delayed
        h.seq += 1
        task = asyncio.create_task(h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq))
        await asyncio.wait_for(entered.wait(), 2)
        await h.key(7)
        await h.key(button)
        assert h.state.mode == scene
        release.set()
        result = await task
        assert result['reason'] == 'stale_session_generation'
        assert h.state.mode == scene and h.state.active_story_id is None and h.state.active_game_id is None
    finally:
        release.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('utterance', ['Хочу Незнайку', 'Не хочу Айболита', 'Айболит или Телефон', 'Вроде Айболит'])
async def test_uncertain_negated_unknown_titles_never_launch_a_model_guessed_recording(utterance):
    h = Harness('<action type="play_story" story_id="fixed_aibolit_v1"/>')
    try:
        await h.send('SpeechReceived', text=utterance)
        assert h.state.mode != 'fixed_story_playing' and h.state.active_story_id is None
        assert not any(c.get('response_id') == 'fixed_aibolit_v1' for c in h.app.audio.commands)
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('text,target', [('Хочу Телефон','fixed_neznayka_v1'), ('Кнопка один',None)])
async def test_actual_audio_can_name_another_page_but_pending_slot_cannot_be_remapped(tmp_path, text, target):
    h = Harness(mode='root_menu', band='1-3')
    h.app.canonical_runtime.stories = tiny_stories(tmp_path)
    recognizer = DelayedRecognizer(text)
    task = None
    try:
        await h.key(2)
        assert h.state.scene_menu_descriptor['items'][0]['id'] == 'fixed_aibolit_v1'
        h.app.s2s_audio.recognizer = recognizer
        h.seq += 1
        task = asyncio.create_task(h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq))
        await asyncio.wait_for(recognizer.entered.wait(), 2)
        if target is None:
            await h.key(6)
            assert h.state.scene_menu_descriptor['items'][0]['id'] == 'fixed_squirrel_v1'
        recognizer.release.set()
        result = (await asyncio.gather(task, return_exceptions=True))[0]
        if target:
            assert h.state.mode == 'fixed_story_playing' and h.state.active_story_id == target
        else:
            assert h.state.mode == 'fixed_story_menu' and h.state.active_story_id is None
            assert isinstance(result, asyncio.CancelledError) or result['reason'] in {'scene_menu_choice_stale','stale_session_generation'}
    finally:
        recognizer.release.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
async def test_button_wins_pending_stt_once_and_late_voice_cannot_start_second_story():
    h = Harness(mode='root_menu')
    recognizer = DelayedRecognizer('Хочу Телефон', resist_cancel=True)
    task = None
    try:
        await h.key(2)
        h.app.s2s_audio.recognizer = recognizer
        h.seq += 1
        task = asyncio.create_task(h.app.receive_audio_async(h.state.session_id, SPEECH + SILENCE, h.seq))
        await asyncio.wait_for(recognizer.entered.wait(), 2)
        await h.key(1)
        recognizer.release.set()
        await asyncio.gather(task, return_exceptions=True)
        assert h.state.mode == 'fixed_story_playing' and h.state.active_story_id == 'fixed_aibolit_v1'
        story_commands = [c for c in h.app.audio.commands if c.get('response_id') in STORY_TITLES]
        assert len(story_commands) == 1
    finally:
        recognizer.release.set()
        if task:
            await asyncio.gather(task, return_exceptions=True)
        await h.close()


@pytest.mark.asyncio
async def test_vad_capture_and_semantic_owner_survive_only_catalogue_narration_boundaries():
    from app.foundation.config import Settings
    from app.foundation.stand import HardwareIntegrationStand
    h = Harness(mode='root_menu')
    quick_public_audio(h)
    stand = HardwareIntegrationStand(settings=Settings(profile='mock'), background_scheduler=False)
    original_app = stand.application
    try:
        stand.application = h.app
        stand.active_session_id = h.state.session_id
        await h.send('SpeechReceived',text='Мишка, открой меню сказок')
        assert h.state.active_audio_id=='MENU_FIXED_STORY' and stand._headless_audio_accepting()
        await h.done()
        await h.send('SpeechReceived',text='Какие тут сказки?')
        assert h.state.active_audio_id=='MENU_FIXED_STORY' and h.state.scene_menu_phase=='narrating'
        assert stand._headless_audio_accepting()  # Actual source of simulator microphone.eligible.
        sid, capture = stand._headless_frame_owner()
        assert capture()
        h.app.s2s_audio.recognizer = MockSpeechRecognizer('Хочу Айболита', .99)
        h.seq += 1
        assert (await h.app.receive_audio_async(sid, SPEECH, h.seq, _ingress_guard=capture))['reason'] == 'collecting'
        await h.done()  # MENU_FIXED_STORY -> repeat question, a different revision/lease.
        assert capture() and stand._headless_audio_accepting()
        h.seq += 1
        result = await h.app.receive_audio_async(sid, SILENCE, h.seq, _ingress_guard=capture)
        assert result['reason'] == 'fixed_story_started'
        assert not capture() and h.state.active_story_id == 'fixed_aibolit_v1'
    finally:
        stand.application = original_app
        await stand.aclose()
        await h.close()
