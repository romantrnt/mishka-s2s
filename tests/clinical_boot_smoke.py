"""Standalone launch test. Temporary root, synthetic settings, no native devices."""
import os, pathlib, socket, subprocess, tempfile, shutil, sys
src=pathlib.Path(__file__).resolve().parents[1]
with tempfile.TemporaryDirectory(dir=None) as td:
 root=pathlib.Path(td)
 for f in ['.venv','content','assets']:
  (root/f).symlink_to(sys.prefix if f == '.venv' and not (src/f).exists() else src/f)
 for f in ['scripts/run_stand.py','start.sh','start-simulator.sh']:
  (root/f).parent.mkdir(exist_ok=True)
  shutil.copy2(src/f,root/f)
 shutil.copytree(src/'app',root/'app')
 (root/'sitecustomize.py').write_text("""
import sys,os
if sys.argv[0].endswith('run_stand.py'):
    import uvicorn
    from pathlib import Path
    from app.foundation import clinical_usb,stand
    usb=clinical_usb.ClinicalUSB
    clinical_usb.ClinicalUSB=lambda settings:usb(settings,sys=Path("fixture/sys"),dev=Path("fixture/dev"))
    def forbidden(*args,**kwargs):
        raise AssertionError("hardware access forbidden")
    stand._calibrate_usb_audio_mixer=forbidden
    stand.SerialLightingAdapter=forbidden
    stand.KeyboardHIDInputAdapter.open=forbidden
    sys.modules['sounddevice']=None
    def offline(name,args):
        if name in ('socket.connect','socket.getaddrinfo'):
            raise OSError("external network disabled")
    sys.addaudithook(offline)
    def smoke(app,host,port,**kw):
        from fastapi.testclient import TestClient
        from app.foundation.config import Settings
        settings=Settings.from_env()
        assert settings.venue_context==os.getenv("MISHKA_VENUE_CONTEXT")=="clinical"
        assert settings.runtime_mode=="clinical" and settings.profile=="mock" and settings.hardware_mode==os.environ['QA_MODE'] and host=='127.0.0.1'
        assert port not in {18024,18025,19444}
        with TestClient(app) as c:
            headers={"x-stand-token":"test-only-clinical"}
            h=c.get('/stand/health',headers=headers)
            assert h.status_code == 200, h.status_code
            assert h.json()['venue_context']=='clinical'
            if settings.hardware_mode=="physical":
                assert h.json()["status"]=="degraded" and not h.json()["phone_connected"]
                assert h.json()["audio"]["status"]=="unavailable"
                assert h.json()["usb_roles"]["hid"]=="missing_or_unapproved"
                ready=c.get("/ready",headers=headers)
                assert ready.status_code==503 and not ready.json()["guest_ready"]
                assert c.get("/stand/operator",headers=headers).json()["health"]["audio"]=="unavailable"
            for path in ['/console','/console/operator']:
                resp=c.get(path,headers=headers)
                assert resp.status_code==200,(path,resp.status_code)
                assert 'phone-venue-context' not in resp.text and 'Крокус' not in resp.text
            assert c.post('/stand/operator/venue-context',headers=headers,json={'venue_context':'exhibition'}).status_code==422
            print("SYNTHETIC_BOOT_OK")
    uvicorn.run=smoke
""")
 for launcher,mode in [('./start.sh','simulator'),('./start-simulator.sh','simulator'),('./start.sh','physical')]:
  with socket.socket() as s:
   s.bind(('127.0.0.1',0))
   port=s.getsockname()[1]
  (root/'.env').write_text(f'MISHKA_PROFILE=mock\nMISHKA_HARDWARE_MODE={mode}\nMISHKA_USB_BEST_EFFORT=true\nMISHKA_ALLOW_DEGRADED_HARDWARE=true\nMISHKA_RUNTIME_MODE=clinical\nMISHKA_VENUE_CONTEXT=exhibition\nMISHKA_IDENTITY_MODE=guest_only\nMISHKA_PORT={port}\nMISHKA_ALLOW_NONCANONICAL_PORT=1\nMISHKA_HOST=127.0.0.1\nMISHKA_USB_IDS=\nSTAND_ACCESS_TOKEN=test-only-clinical\nNO_VOICE_RECORDING=true\nMISHKA_OFFLINE_MODE=true\n')
  (root/'.env').chmod(0o600)
  env={'QA_MODE':mode,'PATH':os.environ['PATH'],'HOME':str(root),'PYTHONPATH':str(root),'PYTHONDONTWRITEBYTECODE':'1','CUDA_VISIBLE_DEVICES':'','OPENBLAS_NUM_THREADS':'1','OMP_NUM_THREADS':'1'}
  r=subprocess.run([launcher],cwd=root,env=env,capture_output=True,text=True,timeout=35)
  print(launcher,mode, r.returncode,'SYNTHETIC_BOOT_OK' in r.stdout)
  if r.returncode or 'SYNTHETIC_BOOT_OK' not in r.stdout:
   raise SystemExit('Synthetic boot failed: '+r.stderr[-700:])
