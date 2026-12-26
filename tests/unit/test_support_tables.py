"""docs/platform-support.md shows what support.yaml says, and support.yaml agrees with the code."""

from __future__ import annotations

import importlib.util
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "support_tables.py"
spec = importlib.util.spec_from_file_location("support_tables", SCRIPT)
assert spec is not None and spec.loader is not None
st = importlib.util.module_from_spec(spec)
spec.loader.exec_module(st)


def test_the_page_is_current():
    page = st.PAGE.read_text(encoding="utf-8")
    assert st.filled(page, st.load()) == page, "run `python scripts/support_tables.py`"


def test_drivers_and_their_status_match_the_registry():
    """`fake` and `none` are left out: they drive nothing."""
    from hillab.station.drivers import registry

    maturity = {"tested": "proven", "untested": "experimental"}
    said = {}
    for d in st.load()["drivers"]:
        status = d["status"] if isinstance(d["status"], str) else d["status"]["status"]
        said[d["slot"], d["name"]] = maturity[status]
    builtin = {
        (d.slot, d.name): d.maturity
        for d in registry.drivers()
        if d.cls.__module__.startswith("hillab.") and d.name not in {"fake", "none"}
    }
    assert said == builtin


def test_boards_name_flash_drivers_that_exist():
    data = st.load()
    flash = {d["name"] for d in data["drivers"] if d["slot"] == "flash"}
    assert not {n for b in data["boards"] for n in b["drivers"]} - flash
