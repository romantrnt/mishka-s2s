"""An echo-protected reply may begin in the owned name retry and finish after it."""
import pytest
import asyncio
from test_name_hint_capture_continuity import name_capture,frames,playback_started
from app.foundation.s2s import STTResult
def cursor(h,stand):
 h.seq = max(h.seq,h.app.sessions.get(h.sid).last_sequence,h.state.last_sequence_by_source.get('uart_audio',0),stand.device_sequence)
 stand.device_sequence = h.seq
 stand.adapter._last_received_sequence = h.seq


async def drain(h):
    for _ in range(10):
        pending=tuple(h.app._audio_completions.get(h.sid,()))
        if not pending:break
        await asyncio.wait_for(asyncio.gather(*pending,return_exceptions=True),4)
        await asyncio.sleep(0)
async def run(phase='bridge',initial='native',quiet=40,control=None,second='Андрюша'):
    async with name_capture() as (h,stand,recognized):
        await h.complete()
        cursor(h,stand)
        app,sid=h.app,h.sid
        rejected=[]
        record=app._journal_voice_rejected
        def log(*args,**kw):
            rejected.append(kw.get('stage') or kw.get('reason'))
            return record(*args,**kw)
        app._journal_voice_rejected=log
        class R:
            async def transcribe(self,audio,cancelled):
                recognized.append(len(audio.samples))
                return (STTResult('Саша или Андрей',.774 if initial=='native' else .70,0.) if initial.startswith('native') and len(recognized)==1
                        else STTResult(second,.739,0.))
        app.s2s_audio.recognizer=R()
        if initial.startswith('native'):
            await frames(stand,.125,12);await frames(stand,0.,20);await drain(h)
        else:
            await h.send('SpeechReceived',text='Саша или Андрей')
        assert h.state.active_audio_id==('NAME_BUTTON_HINT' if initial=='native' else 'PHRASE_074')
        assert h.state.substate=='exhibition_name_unrecognized'
        if initial=='native':
            from app.foundation.canonical_contract import NAME_FRAGMENT_HINT
            assert h.render.texts[-1]==NAME_FRAGMENT_HINT
        cursor(h,stand)
        if phase!='queued':await playback_started(h)
        if control=='noecho':stand.native_echo.ready=False
        cursor(h,stand)
        before=stand._headless_audio_accepting()
        if phase=='after':
            await h.complete();cursor(h,stand)
        if quiet:await frames(stand,0.,quiet)
        owner=stand._headless_frame_owner()[1]
        if phase=='bridge':
            await frames(stand,.25,4)
            cursor(h,stand)
            if control=='profile':app._profile_context_generations[sid]=app._profile_context_generations.get(sid,0)+1
            if control=='echo_reset':stand.native_echo.resets+=1
            if control=='button':await h.button(7)
            elif control=='handset':
                await h.send('HandsetPlaced');await h.name();await h.complete()
            else:await h.complete(failed=control=='failed')
            cursor(h,stand)
        valid=bool(owner())
        if control not in ('profile','echo_reset','button','handset','failed','noecho'):
            await frames(stand,.25,12);await frames(stand,0.,20);await drain(h)
        return [phase,initial,quiet,control,before,valid,h.state.mode,h.state.substate,h.state.active_audio_id,h.state.display_name,recognized,rejected]

@pytest.mark.asyncio
@pytest.mark.parametrize('initial,quiet',[('typed',0),('native',0),('native',40),('native_medium',0),('native_medium',40)])
@pytest.mark.parametrize('phase',['queued','playing','bridge','after'])
async def test_exact_name_retry_owns_one_new_listener(phase,initial,quiet):
    result=await run(phase,initial,quiet)
    assert result[5] and (phase=='after' or result[4])
    assert result[6:10]==['exhibition_age_prompt','exhibition_age_question_started','PHRASE_108','Андрюша']
    assert len(result[10])==(2 if initial.startswith('native') else 1)
    assert not result[11]

@pytest.mark.asyncio
@pytest.mark.parametrize('control',['profile','echo_reset','button','handset','failed','noecho'])
async def test_no_owner_when_listener_changed_or_faulted(control):
    result=await run('bridge','typed',0,control)
    if control=='noecho':assert not result[4]
    assert not result[5] and result[9] is None
    if control=='button':assert result[7]=='exhibition_name_skipped_to_age'
    if control=='handset':assert result[7]=='exhibition_name_hint_finished'
    if control=='failed':assert result[7]=='audio_failed_safe_stop'

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['queued','playing','bridge'])
@pytest.mark.parametrize('initial',['native','native_medium'])
async def test_actual_help_beats_name_capture(phase,initial):
    result=await run(phase,initial,0,second='Мне нужна помощь')
    assert result[7]=='help_requested' and result[9] is None

@pytest.mark.asyncio
@pytest.mark.parametrize('phase',['queued','playing','bridge'])
@pytest.mark.parametrize('initial,echo',[
    ('native','Назови только имя. Или нажми любую кнопку.'),
    ('native','Я не расслышал. Скажи ещё раз'),
    ('native_medium','Я не расслышал. Скажи ещё раз'),
])
async def test_echo_like_or_empty_reply_does_not_assign_identity(phase,initial,echo):
    result=await run(phase,initial,0,second=echo)
    assert result[9] is None
