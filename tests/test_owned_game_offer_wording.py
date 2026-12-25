"""Actual structured offer to unchanged owned speech/consent/game path."""
import json
import pytest

from app.foundation.canonical_contract import INITIATIVE_CONTROLS
from app.foundation.game_engine import IMMERSIVE_GAME_SPECS
from test_contextual_game_flow import Harness
from test_dialogue_json_lifecycle import install
from test_dialogue_json_contract import wire

QUESTIONS = {
    'free_lights':'Поиграем со светом?',
    'quiz':'Хочешь ответить на мои вопросы?',
    'repeat_pattern':'Повторим огоньки?',
    'odd_one_out':'Найдём лишнее?',
    'word_game':'Поиграем в слова?',
}

def test_authored_questions_cover_exact_available_game_vocabulary():
    assert set(QUESTIONS)=={spec.game_id for spec in IMMERSIVE_GAME_SPECS}

@pytest.mark.asyncio
@pytest.mark.parametrize('game,question',QUESTIONS.items())
async def test_actual_game_offer_words_voice_owner_and_fresh_consent(monkeypatch,game,question):
    requests=wire(monkeypatch,json.dumps({'type':'offer_game','game_id':game}))
    h=Harness()
    try:
        install(h)
        sid=h.state.session_id
        render=h.app.bounded_s2s.tts
        actual_pcm=[]
        original=h.app.audio.play_pcm_owned
        def observe(handle,audio):
            actual_pcm.append((handle,audio))
            return original(handle,audio)
        h.app.audio.play_pcm_owned=observe
        result=await h.send('SpeechReceived',text='Какую игру ты можешь предложить?')
        assert result['reason']=='game_offered' and len(requests)==1
        assert h.state.mode=='bear_dialogue' and h.state.pending_game_offer==game
        assert h.state.active_audio_id=='DIALOGUE_OFFER' and not h.state.game_offer_ready
        offer=dict(h.app._active_audio[sid])
        expected=h.app.bounded_s2s.normalizer.normalize(question+' '+INITIATIVE_CONTROLS)
        assert render.texts==[expected]
        assert len(actual_pcm)==1
        handle,audio=actual_pcm[0]
        assert handle.response_id=='DIALOGUE_OFFER' and handle.playback_lease==offer['playback_lease']
        assert handle.playback_id==offer['playback_id'] and audio.samples
        assert audio.session_id==sid and audio.token==handle.token
        await h.key(1)
        assert h.state.mode=='bear_dialogue' and not h.state.game_offer_ready and h.app._active_audio[sid]==offer
        await h.done()
        assert h.state.game_offer_ready
        await h.key(1)
        assert h.state.mode=='game_active' and h.state.active_game_id==game
        assert h.state.game_return_mode=='bear_dialogue' and not h.state.pending_game_offer
        current=dict(h.app._active_audio[sid])
        await h.send('AudioCompleted',{**offer,'response_id':'DIALOGUE_OFFER'})
        assert h.app._active_audio[sid]==current and h.state.active_game_id==game
    finally:
        await h.close()
