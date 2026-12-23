"""Private display-kit data contract; public source builds can safely skip it."""
import json
from pathlib import Path
import re

import pytest

from app.foundation.lighting import (
    BUTTON_WAVE_ELEMENTS, ELEMENT_TO_BUTTON, BUTTON_FILL_ELEMENTS, BUTTON_DIGIT_ELEMENTS,
    PICTOGRAM_ELEMENTS, COMPENSATION_ELEMENTS,
)


def test_installed_private_cad_bundle_uses_canonical_address_map():
    root = Path(__file__).parents[1] / "app" / "foundation" / "console"
    from app.foundation.console_editions import v12_available
    if not v12_available(root):
        pytest.skip("optional private V12 display kit not installed")
    source = (root / "clinic.js").read_text(encoding="utf-8")
    # Resolve the bindings at their renderer call sites. Newer artwork kits
    # share one renderer between the CAD diagram and the photographic plate;
    # older V12 kits consume the map inline in the CAD renderer.
    start = source.index('className:"cad-diagram key-map "')
    frame = source[start:start+6000]
    shared = 'className:"key-art "' in source
    if shared:
        cad_call = re.search(r'createElement\(([\w$]+),\{[^{}]*className:"mapped-key"', frame)
        assert cad_call, "CAD must render keys through KeyArtwork"
        start = source.index('className:"station-plate"')
        plate = source[start:start+1400]
        plate_call = re.search(r'createElement\(([\w$]+),\{className:"station-key",keyId:', plate)
        assert plate_call and plate_call[1] == cad_call[1], "station must use the same KeyArtwork"
        renderer = re.search(r'function ' + re.escape(cad_call[1]) +
                             r'\(\{keyId:([\w$]+),[^{}]*\}\)\{', source)
        assert renderer
        # The next top-level function begins immediately after the minified
        # renderer. The destructuring must be indexed by its own keyId.
        end = source.index('function ', renderer.end())
        artwork = source[renderer.end():end]
        used = re.search(r'\[([\w$]+),([\w$]+),([\w$]+),([\w$]+)\]='
                         r'([\w$]+)\[' + re.escape(renderer[1]) + r'\]', artwork)
        assert used, "KeyArtwork must consume the canonical ordered four-role map"
        cap, digit, emblem, comp, map_name = used.groups()
        assert re.search(r'className:"key-art-cap "[^{}]*,"data-channel":' + re.escape(cap) + r',', artwork)
        mark = re.search(r'([\w$]+)=\(([\w$]+),([\w$]+),[\w$]+\)=>[^{}]*createElement\("path",'
                         r'\{className:"key-art-mark "\+\2,[^{}]*"data-channel":\3,', artwork)
        assert mark, "digit/emblem marker must forward its supplied channel"
        assert f'{mark[1]}("cad-numeral",{digit},' in artwork
        assert f'{mark[1]}("cad-glyph",{emblem},' in artwork
        assert re.search(r'className:"art-comp"[^{}]*,"data-channel":' + re.escape(comp) + r',', artwork)
    else:
        used = re.search(r"\[[\w$,]+\]=([\w$]+)\[[\w$]+\]", frame)
        assert used, "CAD renderer must consume its logical channel map"
        map_name = used[1]
    assignment = re.search(r"(?:^|[,;]|\bvar )" + re.escape(map_name) + r"=(\{[^{}]+\})", source)
    assert assignment
    values = {int(key): tuple(json.loads(raw)) for key, raw in
              re.findall(r"(\d+):(\[[\d,]+\])", assignment[1])}
    assert values == BUTTON_WAVE_ELEMENTS
    assert sorted(item for value in values.values() for item in value) == list(range(18))
    for key, channels in values.items():
        assert channels[:2] == BUTTON_DIGIT_ELEMENTS[key]
        assert channels[0] == BUTTON_FILL_ELEMENTS[key]
        assert channels[2:] == ((PICTOGRAM_ELEMENTS[key], COMPENSATION_ELEMENTS[key])
                                if key in PICTOGRAM_ELEMENTS else ())
    # Manual cells must reference the actual address-to-button array in the
    # bundle, not advertise a guessed rank or optical verification.
    start = source.index('className:"manual-cell"')
    cell = source[start:start+1200]
    address = re.search(r"\+([\w$]+)\[([\w$]+)\],\"data-channel\":\2", cell)
    assert address
    if shared:
        array = re.search(r'(?:^|[,;])' + re.escape(address[1]) +
                          r'=Array\.from\(\{length:18\},\([\w$]+,([\w$]+)\)=>'
                          r'([\w$]+)\[\1\]\)', source)
        assert array, "manual array must enumerate the inverse map by address"
        inverse = re.search(r'(?:^|[,;])' + re.escape(array[2]) +
                            r'=Object\.fromEntries\(Object\.entries\(' + re.escape(map_name) +
                            r'\)\.flatMap\(\(\[([\w$]+),([\w$]+)\]\)=>'
                            r'\2\.map\(([\w$]+)=>\[\3,\+\1\]\)\)\)', source)
        assert inverse, "manual inverse must be derived from the exact renderer map"
        actual = {channel: button for button, channels in values.items() for channel in channels}
        assert [actual[channel] for channel in range(18)] == [ELEMENT_TO_BUTTON[channel] for channel in range(18)]
    else:
        assignment = re.search(r"(?:^|[,;])" + re.escape(address[1]) + r"=(\[[\d,]+\])", source)
        assert assignment
        assert json.loads(assignment[1]) == [ELEMENT_TO_BUTTON[channel] for channel in range(18)]
    assert len(BUTTON_FILL_ELEMENTS) == len(BUTTON_DIGIT_ELEMENTS) == 7
    assert set(PICTOGRAM_ELEMENTS.values()).isdisjoint(COMPENSATION_ELEMENTS.values())
