"""Actual native observer normalization with synthetic PowerShell receipts.
No Win32/PnP/USBIP invocation; Linux uses inert backend and ConfigMgr call doubles."""
import json
from pathlib import Path
import pytest
from deploy.clinical import upstream_pnp_actuator as a
from test_upstream_pnp_actuator import e,pre,restored,RAW

# Actual measured root, hub and three roles each had two aliases: one exact
# PCIROOT representation and one secondary path. Use fictional paths only.
ALIAS='ACPI(_SB_)#ACPI(PCI0)#ACPI(XHC_)#ACPI(RHUB)'
def aliases(canonical):return [canonical,ALIAS]
def raw_before(e):
    f=pre(e);f.update(old_hub_scope_ok=False,old_hub_location_paths=[],root_location_paths=[])
    t=f['target'];t.pop('parent_path_exact');t['parent_location_paths']=aliases(e.root_path)
    return f
def raw_returned(e):
    f=restored(e);f.update(old_hub_location_paths=aliases(e.hub_path),root_location_paths=aliases(e.root_path))
    for role in f['roles']:
        spec=next(s for s in e.roles if s.role==role['role'])
        if role['role'] in a.REQUIRED:
            role.pop('original_path_exact');role['original_location_paths']=aliases(spec.location_path)
    return f
def observe(monkeypatch,e,raw,*,leaf=True,read_ms=30,leaf_ms=20):
    clock=[100000];calls={'native':0,'leaf':[]}
    backend=object.__new__(a.NativeBackend);backend.e=e;backend.usbipd=Path('/synthetic/exact-usbipd')
    backend._identity=lambda: True
    backend._exe_pin=lambda path,pin: path==backend.usbipd and pin==e.usbipd_executable_sha256
    def native(body,env,timeout):
        assert body is a.NATIVE_OBSERVE
        assert json.loads(env['MISHKA_UPSTREAM_ENROLLMENT'])['target_hash']==e.target_hash
        assert env['MISHKA_UPSTREAM_USBIPD']==str(backend.usbipd) and timeout==18
        calls['native']+=1;clock[0]+=read_ms;return json.dumps(raw).encode('ascii')
    def live_leaf(instance):
        calls['leaf'].append(instance);clock[0]+=leaf_ms
        if isinstance(leaf,Exception):raise leaf
        return leaf
    backend._ps=native;backend._exact_live_leaf=live_leaf
    monkeypatch.setattr(a,'mono_ms',lambda:clock[0])
    result=backend.observe(e);assert calls['native']==1
    return result,clock[0],calls

def test_measured_two_alias_shape_accepts_exact_code43_parent_and_no_raw_alias_leak(monkeypatch,e):
    raw=raw_before(e);o,now,calls=observe(monkeypatch,e,raw)
    assert a.eligible(e,o,now)
    assert o.facts['target']['parent_path_exact'] is True and not calls['leaf']
    assert 'parent_location_paths' not in o.facts['target']
    assert 'root_location_paths' not in o.facts and 'old_hub_location_paths' not in o.facts
    assert raw['target']['parent_location_paths']==aliases(e.root_path)

def test_measured_two_alias_shape_accepts_only_exact_native_detached_original_children(monkeypatch,e):
    o,now,calls=observe(monkeypatch,e,raw_returned(e))
    assert a.enumerated(e,o,now) and not a.eligible(e,o,now)
    assert o.facts['old_hub_scope_ok'] is True and not calls['leaf']
    assert 'root_location_paths' not in o.facts and 'old_hub_location_paths' not in o.facts
    for r in o.facts['roles']:
        assert 'original_location_paths' not in r
        if r['role'] in a.REQUIRED:assert r['original_path_exact'] is True

@pytest.mark.parametrize('bad',['wrong','conflict','lower_duplicate','exact_duplicate','case_mismatch','only_alias','missing','malformed','oversize','scalar','null'])
def test_exact_parent_alias_fails_closed_no_leaf_or_new_authority(monkeypatch,e,bad):
    f=raw_before(e);t=f['target'];expected=e.root_path;t['target_children_known']=False
    vectors={'wrong':[expected+'#USB(7)',ALIAS],
        'conflict':[expected,'PCIROOT(1)#PCI(1A00)#USBROOT(0)',ALIAS],
        'lower_duplicate':[expected,expected.lower(),ALIAS],
        'exact_duplicate':[expected,expected],
        'case_mismatch':[expected.lower(),ALIAS],
        'only_alias':[ALIAS],'malformed':[expected,42],
        'oversize':[expected]+[f'ACPI({i})' for i in range(32)],'scalar':expected,'null':None}
    if bad=='missing':t.pop('parent_location_paths')
    else:t['parent_location_paths']=vectors[bad]
    o,now,calls=observe(monkeypatch,e,f)
    assert not a.eligible(e,o,now) and o.facts['target']['parent_path_exact'] is False
    assert not calls['leaf']

@pytest.mark.parametrize('where',['root','hub','role'])
@pytest.mark.parametrize('kind',['wrong','conflict','missing'])
def test_post_native_must_match_every_actual_canonical_path(monkeypatch,e,where,kind):
    f=raw_returned(e)
    if where=='root':part=f;field='root_location_paths';expected=e.root_path
    elif where=='hub':part=f;field='old_hub_location_paths';expected=e.hub_path
    else:
        part=next(r for r in f['roles'] if r['role']=='audio')
        field='original_location_paths';expected=next(r.location_path for r in e.roles if r.role=='audio')
    if kind=='missing':part.pop(field)
    else:part[field]=[expected+'#USB(7)',ALIAS] if kind=='wrong' else [expected,expected.lower(),ALIAS]
    o,now,calls=observe(monkeypatch,e,f)
    assert not a.enumerated(e,o,now) and not calls['leaf']

@pytest.mark.parametrize('changed',['foreign_hash','foreign_parent','foreign_container','foreign_child','foreign_role','old_hub','shared_target','no_parent_children','wrong_problem','bad_leaf_count','unknown_child_property','malformed_child_property'])
def test_optional_live_leaf_fallback_only_for_otherwise_exact_qualified_missing_property(monkeypatch,e,changed):
    f=raw_before(e);t=f['target'];t['target_children_known']=False
    if changed=='foreign_hash':t['instance_hash']='a'*64
    elif changed=='foreign_parent':t['parent_hash']='a'*64
    elif changed=='foreign_container':t['container_hash']='a'*64
    elif changed=='foreign_child':t['present_child_count']=1
    elif changed=='foreign_role':f['roles'][0]['present_count']=1
    elif changed=='old_hub':f['old_hub_present_count']=1
    elif changed=='shared_target':f['target_owned_or_shared_count']=1
    elif changed=='no_parent_children':t['parent_children_known']=False
    elif changed=='wrong_problem':t['problem']=42
    elif changed=='bad_leaf_count':t['present_child_count']=False
    elif changed=='unknown_child_property':t.pop('target_children_known')
    elif changed=='malformed_child_property':t['target_children_known']=1
    o,now,calls=observe(monkeypatch,e,f)
    assert not a.eligible(e,o,now) and not calls['leaf']

@pytest.mark.parametrize('leaf',[True,False,1,OSError('synthetic unavailable')])
def test_actual_observe_uses_bounded_positive_exact_leaf_only_when_children_property_absent(monkeypatch,e,leaf):
    f=raw_before(e);f['target']['target_children_known']=False
    o,now,calls=observe(monkeypatch,e,f,leaf=leaf)
    assert calls['leaf']==[RAW] and o.sampled_ms-o.started_ms==50
    assert o.facts['target']['target_children_known'] is (leaf is True)
    assert a.eligible(e,o,now) is (leaf is True)

@pytest.mark.parametrize('read_ms,leaf_ms,wanted_calls',[(3001,0,[]),(2990,20,[RAW])])
def test_stale_native_sample_cannot_be_refreshed_by_leaf_fallback(monkeypatch,e,read_ms,leaf_ms,wanted_calls):
    f=raw_before(e);f['target']['target_children_known']=False
    o,now,calls=observe(monkeypatch,e,f,read_ms=read_ms,leaf_ms=leaf_ms)
    assert calls['leaf']==wanted_calls and not a.eligible(e,o,now)

class Call:
    def __init__(self,fn):self.fn=fn
    def __call__(self,*args):return self.fn(*args)

@pytest.mark.parametrize('first,child,second,expected',[(0,0x0d,(0,7),True),(1,0x0d,(0,7),False),(0,0,(0,7),False),(0,1,(0,7),False),(0,0x0d,(1,7),False),(0,0x0d,(0,8),False)])
def test_cfgmgr_leaf_proof_requires_same_present_exact_node_before_after_and_no_child(first,child,second,expected):
    calls=[]
    class CM:pass
    cm=CM()
    def locate(out,instance,flags):
        assert instance==RAW and flags==0
        count=sum(c=='locate' for c in calls);calls.append('locate')
        code,node=(first,7) if count==0 else second
        out._obj.value=node;return code
    def get_child(out,node,flags):
        assert node.value==7 and flags==0
        calls.append('child');out._obj.value=99;return child
    cm.CM_Locate_DevNodeW=Call(locate);cm.CM_Get_Child=Call(get_child)
    assert a._cfgmgr_exact_live_leaf(RAW,cm) is expected
    assert calls==(['locate'] if first else ['locate','child'] if child!=0x0d else ['locate','child','locate'])

def test_invalid_instance_never_calls_cfgmgr():assert not a._cfgmgr_exact_live_leaf('FOREIGN',object())

@pytest.mark.parametrize('representation',['single','reverse'])
def test_exact_single_path_and_dual_alias_order_preserve_old_scope(monkeypatch,e,representation):
    raw=raw_before(e)
    raw['target']['parent_location_paths']=([e.root_path] if representation=='single' else list(reversed(aliases(e.root_path))))
    o,now,calls=observe(monkeypatch,e,raw)
    assert a.eligible(e,o,now) and not calls['leaf']

def test_supplied_old_boolean_without_path_array_is_not_identity(monkeypatch,e):
    raw=raw_before(e);t=raw['target'];t.pop('parent_location_paths');t['parent_path_exact']=True
    o,now,calls=observe(monkeypatch,e,raw)
    assert not a.eligible(e,o,now) and o.facts['target']['parent_path_exact'] is False
    assert not calls['leaf']
    raw=raw_returned(e);raw['old_hub_scope_ok']=False
    o,now,calls=observe(monkeypatch,e,raw)
    assert not a.enumerated(e,o,now) and o.facts['old_hub_scope_ok'] is False

def test_powershell_contract_exports_actual_path_arrays_to_production_normalizer():
    # Static wiring assertion, NOT PowerShell execution on Linux.
    s=a.NATIVE_OBSERVE
    assert '$hubPaths=@($hp.LocationPaths);$rootPaths=@($rp.LocationPaths)' in s
    assert 'old_hub_location_paths=$hubPaths;root_location_paths=$rootPaths' in s
    assert '$row.original_location_paths=@($p.LocationPaths)' in s
    assert 'parent_location_paths=@($p.LocationPaths)' in s
    assert "LocationPaths).Count -eq 1" not in s
    assert "target_children_known=$m.ContainsKey('Children')" in s

def test_exact_instance_unavailable_cfgmgr_api_denies():assert not a._cfgmgr_exact_live_leaf(RAW,object())
