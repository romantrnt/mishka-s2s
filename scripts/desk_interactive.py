"""Start the independent observer only from an explicitly interactive, installed WSL stand."""
import os
from pathlib import Path
import pwd
import subprocess

ROOT = Path('/home/server/mishka-clinical')


def open_for_local_start(root, *, environ=None, console=None, user=None, spawn=None):
    environ = os.environ if environ is None else environ
    # The scheduled Boot uses private files for stdout/stderr. An SSH maintenance shell
    # or developer/simulator clone must never open the user's desktop.
    if (root != ROOT or environ.get('WSL_DISTRO_NAME') != 'Ubuntu-24.04'
            or not environ.get('WSL_INTEROP') or environ.get('SSH_TTY') or environ.get('SSH_CONNECTION')
            or environ.get('MISHKA_NO_ENGINEERING_WINDOW') == '1'
            or not (os.isatty(1) if console is None else console)):
        return False
    try:
        if (pwd.getpwuid(os.geteuid()).pw_name if user is None else user) != 'server':
            return False
        # The broker independently verifies the installed profile. Do not copy the
        # service's environment, loaded credentials, inherited lock, or terminal.
        env = {k: environ[k] for k in ('LANG','LC_ALL','WSL_DISTRO_NAME','WSL_INTEROP','WSL2_GUI_APPS_ENABLED')
               if k in environ}
        env.update(HOME='/home/server', USER='server', PATH='/usr/bin:/bin')
        (subprocess.Popen if spawn is None else spawn)(
            ['/usr/bin/python3','-B',str(root/'scripts/desk_web/broker.py'),'--installed','--automatic'],
            cwd=root, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True, close_fds=True)
    except (OSError, KeyError, ValueError):
        return False
    return True
