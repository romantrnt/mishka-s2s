from __future__ import annotations
import copy
import hashlib
import json
from pathlib import Path
import subprocess
import xml.etree.ElementTree as ET
import pytest
from deploy.clinical import healer_standard_observer as o

OBS='S-1-5-21-1-2-3-1001';CORE='S-1-5-21-1-2-3-1002';SYS='S-1-5-18';ADMIN='S-1-5-32-544';OTHER='S-1-5-32-545'
WALL=1800000000000

def settings(**kw):
    p=dict(root=r'C:\ProgramData\MISHKA-Clinical-Observer-Standard',python=r'C:\Program Files\Python313\python.exe',observer_sid=OBS,core_sid=CORE,boot_sha='a'*64,source_sha='b'*64,python_sha='c'*64,channel_id='d'*64)
    return o.manifest(**{**p,**kw})

def token(**kw):
    return {**dict(sid=OBS,is_local=True,elevated=False,elevation_type=1,integrity=8192,session=0,primary=True,groups={'S-1-5-3':4,OTHER:7},privileges=['SeChangeNotifyPrivilege','SeShutdownPrivilege']),**kw}

@pytest.mark.parametrize('bad',[
    {'elevated':True},{'elevated':None},{'elevation_type':3},{'elevation_type':2},{'elevation_type':True},{'is_local':False},{'sid':CORE},
    {'integrity':12288},{'integrity':4096},{'session':1},{'primary':False},{'groups':{'S-1-5-3':4,ADMIN:0x10}},
    {'groups':{'S-1-5-3':4,ADMIN:4}},{'groups':{'S-1-5-3':4,'S-1-5-32-551':0x10}}, {'groups':{'S-1-5-3':0x14}},
    {'groups':{'S-1-5-4':4,'S-1-5-3':4}},{'groups':{OTHER:7}},{'privileges':['SeDebugPrivilege']},{'privileges':['SeImpersonatePrivilege']},
    {'privileges':['SeBackupPrivilege']},{'privileges':['SeTcbPrivilege']},{'privileges':['unknown']},
])
def test_exact_standard_batch_and_no_admin_even_deny_only(bad):
    assert o.token_reason(token(),OBS)=='standard_batch'
    assert o.token_reason(token(**bad),OBS)!='standard_batch'

@pytest.mark.parametrize('kw',[{'observer_sid':CORE},{'observer_sid':'S-1-5-19'},{'observer_sid':'S-1-5-21-1-2-3-500'},{'observer_sid':'S-1-5-21-9-8-7-1001'}, {'root':r'\\wsl.localhost\Ubuntu\folder'}, {'python':r'C:\Users\Someone\python.exe'}, {'python':r'C:\Temp\python.exe'}, {'python':r'Z:\x\..\python.exe'}, {'root':r'C:\ProgramData\Other'}])
def test_no_existing_owner_special_sid_or_unsafe_paths(kw):
    with pytest.raises(ValueError):settings(**kw)


def test_manifest_closed_types_exact_prelogin_boot_trigger_only():
    m=settings();assert o.valid_manifest(m)
    for key,v in [('v',True),('actuator_enabled',0),('actuator_enabled',True),('mode','repair'),('extra',True)]:assert not o.valid_manifest({**m,key:v})
    r=ET.fromstring(o.task_xml(m));n={'t':o.NS}
    q=lambda p:r.findtext(p,namespaces=n)
    assert len(r.find('t:Triggers',n))==1 and q('t:Triggers/t:BootTrigger/t:ExecutionTimeLimit')=='PT0S'
    assert q('t:Settings/t:ExecutionTimeLimit')=='PT0S' and q('t:Settings/t:MultipleInstancesPolicy')=='IgnoreNew'
    assert q('t:Principals/t:Principal/t:UserId')==OBS and q('t:Principals/t:Principal/t:LogonType')=='S4U' and q('t:Principals/t:Principal/t:RunLevel')=='LeastPrivilege'
    assert q('t:Settings/t:RestartOnFailure/t:Count')=='3' and q('t:Settings/t:RestartOnFailure/t:Interval')=='PT1M'
    assert '-I -S -B' in q('t:Actions/t:Exec/t:Arguments') and o.sha(o.canon(m)) in q('t:Actions/t:Exec/t:Arguments')
    assert 'wsl.exe' not in o.task_xml(m).decode('utf-16').lower()


def ace(who,mask,flags=0,access='allow'):return dict(sid=who,mask=mask,flags=flags,access=access)
def acl(*rules,owner=SYS,directory=True,reparse=False,dacl=True):return dict(owner=owner,directory=directory,reparse=reparse,dacl=dacl,rules=[ace(SYS,0x1f01ff),*rules])

@pytest.mark.parametrize('kind,valid', [('root',acl(ace(OBS,o.READ),ace(CORE,o.READ))),('source',acl(ace(OBS,o.READ),ace(CORE,o.READ))),('plan',acl(ace(OBS,o.READ),ace(CORE,o.READ))),('code',acl(ace(OBS,o.READ),directory=False)),('state',acl(ace(OBS,0x1301bf))),('request',acl(ace(OBS,0x1301bf),ace(CORE,o.READ))),('inbox',acl(ace(OBS,o.READ),ace(CORE,0x1301bf))),('receipt_file',acl(ace(OBS,o.READ),ace(CORE,0x1301bf),owner=CORE,directory=False)),('runtime',acl(ace(OTHER,o.READ))),('anchor',acl(ace(OTHER,o.READ|4),owner='trusted_installer'))])
def test_role_separated_real_mask_model(kind,valid):
    m=settings();assert o.acl_valid(valid,kind,m)
    assert not o.acl_valid({**valid,'reparse':True},kind,m)
    assert not o.acl_valid({**valid,'dacl':False},kind,m)
    assert not o.acl_valid({**valid,'owner':OTHER},kind,m)

@pytest.mark.parametrize('mask',[2,4,0x40,0x10000,0x40000,0x80000,0x10000000,0x40000000])
def test_observer_cannot_write_source_or_ingress(mask):
    assert not o.acl_valid(acl(ace(OBS,o.READ|mask),ace(CORE,o.READ)),'source',settings())
    assert not o.acl_valid(acl(ace(OBS,o.READ|mask),ace(CORE,0x1301bf)),'inbox',settings())

@pytest.mark.parametrize('mask',[0x40,0x10000,0x40000,0x80000,0x10000000,0x40000000])
def test_ancestor_outsider_cannot_replace(mask):
    assert not o.acl_valid(acl(ace(OTHER,o.READ|mask)),'anchor',settings())
    assert not o.acl_valid(acl(ace(OTHER,o.READ|mask,16)),'anchor',settings())


def test_no_shared_inbox_or_inherited_outsider_silent_access():
    assert not o.acl_valid(acl(ace(OBS,o.READ),ace(CORE,0x1301bf),ace(OTHER,o.READ,11)),'inbox',settings())
    assert not o.acl_valid(acl(ace(OBS,o.READ),ace(CORE,0x1301bf),ace(OTHER,1)),'inbox',settings())
    assert not o.acl_valid(acl(ace(OBS,o.READ),ace(CORE,0x1301bf),ace(OTHER,1,access='deny')),'inbox',settings())

@pytest.fixture(scope='session')
def rsa(tmp_path_factory):
    p=tmp_path_factory.mktemp('synthetic-rsa');keys={}
    for role in o.CHANNELS:
        f=p/(role+'.pem')
        subprocess.run(['openssl','genpkey','-algorithm','RSA','-pkeyopt','rsa_keygen_bits:3072','-out',str(f)],check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        mod=subprocess.check_output(['openssl','rsa','-in',str(f),'-noout','-modulus']).decode().strip().split('=',1)[1].lower()
        keys[role]=(mod,f)
    return keys


def guest(p='owned',api='ready'):
    return dict(process=p,api=api,roles={r:'ready' for r in o.ROLE_NAMES},active_visit=None)

def owner():return dict(wsl_listed='running',wsl_shell='unknown',usbipd='reachable',native_roles={r:'present' for r in ('hid','lighting','audio','rfid')})
def signed(p,key):
    raw=o.canon(p);sig=subprocess.check_output(['openssl','dgst','-sha256','-sign',str(key)],input=raw)
    return dict(payload=p,signature=sig.hex())

def channels(rsa):
    m=settings(guest_key=rsa['guest'][0],owner_native_key=rsa['owner_native'][0]);c=o.Channels(m,observer_epoch='1'*32);assert c.refresh(WALL,100,nonce='2'*64);return m,c


def payload(rsa,m,c,kind='guest',pub='3'*32,seq=1,t=1000,obs=None):
    p=o.receipt_payload(m,c.current,kind,pub,seq,WALL+t,0,obs if obs is not None else guest() if kind=='guest' else owner())
    return signed(p,rsa[kind][1])


def test_real_openssl_cross_check_guest_fresh_then_cache_no_fake_clear(rsa):
    m,c=channels(rsa);e=payload(rsa,m,c);assert c.accept('guest',e,WALL+1100)==('fresh',guest(),100)
    assert c.accept('guest',e,WALL+1200)==('cached',guest(),200)
    assert c.accept('guest',e,WALL+1000+o.RECEIPT_MS+1)==('invalid_or_stale',None,None)
    assert c.accept('owner_native',e,WALL+1200)==('invalid_or_stale',None,None)
    assert c.accept('owner_native',None,WALL+1200)==('missing_or_unreadable',None,None)
    n=payload(rsa,m,c,'owner_native');assert c.accept('owner_native',n,WALL+1200)==('fresh',owner(),200)


def test_no_false_positive_from_bad_signature_fields_key_or_wall(rsa):
    m,c=channels(rsa);e=payload(rsa,m,c)
    for altered in ({**e,'signature':'0'*768},{**e,'signature':'f'*768},{**e,'signature':e['signature'][:-2]}, {'payload':{**e['payload'],'v':True},'signature':e['signature']}, {'payload':{**e['payload'],'observation':{**guest(),'active_visit':True}},'signature':e['signature']},{**e,'extra':1}):
        assert o.verify_receipt(m,c.current,'guest',altered,WALL+1100) is None
    assert not o.rsa_verify(o.canon(e['payload']),e['signature'],rsa['owner_native'][0])
    assert o.verify_receipt(m,c.current,'guest',e,WALL+999) is None


def test_new_observer_epoch_and_clock_reject_replay(rsa):
    m,c=channels(rsa);e=payload(rsa,m,c);assert c.accept('guest',e,WALL+1100)[0]=='fresh'
    assert not c.refresh(WALL+2000,2100)
    assert c.refresh(WALL-100,2200,nonce='4'*64)
    assert c.accept('guest',e,WALL+1200)[0]=='invalid_or_stale'
    n=o.Channels(m,observer_epoch='5'*32);n.refresh(WALL,10,nonce='2'*64)
    assert n.accept('guest',e,WALL+1100)[0]=='invalid_or_stale'


def test_same_stamp_substitution_and_retired_publisher(rsa):
    m,c=channels(rsa);first=payload(rsa,m,c)
    assert c.accept('guest',first,WALL+1000)[0]=='fresh'
    alt=payload(rsa,m,c,obs={**guest(),'active_visit':True});assert c.accept('guest',alt,WALL+1001)[0]=='replayed'
    second=payload(rsa,m,c,seq=2,t=2000);assert c.accept('guest',second,WALL+2100)[0]=='fresh'
    assert c.accept('guest',first,WALL+2100)[0]=='replayed'
    third=payload(rsa,m,c,pub='4'*32,t=3000);assert c.accept('guest',third,WALL+3001)[0]=='fresh'
    assert c.accept('guest',second,WALL+3001)[0]=='previous'


def test_no_fake_guest_scope_assigned_for_foreign_or_missing_user():
    assert not o.observation_valid('guest',guest('absent'))
    assert not o.observation_valid('guest',{**guest(),'active_visit':False})
    assert not o.observation_valid('owner_native',{**owner(),'wsl_listed':'stopped','wsl_shell':'responsive'})
    m=settings();c=o.Channels(m);c.refresh(WALL,100)
    assert c.accept('guest',None,WALL+1)==('unenrolled',None,None)
    assert c.accept('owner_native',None,WALL+1)==('unenrolled',None,None)
    s=o.safe_status(1,WALL,100,dict(boot_task='running',scm=dict(state='running',checkpoint=0,wait_hint_ms=0)),('unenrolled',None,None),('unenrolled',None,None))
    assert s['readiness']=='not_attested' and s['actual_recovery_executor'] is False
    assert 'wsl_listed' not in json.dumps(s)


def boot_fixture():
    return f'<Task xmlns="{o.NS}"><Principals><Principal><LogonType>S4U</LogonType></Principal></Principals><Settings><MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy></Settings><Actions><Exec><Command>wsl.exe</Command></Exec></Actions></Task>'.encode()


def test_read_only_exact_boot_identity_and_numeric_state():
    raw=boot_fixture();commands=[];responses=iter([raw,b'4',raw])
    def run(argv,**kw):commands.append(argv);return next(responses)
    assert o.read_boot(o.sha(raw),run=run,base=r'C:\Windows\System32')=='running'
    assert len(commands)==3
    assert commands[0][1:]==['/query','/tn',o.BOOT,'/xml'] and commands[2]==commands[0]
    assert commands[1][1:4]==['-NoProfile','-NonInteractive','-EncodedCommand']
    assert all(not x[0].lower().endswith('wsl.exe') for x in commands)
    assert o.read_boot(o.sha(raw),run=lambda *args,**kw:None,base=r'C:\Windows\System32')=='unknown'
    assert o.read_boot('4'*64,run=lambda *args,**kw:raw,base=r'C:\Windows\System32')=='mismatch'


def test_native_child_deadline_returns_unknown_and_no_wsl_call():
    m=settings();a=[]
    def run(argv,**kw):a.append((argv,kw));return None
    s=o.native_sample(m,run=run)
    assert a[0][1]['timeout']==12 and 'native-sample' in a[0][0]
    assert s==dict(boot_task='unknown',scm=dict(state='unknown',checkpoint=None,wait_hint_ms=None))


def test_atomic_regular_only(tmp_path):
    o.atomic(tmp_path,o.STATUS,{'x':1});assert o.parse_json(o.file_bytes(tmp_path/o.STATUS))=={'x':1}
    (tmp_path/o.STATUS).unlink();(tmp_path/o.STATUS).symlink_to(tmp_path/'other')
    with pytest.raises(ValueError):o.atomic(tmp_path,o.STATUS,{'x':2})
    assert not (tmp_path/'other').exists()


def test_duplicate_json_and_nonfinite():
    for raw in (b'{"v":1,"v":2}',b'{"v":NaN}',b'{}'+b' '*o.MAX):
        with pytest.raises(ValueError):o.parse_json(raw)
