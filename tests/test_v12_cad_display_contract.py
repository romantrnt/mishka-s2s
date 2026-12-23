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
    # Inspect the actual minified map consumed by the CAD renderer, not an
    # incidental duplicate or a synthetic display fixture. Bindings may change
    # at each bundle build; find them via the renderer's data contract.
    start = source.index('className:"cad-diagram key-map "')
    frame = source[start:start+6000]
    used = re.search(r"\[[\w$,]+\]=([\w$]+)\[[\w$]+\]", frame)
    assert used, "CAD renderer must consume its logical channel map"
    assignment = re.search(r"(?:^|[,;])" + re.escape(used[1]) + r"=(\{[^{}]+\})", source)
    assert assignment
    values = {int(key): tuple(json.loads(raw)) for key, raw in
              re.findall(r"(\d+):(\[[\d,]+\])", assignment[1])}
    assert values == BUTTON_WAVE_ELEMENTS
    assert {item for value in values.values() for item in value} == set(range(18))
    # Manual cells must reference the actual address-to-button array in the
    # bundle, not advertise a guessed rank or optical verification.
    start = source.index('className:"manual-cell"')
    cell = source[start:start+1200]
    address = re.search(r"\+([\w$]+)\[[\w$]+\],\"data-channel\"", cell)
    assert address
    assignment = re.search(r"(?:^|[,;])" + re.escape(address[1]) + r"=(\[[\d,]+\])", source)
    assert assignment
    assert json.loads(assignment[1]) == [ELEMENT_TO_BUTTON[channel] for channel in range(18)]
    assert len(BUTTON_FILL_ELEMENTS) == len(BUTTON_DIGIT_ELEMENTS) == 7
    assert set(PICTOGRAM_ELEMENTS.values()).isdisjoint(COMPENSATION_ELEMENTS.values())
