"""An offered spoken game answer outranks a coincident recorded story title."""
import uuid

import pytest
from app.foundation.game_content import build_deck
from app.foundation.game_engine import current_challenge
from app.foundation.menu_content import catalogue_choice
from story_catalogue_fixtures import tiny_stories
from test_immersive_game_routing import Route


def start_real_question(tmp_path, monkeypatch, *, prompt_complete):
    h=Route('4-5');h.runtime.stories=tiny_stories(tmp_path)
    seed=next(s for s in range(600) if 'белка' in dict(build_deck('odd_one_out','4-5',seed=s)[0].options).values())
    original=uuid.uuid4
    with monkeypatch.context() as m:
        m.setattr(uuid,'uuid4',lambda:uuid.UUID(int=(original().int>>64<<64)|seed))
        h.menu();h.start(4)
    # Actual authored question and selection, no injected game state.
    if prompt_complete:
        h.ready()
    else:
        h.done()
    engine=h.state.game_engine_state;challenge=current_challenge(engine)
    assert 'белка' in dict(challenge.options).values()
    assert dict(challenge.options)[challenge.answer]!='белка'
    assert h.runtime._match_game_voice_button(engine,'Белка') is not None
    # Prove this is a genuine catalogue collision, not a fictional title.
    assert catalogue_choice('Белка','fixed_story_menu',h.state.age_band,stories=h.runtime.stories)=='fixed_squirrel_v1'
    return h


@pytest.mark.parametrize('prompt_complete',[True,False])
def test_spoken_current_option_does_not_launch_matching_story(tmp_path,monkeypatch,prompt_complete):
    h=start_real_question(tmp_path,monkeypatch,prompt_complete=prompt_complete)
    before=h.state.game_engine_state;lease=h.state.playback_lease
    d=h.send('VoiceIntentReady',{'intent':'free_speech','safety_severity':'none'},'Белка')
    assert h.state.mode=='game_active' and h.state.active_story_id is None, d['reason']
    assert h.state.active_game_id=='odd_one_out'
    assert h.state.game_engine_state.run_id==before.run_id and h.state.game_engine_state.round==before.round
    assert current_challenge(h.state.game_engine_state)==current_challenge(before)
    if prompt_complete:
        assert d['reason']=='game_retry' and h.state.game_engine_state.wrong_attempts==before.wrong_attempts+1
    else:
        assert d['reason']=='game_voice_waiting' and h.state.playback_lease==lease
        assert h.state.game_engine_state==before


def test_genuine_explicit_story_request_still_switches_from_current_question(tmp_path,monkeypatch):
    h=start_real_question(tmp_path,monkeypatch,prompt_complete=True)
    d=h.send('VoiceIntentReady',{'intent':'free_speech','safety_severity':'none'},'Включи сказку про белочку')
    assert d['reason']=='fixed_story_started' and h.state.active_story_id=='fixed_squirrel_v1'
    assert h.state.mode=='fixed_story_playing'
