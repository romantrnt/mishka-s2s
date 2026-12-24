"""Read only the approved private clinical schematic, never expose the asset directory.

The exact production CAD paths are retained with the private display kit on the stand.
No source images, STEP, housing model, filesystem path or source checksum is exported.
"""
from pathlib import Path
import math
import json
import re

CAD_ROOT = Path(__file__).resolve().parents[2] / "app" / "foundation" / "console"
FIXED_PATHS = ('bed','receiver',*(f'key{i}' for i in range(1,8)))
_PATH = re.compile(r"[MmLlHhVvCcSsQqTtAaZz0-9.,+\-\s]+")
_COLOR = re.compile(r"#[a-fA-F0-9]{6}")

def _json(path):
    if path.stat().st_size>131072: raise ValueError("geometry limit")
    with path.open('rb') as f:
        raw = f.read(131073)
    if len(raw)>131072: raise ValueError("geometry limit")
    return json.loads(raw)

def _path(v,nullable=False):
    if nullable and not v: return None
    if not isinstance(v,str) or not v or len(v)>65536 or not _PATH.fullmatch(v):
        raise ValueError("invalid path")
    return v

def load_geometry(root=CAD_ROOT):
    """Fixed names and schema, bounded on disk. Returns None if kit absent/incompatible."""
    try:
        outline,art=_json(root/'cad-outline.json'),_json(root/'key-artwork.json')
        paths={name:_path(outline['paths'][name]) for name in FIXED_PATHS}
        keys={}
        for i in range(1,8):
            ref=art['keys'][str(i)];b=ref['bbox']
            if not isinstance(b,list) or len(b)!=4 or not all(type(v) in (float,int) and math.isfinite(v) and abs(v)<=100000 for v in b) or min(b[2:])<=0:raise ValueError("invalid bbox")
            color=ref['color']
            if not isinstance(color,str) or not _COLOR.fullmatch(color):raise ValueError("invalid color")
            keys[str(i)]={'bbox':b,'color':color,'digit':_path(ref['digit']),'emblem':_path(ref.get('emblem'),True)}
        return {'schema':1,'paths':paths,'keys':keys}
    except (OSError,ValueError,TypeError,KeyError,AttributeError):
        return None
