"""New semantic prompt uses the pre-existing strict generated-hint failure owner."""
import asyncio
import numpy as np
import pytest

from app.foundation.s2s import STTResult
from test_name_greeting_sentence_boundary import native_turn,start,exact_name,journal_name
from test_name_hint_capture_continuity import name_capture,playback_started
from test_name_native_retry import cursor,drain,frames
from test_headless_capture_discontinuity import settled

@pytest.mark.asyncio
@pytest.mark.parametrize('terminal',['failed','timeout'])
async def test_real_semantic_hint_failure_does_not_authorize_retired_speech(terminal):
    async with name_capture(hint=False) as (h,stand,_):
        await start(h,stand)
        assert await native_turn(h,stand,'Я люблю рисовать',.99)==['exhibition_name_unrecognized']
        owner=dict(h.app._active_audio[h.sid])
        assert owner['content_id']=='NAME_BUTTON_HINT'
        await playback_started(h)
        frame_owner=stand._headless_frame_owner()
        assert frame_owner[1]()
        if terminal=='failed':
            await h.complete(failed=True)
        else:
            await h.app._audio_playback_watchdog(h.sid,owner['content_id'],owner['token'],
                owner['playback_id'],owner['playback_lease'],owner['generation'],.001)
        cursor(h,stand)
        assert h.state.mode=='exhibition_name_capture' and h.state.substate=='exhibition_name_hint_failed'
        assert h.state.active_audio_id is None and h.state.playback_lease is None
        assert h.sid not in h.app._active_audio and not frame_owner[1]()
        assert not getattr(h.state,'_name_hint_completed',None)
        admissions=[];reasons=[]
        async def updated(_sid,result):reasons.append(result.get('reason'))
        h.app.audio_update_hook=updated
        class Recognizer:
            async def transcribe(self,audio,cancelled):
                assert not cancelled()
                admissions.append(audio.samples);return STTResult('Меня зовут Рома',.99,0.)
        h.app.s2s_audio.recognizer=Recognizer()
        for amplitude,count in ((.375,12),(0.,20)):
            for _ in range(count):
                stand._enqueue_headless_audio_frame(np.full(512,amplitude,np.float32),frame_owner)
        await settled(stand);await drain(h)
        assert not admissions and not reasons and journal_name(h) is None
        # The real failure fallback is still usable after a fresh physical
        # silence boundary; do not make a failed prompt into a permanent lock.
        await frames(stand,0.,40);await frames(stand,.25,12);await frames(stand,0.,20)
        await drain(h);cursor(h,stand)
        await asyncio.gather(*tuple(h.app._journal_jobs))
        assert len(admissions)==1 and admissions[0].count(.25)>=6144
        assert reasons==['exhibition_age_question_started']
        exact_name(h,'Рома')
        new=dict(h.app._active_audio[h.sid])
        await h.send('AudioCompleted',{**owner,'response_id':'NAME_BUTTON_HINT'})
        assert h.app._active_audio[h.sid]==new
