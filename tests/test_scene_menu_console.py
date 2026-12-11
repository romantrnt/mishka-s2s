"""Exercise the actual console renderer with canonical descriptor pages."""
import json
import shutil
import subprocess
from pathlib import Path
import pytest
from test_menu_content import manifest
from app.foundation.menu_content import build_menu_page
from app.foundation.game_engine import IMMERSIVE_GAME_SPECS
from test_panel_session_actions import PanelStand

@pytest.mark.parametrize('scene',['fixed_story_menu','game_menu'])
def test_console_renders_each_real_descriptor_page(scene):
    node=shutil.which('node')
    if not node:pytest.skip('Node required for actual console renderer')
    source=Path('app/foundation/console/console.js').read_text()
    function=(source[source.index('function interactionActive('):source.index('function sessionActionIsCurrent(')]
        + source[source.index('function interactionGuide('):source.index('\nfunction enqueuePCM(')])
    first=build_menu_page(scene,'3-5',stories=manifest(),game_specs=IMMERSIVE_GAME_SPECS)
    for index in range(first.page_count):
        page=build_menu_page(scene,'3-5',index,stories=manifest(),game_specs=IMMERSIVE_GAME_SPECS)
        state={'session':{'state':'ACTIVE','node':scene,'handset_up':True},'canonical_state':{'mode':scene,'scene_menu_descriptor':page.as_dict()}}
        script='const mic=null,micStarting=false,audioRetry=null; const microphoneAccepting=()=>false; const elements={}; const $=id=>elements[id]??=( {dataset:{}} ); const document={querySelector:()=>null}; const buttonLegendSummary=()=>"root";\n'+function+'\nupdateGuide('+json.dumps(state)+',{}); console.log(JSON.stringify(elements));'
        rendered=json.loads(subprocess.check_output([node,'-e',script],text=True))
        output=rendered['guide-text']['textContent']
        for item in page.items:assert f'{item.slot} — {item.title}' in output
        assert ('5 — помощь' in output) == (5 in page.buttons and not any(item.slot == 5 for item in page.items))
        assert ('6 — следующие варианты' in output) == (6 in page.buttons)
        assert 'Чтобы вернуться, нажми стрелочку' in output


@pytest.mark.asyncio
async def test_story_guide_keeps_one_actual_public_set_before_and_after_topic_question(tmp_path, monkeypatch):
    node=shutil.which('node')
    if not node:pytest.skip('Node required for actual console renderer')
    from app.foundation.personal_story import PersonalStoryService
    monkeypatch.setattr(PersonalStoryService, 'capable', lambda self: True)
    h=PanelStand(tmp_path)
    try:
        await h.control('start')
        await h.menu()
        await h.stand.inject('handset',{'state':'up'},'stand')
        while h.state.active_audio_id:await h.done()
        await h.key(3)
        h.state.display_name='PRIVATE_NAME_SENTINEL'
        h.state.interests=['PRIVATE_INTEREST_SENTINEL']
        source=Path('app/foundation/console/console.js').read_text()
        function=(source[source.index('function interactionActive('):source.index('function sessionActionIsCurrent(')]
            + source[source.index('function interactionGuide('):source.index('\nfunction enqueuePCM(')])
        for question in (False,True):
            internal=h.state.scene_menu_descriptor
            assert internal['page']==0 and internal['page_count']==1
            spoken=internal['spoken_text']
            internal['spoken_text']='PRIVATE_SPOKEN_SENTINEL'
            panel=h.stand.panel_snapshot()
            page=panel['canonical_state']['scene_menu_descriptor']
            assert page['page']==0 and page['page_count']==1
            assert set(page)=={'scene','items','buttons','page','page_count'}
            assert all(set(item)=={'slot','title'} for item in page['items'])
            assert 'PRIVATE_' not in json.dumps(panel,ensure_ascii=False)
            script='const mic=null,micStarting=false,audioRetry=null; const microphoneAccepting=()=>false; const elements={}; const $=id=>elements[id]??=( {dataset:{}} ); const document={querySelector:()=>null}; const buttonLegendSummary=()=>"root";\n'+function+'\nupdateGuide('+json.dumps(panel)+',{}); console.log(JSON.stringify(elements));'
            rendered=json.loads(subprocess.check_output([node,'-e',script],text=True))
            output=rendered['guide-text']['textContent']
            assert '6 — своя сказка' in output
            assert 'Готовые истории' not in output and 'Придумать новую' not in output
            if question: assert h.state.substate == 'individual_story_topic'
            internal['spoken_text']=spoken
            if not question: await h.key(6)
    finally:await h.close()
