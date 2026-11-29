"""Repair decoder scope; providers and semantic decisions are explicit fixtures."""
import json
import pytest
from test_activity_request_gate import JSONModel, engine
from test_dialogue_initiatives import wire

PLAIN = json.dumps({'type':'say', 'text':'Предлагаю игру с огоньками: повтори мои огоньки, как в зеркале.'}, ensure_ascii=False)
REQUEST = 'Какую игру с огоньками ты можешь предложить?'


class SchemaModel(JSONModel):
    def __init__(self, second=None):
        super().__init__(); self.schemas = []; self.second = second
    async def stream_dialogue(self, messages, request_id, cancelled, *, response_schema):
        self.schemas.append(response_schema); self.calls.append(messages)
        branches = response_schema['oneOf']
        forced = len(branches) == 1 and branches[0]['properties']['type']['enum'] == ['say_initiative']
        if not forced:
            yield PLAIN
        else:
            yield self.second or wire('Хочешь сыграть в Повтори огоньки?', kind='game', target='repeat_pattern')


@pytest.mark.asyncio
async def test_unbound_game_retry_forces_only_current_game_offer_schema_before_pcm():
    e, c, _, tts = engine(structured=True); model = SchemaModel(); e.llm = model
    try:
        result = await e.run_text_turn(REQUEST, c)
        assert result.fallback_reason is None and result.initiative_offer.target == 'repeat_pattern'
        assert len(model.calls) == 2 and all(call[-1]['content'] == REQUEST for call in model.calls)
        assert len(model.schemas[0]['oneOf']) > 1
        branch, = model.schemas[1]['oneOf']
        fields = branch['properties']
        assert fields['type']['enum'] == ['say_initiative']
        assert fields['kind']['enum'] == ['game'] and fields['phase']['enum'] == ['offer']
        assert fields['answer']['enum'] == ['']
        from app.foundation.game_engine import IMMERSIVE_GAME_SPECS
        assert set(fields['target']['enum']) == {spec.game_id for spec in IMMERSIVE_GAME_SPECS if spec.available} | {'games'}
        assert not result.chunks and not tts.texts and not e.playback.played
        assert not result.initiative_offer.ready
    finally:
        await e.cancel_session(c.session_id)


@pytest.mark.asyncio
@pytest.mark.parametrize('second', [PLAIN,
    wire('Хочешь загадку?', kind='game', target='riddles'),
    wire('Начинаем игру.', kind='game', target='repeat_pattern'),
    wire('Хочешь шутку?', kind='joke', target='joke')])
async def test_forced_retry_never_accepts_another_plain_offer_wrong_target_or_kind(second):
    e, c, _, tts = engine(structured=True); model = SchemaModel(second); e.llm = model
    try:
        result = await e.run_text_turn(REQUEST, c)
        assert result.fallback_reason == 'provider_or_validation_failure'
        assert len(model.calls) == 2 and c.initiative is None and result.initiative_offer is None
        assert not result.chunks and not result.actions and not tts.texts and not e.playback.played
    finally:
        await e.cancel_session(c.session_id)


@pytest.mark.asyncio
async def test_forced_game_offer_still_requires_independent_semantic_validation():
    from app.foundation.validation import ValidationDecision
    seen = []
    class BlockProposal:
        async def validate(self, text, context=(), *, spoken_requirement=None):
            seen.append(spoken_requirement.instruction())
            return ValidationDecision('block', False, 'fixture_bad_proposal', 1., 'fixture')
    e, c, _, tts = engine(structured=True); model = SchemaModel(); e.llm = model
    e.response_validator.mini = BlockProposal()
    try:
        result = await e.run_text_turn(REQUEST, c)
        assert result.fallback_reason == 'provider_or_validation_failure' and len(model.calls) == 2
        assert seen and 'Trusted initiative contract data=' in seen[-1] and 'repeat_pattern' in seen[-1]
        assert c.initiative is None and not tts.texts and not e.playback.played
    finally:
        await e.cancel_session(c.session_id)


@pytest.mark.asyncio
async def test_forced_offer_schema_reaches_the_existing_ollama_wire(monkeypatch):
    from test_dialogue_json_contract import wire as ollama_wire, engine as ollama_engine, context
    def answer(request):
        branches = request['format']['oneOf']
        if len(branches) == 1 and branches[0]['properties']['type']['enum'] == ['say_initiative']:
            return wire('Хочешь сыграть в Повтори огоньки?', kind='game', target='repeat_pattern')
        return PLAIN
    requests = ollama_wire(monkeypatch, answer)
    e, c = ollama_engine(), context(band='6-7')
    try:
        result = await e.run_text_turn(REQUEST, c)
        assert len(requests) == 2 and result.initiative_offer.target == 'repeat_pattern'
        assert result.fallback_reason is None and not e.playback.played
        assert requests[0]['model'] == requests[1]['model']
        assert requests[0]['messages'][-1] == requests[1]['messages'][-1]
        assert len(requests[1]['format']['oneOf']) == 1
    finally:
        await e.cancel_session(c.session_id)
