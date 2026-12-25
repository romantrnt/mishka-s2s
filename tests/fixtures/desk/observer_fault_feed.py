"""Real producer on a synthetic incident/recovery pair, safe fixture only."""
import json,sys
from pathlib import Path
root=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(root),str(root/'tests')]
from test_desk_observer_age_projection import observer_fixture
from app.foundation.desk_telemetry import projection
from atlas_feed import fixture
out={}
for name,fault,identity in [('fault',True,'max_missing'),('healthy',False,'max_missing'),('max_ready',False,'max_ready'),('guest_only',False,'guest_only'),('unknown',False,'unknown'),('synthetic',False,'synthetic')]:
    sample=fixture(32)
    raw=projection(observer_fixture(fault,identity))
    for k in ('runtime','boot','mode','handset','usb','usb_host_recovery','identity','hid','writer','capture','led','sampled_unix'):
        sample['data'][k]=raw[k]
    sample['data']['schema']=1
    sample['fixture']=False
    out[name]=sample
print(json.dumps(out,allow_nan=False))
