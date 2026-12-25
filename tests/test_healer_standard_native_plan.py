from __future__ import annotations
import base64,json,re,subprocess,sys,xml.etree.ElementTree as ET
from pathlib import Path
import pytest
from deploy.clinical import healer_standard_native_plan as p
from deploy.clinical import healer_standard_observer as o
OBS='S-1-5-21-1-2-3-1001';CORE='S-1-5-21-1-2-3-1002'

def m(**kw):
    return p.manifest(**{**dict(root=r'C:\ProgramData\MISHKA-Clinical-Observer-Standard-Native',powershell=r'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe',observer_sid=OBS,core_sid=CORE,boot_com_sha256='a'*64,powershell_sha256='b'*64),**kw})


def xml(v):
    r=ET.fromstring(p.task_xml(v));ns={'t':o.NS};return r,ns,lambda x:r.findtext(x,namespaces=ns)

@pytest.mark.parametrize('diagnostic',[False,True])
@pytest.mark.parametrize('obs,core',[(OBS,CORE),('S-1-5-21-4294967295-4294967295-4294967295-4294967294','S-1-5-21-4294967295-4294967295-4294967295-4294967293')])
def test_exact_inline_task_under_native_createprocess_bound(diagnostic,obs,core):
    v=m(diagnostic=diagnostic,observer_sid=obs,core_sid=core);r,n,q=xml(v)
    exe=q('t:Actions/t:Exec/t:Command');arg=q('t:Actions/t:Exec/t:Arguments')
    assert exe==v['powershell'];assert arg.split()[:3]==['-NoProfile','-NonInteractive','-EncodedCommand']
    assert len(arg.split())==4 and len(subprocess.list2cmdline([exe])+' '+arg)+1<=p.MAX_COMMAND<32767
    assert base64.b64decode(arg.split()[-1],validate=True).decode('utf-16-le')==p.render(v)
    assert q('t:Principals/t:Principal/t:UserId')==obs and q('t:Principals/t:Principal/t:LogonType')=='S4U' and q('t:Principals/t:Principal/t:RunLevel')=='LeastPrivilege'
    assert q('t:Settings/t:MultipleInstancesPolicy')=='IgnoreNew' and q('t:Settings/t:AllowHardTerminate')=='false'
    if diagnostic:
        assert len(r.find('t:Triggers',n))==0 and q('t:Settings/t:RestartOnFailure/t:Count') is None and q('t:Settings/t:ExecutionTimeLimit')=='PT1M'
        assert v['task']==p.PROBE
    else:
        assert len(r.find('t:Triggers',n))==1 and q('t:Triggers/t:BootTrigger/t:ExecutionTimeLimit')=='PT0S' and q('t:Settings/t:ExecutionTimeLimit')=='PT0S'
        assert q('t:Settings/t:RestartOnFailure/t:Count')=='3' and q('t:Settings/t:RestartOnFailure/t:Interval')=='PT1M';assert v['task']==p.TASK
    script=p.render(v)
    config=re.search(r"FromBase64String\('([A-Za-z0-9+/=]+)'\)\)\)",script).group(1)
    c=json.loads(base64.b64decode(config));assert c['observer_sid']==obs and c['diagnostic'] is diagnostic and c['boot_com_sha256']==v['boot_com_sha256'];assert 'core_sid' not in c
    assert script.count("$src=@'\n")==1 and script.count("$body=@'\n")==1
    assert script.count("\n'@\n")==2 and '__CS__' not in script and '__CONFIG__' not in script

@pytest.mark.parametrize('bad',[dict(observer_sid=CORE),dict(observer_sid='S-1-5-19'),dict(observer_sid='S-1-5-21-1-2-3-500'),dict(observer_sid='S-1-5-21-9-9-9-1001'),dict(root=r'\\wsl.localhost\Ubuntu\state'),dict(powershell=r'C:\Other\powershell.exe'),dict(diagnostic=0),dict(boot_com_sha256='bad')])
def test_actual_enrollment_shape_fails_closed(bad):
    with pytest.raises(ValueError):m(**bad)


def test_source_contains_only_read_native_api_not_actuators_or_policy_override():
    src=p.render(m());all_code=(src+p.CS).casefold()
    for forbidden in ('-executionpolicy','invoke-expression','start-scheduledtask','stop-scheduledtask','register-scheduledtask','unregister-scheduledtask','controlservice','startservice','stop-service','restart-service','wsl.exe','usbipd.exe','shutdown.exe','pnputil','net user','new-localuser','set-acl','restart-computer','loadfile'):
        assert forbidden not in all_code,forbidden
    for proof in ('[NativeObservation]::Num(20) -ne 0','[NativeObservation]::Num(18) -ne 1','[NativeObservation]::Num(12) -ne 0','S-1-16-8192','S-1-5-32-544','S-1-5-3','Get-AuthenticodeSignature','Get-FileHash','RawSecurityDescriptor','OpenSCManager(null,null,1)','OpenService(m,"WslService",4)','QueryServiceStatusEx','WaitForExit(12000)','OpenOrCreate','File]::Replace','actual_recovery_executor=$false','readiness=\'not_attested\'','status=\'unenrolled\''):
        assert proof in src,proof
    # The only Kill targets the exact Process object from Start, never a PID
    # search or a service/process command; both diagnostics are query-only.
    assert src.count('$p.Kill()')==1 and '$p=[Diagnostics.Process]::Start($si)' in src


def test_create_only_declaration_no_password_or_existing_task_acl_override():
    v=m();c=p.provisioning_contract(v);assert c['account_name']=='MishkaObserve' and len(c['account_name'])<=20
    assert c['create_only'] and c['standard_local'] and c['batch_logon_required'] and not c['interactive_login_required'] and not c['stored_task_password']
    assert c['root_acl']['allow'][OBS]=='read_execute' and c['state_acl']['allow'][OBS]=='modify_with_delete_child'
    assert c['root_acl']['protected'] and c['state_acl']['protected'] and c['native_actuator_enabled'] is False
    assert c['task_xml_sha256']==o.sha(p.task_xml(v)) and c['action_source_sha256']==o.sha(p.render(v).encode())
    assert 'unchanged' in c['boot_task_read_acl']


def test_offline_cli_outputs_exact_plan_not_execution(tmp_path):
    v=m(diagnostic=True);cfg=tmp_path/'manifest.json';cfg.write_bytes(o.canon(v));script=Path(p.__file__)
    command=[sys.executable,'-B',str(script),'--manifest',str(cfg),'--manifest-sha256',o.sha(cfg.read_bytes())]
    result=subprocess.run(command,capture_output=True,check=True);assert result.stdout==p.task_xml(v)
    command[-1]='e'*64;r=subprocess.run(command,capture_output=True);assert r.returncode==24 and not r.stdout
    cfg.write_bytes(o.canon({**v,'actuator_enabled':True}));command[-1]=o.sha(cfg.read_bytes());r=subprocess.run(command,capture_output=True);assert r.returncode==24 and not r.stdout
