"""Silent chooser through the simulator, synthetic receipts and real LED commands."""
from contextlib import asynccontextmanager

import pytest

from app.foundation.lighting import BUTTON_DIGIT_ELEMENTS
from app.foundation.validation import AsyncResponseValidator
from test_handset_menu_refresh import actual_lit, silent_entry
from test_panel_session_actions import PanelStand
from test_story_refresh_recovery import providers


@asynccontextmanager
async def silent_stories(tmp_path, missing=None):
    llm, mini, generator, validator, calls = await providers()
    h = PanelStand(tmp_path)
    h.app.bounded_s2s.llm = llm
    h.app.bounded_s2s.response_validator = AsyncResponseValidator(mini=mini)
    contract = generator if missing == 'generator' else validator
    observed = contract._observed
    if missing:
        contract._observed = None
    try:
        await silent_entry(h)
        await h.key(3)
        assert h.state.mode == 'personal_story_theme'
        yield h, contract, observed
        assert calls == []
    finally:
        await h.close()


@pytest.mark.asyncio
@pytest.mark.parametrize('missing', [None, 'generator', 'validator'])
async def test_only_available_story_digits_breathe_then_stop_at_visit_end(tmp_path, missing):
    async with silent_stories(tmp_path, missing) as (h, _, _):
        buttons = [1, 2, 3, 4, 5] if missing else [1, 2, 3, 4, 5, 6]
        assert h.assert_menu_controls()['session']['enabled_buttons'] == buttons + [7]
        digits = {BUTTON_DIGIT_ELEMENTS[n][1] for n in buttons}
        for step, target, fade in [(0, 1, 5000), (.8, 0, 1250), (1.4, 1, 5000)]:
            await h.harness.advance(step)
            batch = h.app.led.output.batches[-1]
            assert actual_lit(h) == (digits if target else set())
            assert {c.element_id for c in batch if c.state == target and c.transition_ms == fade} == digits
            assert not h.app._active_audio
        await h.control('end')
        await h.harness.advance(3)
        assert not actual_lit(h) and not h.app._active_audio


@pytest.mark.asyncio
@pytest.mark.parametrize('gain', [False, True])
async def test_change_on_six_refreshes_digits_before_accepting_a_fresh_choice(tmp_path, gain):
    async with silent_stories(tmp_path, 'validator' if gain else None) as (h, contract, observed):
        original = list(h.state.scene_menu_descriptor['items'])
        contract._observed = observed if gain else None
        await h.edge(6)
        assert h.state.mode == 'personal_story_theme' and not h.app._active_audio
        assert (6 in h.assert_menu_controls()['session']['enabled_buttons']) == gain
        assert (BUTTON_DIGIT_ELEMENTS[6][1] in actual_lit(h)) == gain
        await h.edge(6, 'release')
        assert not h.state.scene_menu_refresh_required
        assert h.state.scene_menu_descriptor['items'] == original
        if gain:
            await h.key(6)
            assert h.state.pending_mode == 'personal_story_topic'
            ring = dict(h.app._active_audio['stand'])
            assert ring['content_id'] == 'RINGTONE'
            await h.key(7)
            await h.done(ring)
            assert h.state.mode == 'personal_story_theme' and not h.app._active_audio
        await h.key(1)
        assert h.state.pending_story_theme == original[0]['id']


@pytest.mark.asyncio
@pytest.mark.parametrize('slot', range(1, 6))
@pytest.mark.parametrize('gain', [False, True])
async def test_unchanged_story_slot_works_on_the_same_press_as_receipt_change(tmp_path, slot, gain):
    async with silent_stories(tmp_path, 'generator' if gain else None) as (h, contract, observed):
        item = h.state.scene_menu_descriptor['items'][slot - 1]
        contract._observed = observed if gain else None
        await h.key(slot)
        assert h.state.pending_story_theme == item['id']
        assert h.state.mode == 'awaiting_handset'
        assert h.app._active_audio['stand']['content_id'] == 'RINGTONE'


@pytest.mark.asyncio
async def test_hid_story_cancel_after_receipt_loss_drops_six_on_uart_and_next_visit(tmp_path):
    from test_pickup_owner_page_two import phone, enabled, lease

    async with phone(tmp_path) as (h, tap, edge, advance, _):
        llm, mini, _, validator, calls = await providers()
        h.app.bounded_s2s.llm = llm
        h.app.bounded_s2s.response_validator = AsyncResponseValidator(mini=mini)
        wire = h.app.led.output.adapter.transport
        wire.lines.clear()
        await tap(3)
        await advance(2.2)
        assert [row for row in wire.lines if row.startswith(b'2,')] == [
            b'2,1,5000\n', b'2,0,1250\n', b'2,1,5000\n']
        await tap(6)
        ring = lease(h)
        assert ring['content_id'] == 'RINGTONE'
        validator._observed = None
        await tap(7)
        await h.done(ring)
        assert enabled(h) == [1, 2, 3, 4, 5, 7] and not lease(h)
        assert wire.snapshot() == {7, 8, 11, 12, 15}
        await edge(0, False)
        await h.done()
        assert lease(h)['content_id'] == 'MENU_STORY_THEMES'
        assert 6 not in enabled(h)
        await edge(0, True)
        await advance(2.2)
        assert h.state is None and not wire.snapshot() and not lease(h)
        await tap(6, 5.2)
        await tap(3)
        assert enabled(h) == [1, 2, 3, 4, 5, 7] and not lease(h)
        assert wire.snapshot() == {7, 8, 11, 12, 15}
        assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize('missing', ['generator', 'validator'])
async def test_idle_receipt_changes_update_six_without_input_or_restarting_other_digits(tmp_path, missing, monkeypatch):
    async with silent_stories(tmp_path, missing) as (h, contract, observed):
        original = list(h.state.scene_menu_descriptor['items'])
        engine = h.app.led.exhibition_effects
        generation = engine.generation
        six = BUTTON_DIGIT_ELEMENTS[6][1]

        def no_catalogue_read():
            pytest.fail('breathing must not read or rebuild the story catalogue')

        async def advance(seconds):
            # The panel separately checks public story titles when inspected.
            with monkeypatch.context() as patch:
                patch.setattr('app.foundation.demo_story_catalog.load_catalog', no_catalogue_read)
                await h.harness.advance(seconds)

        await advance(.8)
        contract._observed = observed
        await advance(1.4)
        assert 6 in h.assert_menu_controls()['session']['enabled_buttons']
        assert six in actual_lit(h)
        assert 'Шесть — своя сказка.' in h.state.scene_menu_descriptor['spoken_text']
        contract._observed = None
        await advance(.65)
        assert 6 not in h.assert_menu_controls()['session']['enabled_buttons']
        assert 'Своя сказка сейчас недоступна.' in h.state.scene_menu_descriptor['spoken_text']
        await advance(1.4)
        assert actual_lit(h) == {BUTTON_DIGIT_ELEMENTS[n][1] for n in range(1, 6)}
        assert engine.generation == generation and not h.app._active_audio
        assert h.state.scene_menu_descriptor['items'] == original
        await h.key(5)
        assert h.state.pending_story_theme == original[4]['id']


@pytest.mark.asyncio
async def test_preflight_failure_and_released_page_cannot_stop_other_digits(tmp_path, monkeypatch):
    async with silent_stories(tmp_path) as (h, _, _):
        def broken_preflight(messages):
            raise RuntimeError('synthetic preflight failure')

        engine = h.app.led.exhibition_effects
        with monkeypatch.context() as patch:
            patch.setattr(h.app.bounded_s2s.llm, 'supports_story_request', broken_preflight)
            await h.harness.advance(2.2)
            assert 6 not in h.assert_menu_controls()['session']['enabled_buttons']
            assert actual_lit(h) == {7, 8, 11, 12, 15}
            assert engine.last_error is None
        await h.harness.advance(2.1)
        assert 6 in h.assert_menu_controls()['session']['enabled_buttons']
        # A late tick during release cannot recreate the old descriptor.
        h.state.scene_menu_descriptor = {}
        await h.harness.advance(2.1)
        assert not h.state.scene_menu_descriptor
        assert actual_lit(h) == {7, 8, 11, 12, 15}
        assert engine.last_error is None
