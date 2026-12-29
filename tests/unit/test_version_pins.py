"""Versions named in the docs, the examples and deploy/ are the newest release's."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "version_pins.py"
spec = importlib.util.spec_from_file_location("version_pins", SCRIPT)
assert spec is not None and spec.loader is not None
pins = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pins)


def test_no_pin_is_behind_the_newest_release():
    assert not pins.stale(), "run `python scripts/version_pins.py`"


def test_every_kind_of_pin_moves_and_nothing_else_does():
    old = (
        'uvx hillab@0.9.0 submit; pip install "hillab[hardware]==0.9.0" hillab==0.9.0\n'
        'hillab_version: "0.9.0"\n'
        "ghcr.io/hillab-dev/hillab:0.9 and :latest  # better: a version, such as :0.9\n"
        "raw.githubusercontent.com/hillab-dev/hillab/v0.9.0/deploy/compose.yaml\n"
        "ghcr.io/hillab-dev/hillab:0.9.1, hillab 0.9.0 added this, numpy==0.9.0\n"
    )
    assert pins.moved(old, "1.2.3") == (
        'uvx hillab@1.2.3 submit; pip install "hillab[hardware]==1.2.3" hillab==1.2.3\n'
        'hillab_version: "1.2.3"\n'
        "ghcr.io/hillab-dev/hillab:1.2 and :latest  # better: a version, such as :1.2\n"
        "raw.githubusercontent.com/hillab-dev/hillab/v1.2.3/deploy/compose.yaml\n"
        "ghcr.io/hillab-dev/hillab:0.9.1, hillab 0.9.0 added this, numpy==0.9.0\n"
    )


def test_the_pins_are_found():
    """A page or an example that moved, or words that changed, would hide them from the check."""
    text = "".join(p.read_text(encoding="utf-8") for p in pins.files())
    assert all(pattern.search(text) for pattern, _ in pins.PINS)
