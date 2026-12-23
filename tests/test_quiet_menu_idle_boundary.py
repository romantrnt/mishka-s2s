"""Physical-shaped quiet entry/expiry uses the existing 120s ownership clock."""
import pytest
from app.foundation.domain import Lifecycle
from test_pickup_owner_page_two import phone
from test_panel_session_actions import PanelStand


@pytest.mark.asyncio
@pytest.mark.parametrize('choice,mode', [(None, 'menu_ready'), (1, 'game_menu'), (2, 'fixed_story_menu'),
                                       (3, 'personal_story_theme'), (7, 'schedule_weather')])
async def test_quiet_physical_menu_finishes_at_existing_wait_deadline(tmp_path, choice, mode):
    async with phone(tmp_path) as (h, tap, edge, advance, events):
        sid=h.stand.active_session_id
        clock=h.harness.clock
        first=h.app._engagement_owners[sid]
        assert 0 < first['deadline'] - clock.now() <= 120
        assert h.state.mode == 'menu_ready' and h.state.silent_mode
        if choice is not None:
            clock.advance(31)
            await tap(choice)
            assert h.state.mode == mode
            assert h.app._engagement_owners[sid]['nonce'] != first['nonce']
            assert h.app._engagement_owners[sid]['deadline'] >= first['deadline'] + 30
        owner=h.app._engagement_owners[sid]
        clock.advance(owner['deadline'] - clock.now() - .001)
        assert await h.app.expire_engagement_sessions() == []
        assert h.state.interaction_open and h.state.mode == mode
        assert any(h.stand.lighting_output.snapshot().values())
        clock.advance(.001)
        prior=h.state
        generation=prior.silent_hold_generation
        reply=await h.app.expire_engagement_sessions()
        assert [r['reason'] for r in reply] == ['interaction_idle'], reply
        assert h.state is not prior and h.state.mode == 'idle' and h.state.handset == 'down'
        assert not h.state.interaction_open and not h.state.interaction_idle and not h.state.silent_mode
        assert h.state.interaction_route is None and h.state.pending_mode is None
        assert h.state.silent_hold_generation > generation
        assert h.state.active_game_id is None and h.state.active_story_id is None
        assert not h.app._active_audio and sid not in h.app._engagement_owners
        assert h.app.sessions.get(sid).state is Lifecycle.IDLE
        assert h.stand.health_snapshot()['canonical_state'] == 'idle'
        assert not h.stand.health_snapshot()['session']['active']
        assert not any(h.stand.lighting_output.snapshot().values())
        await tap(1)  # No hidden menu underneath a dark handset.
        assert h.state.mode == 'idle' and not h.state.interaction_open
        await tap(6,5.2)
        assert h.state.mode == 'menu_ready' and h.state.silent_mode
        assert h.app._engagement_owners[sid]['nonce'] != owner['nonce']


@pytest.mark.asyncio
async def test_quiet_active_game_and_real_activity_keep_waiting(tmp_path):
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        sid=h.stand.active_session_id
        await tap(1); await advance(.4); await tap(1)
        assert h.state.mode == 'game_active'
        clock=h.harness.clock
        owner=h.app._engagement_owners[sid]
        clock.advance(owner['deadline'] - clock.now() - .5)
        await tap(3)
        assert h.state.mode == 'game_active'
        later=h.app._engagement_owners[sid]
        assert later['nonce'] != owner['nonce'] and later['deadline'] > owner['deadline']
        clock.advance(max(0,owner['deadline']-clock.now())+.001)
        assert await h.app.expire_engagement_sessions() == []
        assert h.state.mode == 'game_active' and h.state.interaction_open


@pytest.mark.asyncio
async def test_quiet_idle_expiry_preserves_held_gesture_and_requires_fresh_hold(tmp_path):
    async with phone(tmp_path) as (h,tap,edge,advance,events):
        sid=h.stand.active_session_id; clock=h.harness.clock
        # A held menu choice may be active when the wait expires. Expiry must
        # not score another gesture; the next physical episode starts fresh.
        await edge(1,True)
        assert h.state.mode=='game_menu'
        owner=h.app._engagement_owners[sid]
        clock.advance(owner['deadline']-clock.now())
        assert (await h.app.expire_engagement_sessions())[0]['reason']=='interaction_idle'
        assert h.state.mode=='idle' and 1 in h.state.accepted_buttons_down
        await edge(1,False)
        assert h.state.mode=='idle' and 1 not in h.state.accepted_buttons_down
        await tap(6,5.2)
        assert h.state.mode=='menu_ready'


@pytest.mark.asyncio
async def test_quiet_recognized_alert_not_discarded_by_timer(tmp_path):
    h=PanelStand(tmp_path)
    try:
        await h.control('start')
        state=h.state
        state.non_critical_alert_kind='child_complaint'
        state.non_critical_alert_episode_id='synthetic-alert'
        owner=h.app._engagement_owners['stand']
        h.harness.clock.advance(owner['deadline']-h.app.monotonic_now())
        assert (await h.app.expire_engagement_sessions())[0]['reason']=='interaction_idle'
        assert h.state is state and state.non_critical_alert_kind=='child_complaint'
        assert state.interaction_idle and state.mode=='root_menu'
    finally:await h.close()


@pytest.mark.asyncio
async def test_live_identified_quiet_visit_keeps_its_separate_card_lease(tmp_path):
    h=PanelStand(tmp_path,identity=True)
    try:
        await h.ready(); await h.control('start')
        state=h.state
        assert state.profile_status=='identified' and state.silent_mode and state.handset=='down'
        identity=state.identity_request_id
        owner=h.app._engagement_owners['stand']
        assert owner['deadline'] < state.identity_expires_monotonic
        h.harness.clock.advance(owner['deadline']-h.app.monotonic_now())
        assert (await h.app.expire_engagement_sessions())[0]['reason']=='interaction_idle'
        assert h.state is state and state.identity_request_id==identity and state.interaction_idle
        assert h.app._identity_scope_live('stand','personalize')
    finally:await h.close()


def test_graph_rejects_idle_transition_without_authorized_quiet_witness():
    from app.scenarios.canonical_graph import CanonicalLangGraphAuthorizer
    graph=CanonicalLangGraphAuthorizer()
    assert graph.authorize('menu_ready','idle','InteractionIdleExpired')['ok'] is False
    assert graph.authorize('menu_ready','idle','InteractionIdleExpired',intent='quiet_menu_expired')['ok'] is True
    for mode in ('game_active','safety_stop','bear_dialogue'):
        assert graph.authorize(mode,'idle','InteractionIdleExpired',intent='quiet_menu_expired')['ok'] is False
