"""Input-to-journal-to-operator UI attribution, with synthetic text only."""
from test_operator_episodes import clients, getop, hook, button
import asyncio, json, pytest
import subprocess
from pathlib import Path

async def journal(case):
    async with clients(journal=True) as (h,ctrl,op,guest):
        sim=(await ctrl.get('/stand/state')).json()['simulator']
        body={'action':'start','instance_id':sim['instance_id'],'epoch':sim['epoch'],
            'session_id':sim['session']['session_id'],'context_generation':sim['session']['context_generation']}
        assert (await ctrl.post('/stand/simulator/action',json=body)).status_code==200
        await hook(ctrl,'stand','up')
        await button(ctrl,6)
        text={0:'Мне трудно дышать',2:'Позови взрослого'}.get(case,'Мне нравится зелёный цвет')
        r=await ctrl.post('/stand/text',json={'session_id':'stand','text':text})
        assert r.status_code==200,r.status_code
        if case in (1,7):
            assert not (await getop(op))['alert']
            await button(ctrl,7)
            assert h.application.canonical_runtime.sessions['stand'].mode=='root_menu'
            await button(ctrl,5)
            assert (await getop(op))['alert']['kind']=='help_button'
            await button(ctrl,case)
        events=(await op.get('/stand/operator/session-journal')).json()
        signal=(await getop(op))['alert']
        assert (signal or {}).get('kind')=={0:'urgent_safety',2:'help_requested',1:'help_button',7:None}[case]
        return events
async def generate():
    samples={}
    for case in (1,7,0,2):samples[str(case)]=await journal(case)
    return samples


@pytest.mark.asyncio
async def test_real_journal_distinguishes_waiting_button_and_spoken_requests():
    repo_root = Path(__file__).resolve().parents[1]
    proof = repo_root / 'tests' / 'operator_journal_significance_regression.js'
    samples = await generate()
    result = subprocess.run(['node', str(proof), '--stdin'], cwd=repo_root,
        input=json.dumps(samples, ensure_ascii=False), text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
