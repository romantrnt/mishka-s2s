"""Actual HTTP only in explicitly isolated test namespace; no live stand."""
import http.server
import json
import os
from pathlib import Path
import sys
import threading
from types import SimpleNamespace
from deploy.clinical import healer_probe as probe

if os.environ.get("MISHKA_HEALER_ISOLATED")!="1":
    raise SystemExit("Require dedicated isolated network namespace.")

# Do not bind the Clinical port in the user's network namespace.
# bwrap --unshare-all supplies only isolated loopback.
ns=Path("/proc/self/ns/net").stat()
origin=os.environ.get("MISHKA_HEALER_ORIGIN_NETNS")
assert origin and origin!=f"{ns.st_dev}:{ns.st_ino}"
assert {r.split(":")[0].strip() for r in Path("/proc/net/dev").read_text().splitlines()[2:]}=={"lo"}
requests=[]
mode="normal"
class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def do_GET(self):
        requests.append((self.path,self.headers.get("x-stand-token")=="synthetic-only"))
        if self.headers.get("x-stand-token")!="synthetic-only":
            self.send_response(403);self.end_headers();return
        if mode=="redirect":
            self.send_response(302);self.send_header("Location","/should-not-be-requested");self.end_headers();return
        if self.path=="/live":
            body=b'{"live":true}'
        elif self.path=="/stand/health":
            body=json.dumps({"venue_context":"clinical","hardware_mode":"physical","status":"ready",
                "physical_hardware_ready":True,"software_runtime_usable":True,
                "usb_roles":{"hid":"present","lighting":"present","audio":"present","rfid":"present"},
                "hid":{"status":"active","physical_ready":True,"semantic_input_accepted":True},
                "lighting":{"status":"available"},"audio_input_ready":True,"audio_output_ready":True,
                "identity":{"reader_ready":True},"session":{"active":False,"generation":2},"handset":"down",
                "canonical_state":"idle","fake_private_canary":"synthetic-private-no-retention"}).encode()
        else:
            self.send_response(404);self.end_headers();return
        self.send_response(200);self.send_header("Content-Type","application/json")
        self.send_header("Content-Length",str(len(body)));self.end_headers();self.wfile.write(body)

server=http.server.ThreadingHTTPServer(("127.0.0.1",18025),Handler)
thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
try:
    boot=SimpleNamespace(profile=lambda:{"STAND_ACCESS_TOKEN":"synthetic-only"},
        _story_owner_id=lambda:(123,456,(1,2),(0,3)))
    value=probe.guest_probe(boot_module=boot)
    assert value["process"]=="owned" and value["api"]=="ready"
    assert value["active_visit"] is None and all(x=="ready" for x in value["roles"].values())
    assert "synthetic-private" not in json.dumps(value)
    assert requests==[("/live",True),("/stand/health",True)]
    assert probe.local_get("/stand/health","wrong-token")==("auth_failed",None)
    mode="redirect"
    assert probe.local_get("/live","synthetic-only")==("unreachable",None)
    assert all(x[0]!="/should-not-be-requested" for x in requests)
    try: probe.local_get("/ready","synthetic-only")
    except ValueError: pass
    else: raise AssertionError("ready endpoint allowed")
    assert len(requests)==4
    print("PASS actual isolated localhost HTTP: owned probe, two endpoints, auth denial, redirect denial, no /ready, no raw payload.")
finally:
    server.shutdown();server.server_close();thread.join(timeout=3)
