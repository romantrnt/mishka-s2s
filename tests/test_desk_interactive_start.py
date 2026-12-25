import os
from pathlib import Path
import subprocess
import pytest
from scripts.desk_interactive import ROOT, open_for_local_start


def start(*, root=ROOT, console=True, user='server', extra=None, fail=False):
    captured=[]
    def spawn(args, **opts):
        captured.append((args, opts))
        if fail: raise OSError()
    env={'WSL_DISTRO_NAME':'Ubuntu-24.04','WSL_INTEROP':'/run/WSL/unit','LANG':'C.UTF-8',
         'STAND_ACCESS_TOKEN':'not-forwarded','SYNTHETIC_PERSON':'not-forwarded','WSLENV':'private/u'}
    env.update(extra or {})
    return open_for_local_start(root,environ=env,console=console,user=user,spawn=spawn),captured


def test_foreground_start_opens_read_only_private_broker_without_secrets_or_control_fds():
    opened, calls=start();assert opened and len(calls)==1
    args,opts=calls[0]
    assert args==['/usr/bin/python3','-B',str(ROOT/'scripts/desk_web/broker.py'),'--installed','--automatic']
    assert opts['stdin']==opts['stdout']==opts['stderr']==subprocess.DEVNULL
    assert opts['close_fds'] and opts['start_new_session'] and opts['cwd']==ROOT
    assert opts['env']=={'WSL_DISTRO_NAME':'Ubuntu-24.04','WSL_INTEROP':'/run/WSL/unit','LANG':'C.UTF-8',
                         'HOME':'/home/server','USER':'server','PATH':'/usr/bin:/bin'}


@pytest.mark.parametrize('kw',[{'console':False},{'root':Path('/home/server/ag-mishka')},{'user':'root'},
        {'extra':{'WSL_INTEROP':''}},{'extra':{'WSL_DISTRO_NAME':'other'}},
        {'extra':{'SSH_TTY':'/dev/pts/1'}},{'extra':{'SSH_CONNECTION':'fixture'}},
        {'extra':{'MISHKA_NO_ENGINEERING_WINDOW':'1'}}])
def test_headless_remote_rollback_and_opt_out_never_open_desktop(kw):
    assert start(**kw)==(False,[])


def test_window_launch_failure_is_not_service_failure():
    actual,calls=start(fail=True); assert actual is False and len(calls)==1


def test_start_script_opens_only_after_preconditions_and_before_server_exec():
    s=(Path(__file__).resolve().parents[1]/'start.sh').read_text()
    assert s.index('probe.bind(')<s.index('usb_report = attach_wsl_usb(')<s.index('physical.pid')<s.index('open_for_local_start(root)')<s.index('os.execve(python')
