"""Real producer on a synthetic incident/recovery pair, safe fixture only."""
import json,sys
from pathlib import Path
root=Path(__file__).resolve().parents[3]
sys.path[:0]=[str(root),str(root/'tests')]
from test_desk_observer_age_projection import observer_fixture
from app.foundation.desk_telemetry import projection
from atlas_feed import fixture
out={}
for name,fault in [('fault',True),('healthy',False)]:
    sample=fixture(32)
    raw=projection(observer_fixture(fault))
    for k in ('runtime','boot','mode','handset','usb','usb_host_recovery','hid','writer','capture','led','sampled_unix'):
        sample['data'][k]=raw[k]
    sample['data']['schema']=1
    sample['fixture']=False
    out[name]=sample
print(json.dumps(out,allow_nan=False))
