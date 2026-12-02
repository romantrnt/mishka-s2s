"""Private journal endpoint: operator credential and active visit only."""
import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.foundation.config import Settings
from app.foundation.stand import create_stand_app

TOKEN = 'synthetic_journal_operator_' + 'b' * 40
PATH = '/stand/operator/session-journal'


@pytest.mark.asyncio
@pytest.mark.parametrize('token', ['', TOKEN])
async def test_journal_endpoint_fails_closed_even_without_configured_token(token):
    api = create_stand_app(Settings(profile='mock', stand_access_token=token))
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://stand') as client:
            for headers in ({}, {'x-stand-token': 'wrong'}):
                denied = await client.get(PATH, headers=headers)
                assert denied.status_code == (401 if token else 503)
                assert 'events' not in denied.json()
            assert (await client.get(PATH + '?token=' + TOKEN)).status_code == (401 if token else 503)
            if token:
                ok = await client.get(PATH, headers={'x-stand-token': token})
                assert ok.status_code == 200 and ok.json()['mode'] == 'off'
                assert ok.json()['events'] == []
                assert ok.headers['cache-control'] == 'no-store'
                assert (await client.post(PATH, headers={'x-stand-token': token})).status_code == 405
    finally:
        await api.state.stand.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize('mode', ['session', 'file'])
async def test_journal_only_operator_endpoint_not_child_snapshots(tmp_path, mode, caplog):
    directory = tmp_path / 'private-events'
    api = create_stand_app(Settings(profile='mock', stand_access_token=TOKEN,
        session_journal_mode=mode, dialogue_journal_dir=str(directory)))
    stand, canary = api.state.stand, 'Вымышленная реплика <b>только оператору</b>'
    app = stand.application
    try:
        app._journal_emit(stand.active_session_id, {'kind': 'input', 'source': 'text', 'text': canary}, create=True)
        if app._journal_jobs:
            await asyncio.gather(*tuple(app._journal_jobs))
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api), base_url='http://stand',
                                    headers={'x-stand-token': TOKEN}) as client:
            result = (await client.get(PATH)).json()
            assert result['mode'] == mode
            assert any(row.get('text') == canary for row in result['events'])
            for public in ('/stand/state', '/stand/diagnostics', '/stand/operator'):
                assert canary not in (await client.get(public)).text
            if mode == 'file':
                rows = [json.loads(line) for path in directory.glob('*.jsonl') for line in path.read_text().splitlines()]
                assert result['events'] == rows
            else:
                assert not directory.exists()
            app._end_journal_visit(stand.active_session_id)
            cleared = (await client.get(PATH)).json()
            assert cleared['events'] == [] and cleared['visit_id'] is None
        assert canary not in caplog.text
    finally:
        await stand.aclose()


@pytest.mark.asyncio
async def test_operator_snapshot_inflight_end_cannot_return_previous_visit(tmp_path):
    import threading
    api=create_stand_app(Settings(profile='mock',stand_access_token=TOKEN,
        session_journal_mode='session',dialogue_journal_dir=str(tmp_path/'journal')))
    stand=api.state.stand;app=stand.application;sid=stand.active_session_id
    entered,release=threading.Event(),threading.Event()
    app._journal_emit(sid,{'kind':'input','source':'text','text':'Предыдущий вымышленный посетитель'},create=True)
    original=app._journal_snapshot
    def blocked(session_id):
        captured=original(session_id);entered.set();assert release.wait(5)
        return captured
    app._journal_snapshot=blocked
    pending=None
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=api),base_url='http://stand',headers={'x-stand-token':TOKEN})as client:
            pending=asyncio.create_task(client.get(PATH))
            assert await asyncio.to_thread(entered.wait,3)
            app._end_journal_visit(sid);app._journal_visit(sid)
            release.set();result=(await pending).json()
            assert result['events']==[] and result['visit_id']is None
            assert 'Предыдущий'not in json.dumps(result,ensure_ascii=False)
    finally:
        release.set()
        if pending:await asyncio.gather(pending,return_exceptions=True)
        await stand.aclose()
