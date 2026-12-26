"""A collected numeral is a marker, not a second answer or feedback owner."""
from dataclasses import replace

import pytest
from app.foundation.game_engine import desired_buttons, next_deadline
from test_quiet_game_continuity import choose, fills, digits
from test_quiet_game_feedback_owner import phone
from test_quiet_pair_seven_anchor import _next_seven_pair

pytestmark=pytest.mark.asyncio


@pytest.mark.parametrize('protocol',['legacy','fill_color'])
@pytest.mark.parametrize('marker_key',['regular','seven'])
async def test_repeated_collected_numeral_preserves_live_retry_and_journal(protocol,marker_key,tmp_path):
    async with phone(protocol,runtime_mode='clinical') as (h,wire,state,edge,advance,tap,silence):
        app=h.stand.application
        app._init_session_journal(replace(app.settings,session_journal_mode='session',dialogue_journal_dir=str(tmp_path)))
        state().age_band='6-7' if marker_key=='seven' else '1-3'
        await choose(4,tap,advance)
        if marker_key=='seven':
            original,partner=await _next_seven_pair(state,edge,advance,tap,'find_pair');marker=7
        else:
            await advance(.55);original=state().game_engine_state;marker,partner=desired_buttons(original)
        decision=(await tap(marker))[int(marker==7)]
        assert decision['reason']=='game_pair_partial'
        assert state().game_engine_state.found==(marker,)
        await advance(.55);assert fills(wire)=={partner} and digits(wire)=={marker}
        wrong=next(b for b in (1,2,3,4) if b not in (marker,partner))
        assert (await edge(wrong,True))['reason']=='game_retry'
        await edge(wrong,False)
        engine=state().game_engine_state;led=app.led.exhibition_effects
        assert led.wave_phase=='game_retry'
        version=state().state_version;owner=led.effect;origin=led.started_at_monotonic
        due=next_deadline(engine)
        journal=lambda:[e for e in app._journal_snapshot('stand')['events'] if e['kind']=='game' and e['phase'] in ('answer','result')]
        old_journal=journal();assert any(e['phase']=='result' and e['result']=='accepted' for e in old_journal)
        inputs=lambda:[e for e in app._journal_snapshot('stand')['events'] if e['kind']=='input' and e.get('source')=='button' and e.get('button_id')==marker]
        before_inputs=len(inputs())
        engagement=app._engagement_owners['stand'];engagement_identity=(engagement['nonce'],engagement['deadline'])
        cursor=len(wire.lines)
        d=await edge(marker,True)
        if marker==7:
            assert d['reason']=='game_exit_pending'
            d=await edge(marker,False)
        else:
            await edge(marker,False)
        # Physical edges remain auditable but no additional semantic answer,
        # score, feedback owner or deadline comes from a collected marker.
        assert journal()==old_journal, (d['reason'], len(journal())-len(old_journal), led.wave_phase, d.get('effects'))
        assert d['reason']=='game_pair_already_collected'
        assert state().state_version==version
        assert [e['edge'] for e in inputs()[before_inputs:]]==['pressed','released']
        assert (app._engagement_owners['stand']['nonce'],app._engagement_owners['stand']['deadline'])==engagement_identity
        assert state().game_engine_state.held==() and state().game_engine_state.down_times==()
        assert state().game_engine_state.found==(marker,)
        assert state().game_engine_state.round==original.round
        assert next_deadline(state().game_engine_state)==due
        assert (led.effect,led.wave_phase,led.started_at_monotonic)==(owner,'game_retry',origin)
        assert wire.lines[cursor:]==[]
        await advance(.60);assert fills(wire)=={partner} and digits(wire)=={marker}
        assert (await tap(partner))[0]['reason']=='game_progress'
        assert state().game_engine_state.round==original.round+1
        await silence()
