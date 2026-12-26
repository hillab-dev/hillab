"""Every hard-coded timeout, retry and limit is in limits.yaml: as a setting's default, as an
argument its caller chooses, or as fixed, with a reason. So a new one is a decision (#200)."""

from __future__ import annotations

import ast
import inspect
import json
import re
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from hillab.util.timefmt import parse_duration
from hillab.util.yamlio import load_yaml

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "src" / "hillab"
LIST = Path(__file__).with_name("limits.yaml")

CONSTANT = re.compile(
    r"(^|_)(TIMEOUT|RETRY|RETRIES|ATTEMPTS|TRIES|LIMIT|MAX|MIN|GRACE|WAIT|INTERVAL|EVERY|POLL|TTL"
    r"|DELAY|BACKOFF|DEADLINE|CAP|KEEP|AGE|AFTER|PERIOD|WINDOW|THRESHOLD|BUDGET|SKEW)(_|$)"
    r"|_(S|MS|MB|GB|KB|BYTES|DAYS|HOURS|MINUTES)$"
)
ARGUMENT = re.compile(
    r"(^|_)(timeout|retries|attempts|tries|grace|wait|interval|every|deadline|backoff|delay)(_|$)"
    r"|_(s|ms|seconds|minutes|hours|days)$"
)
DURATION = re.compile(r"\d+(\.\d+)?(ms|s|m|h|d)")
LONG_S = 60  # shorter literals in calls are for local steps that answer at once


def _value(node: ast.expr) -> float | None:
    """A number (``4 * 3600`` too), or a duration such as ``"5m"`` in seconds; None: neither."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return parse_duration(node.value) if DURATION.fullmatch(node.value) else None
    if isinstance(node, ast.Constant):
        ok = isinstance(node.value, int | float) and not isinstance(node.value, bool)
        return float(node.value) if ok else None  # type: ignore[arg-type]
    if isinstance(node, ast.BinOp):
        a, b = _value(node.left), _value(node.right)
        if a is None or b is None:
            return None
        if isinstance(node.op, ast.Mult):
            return a * b
        return 1.0  # how much doesn't matter here
    return None


def limits_in(source: str) -> set[str]:
    found: set[str] = set()

    def add(scope: list[str], name: str) -> None:
        found.add(".".join([*scope, name]))

    def constants(node: ast.AST, scope: list[str]) -> None:
        if not isinstance(node, ast.Assign | ast.AnnAssign) or node.value is None:
            return
        for t in node.targets if isinstance(node, ast.Assign) else [node.target]:
            named = isinstance(t, ast.Name) and t.id.isupper() and CONSTANT.search(t.id)
            if named and _value(node.value) is not None:
                add(scope, t.id)  # type: ignore[union-attr]

    def defaults(node: ast.FunctionDef | ast.AsyncFunctionDef, scope: list[str]) -> None:
        a = node.args
        args = a.posonlyargs + a.args
        given = zip(args[len(args) - len(a.defaults) :], a.defaults, strict=True)
        for arg, d in [*given, *zip(a.kwonlyargs, a.kw_defaults, strict=True)]:
            if d is not None and _value(d) and ARGUMENT.search(arg.arg):  # 0 is "don't"
                add(scope, f"{node.name}({arg.arg})")

    def literals(node: ast.Call, scope: list[str]) -> None:
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", "?")
        for k in node.keywords:
            if k.arg and ARGUMENT.search(k.arg) and (_value(k.value) or 0) >= LONG_S:
                add(scope, f"{name}[{k.arg}]")

    def visit(node: ast.AST, scope: list[str]) -> None:
        for child in ast.iter_child_nodes(node):
            inner = scope
            if isinstance(node, ast.Module | ast.ClassDef):
                constants(child, scope)
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef):
                defaults(child, scope)
                inner = [*scope, child.name]
            elif isinstance(child, ast.ClassDef):
                inner = [*scope, child.name]
            elif isinstance(child, ast.Call):
                literals(child, scope)
            visit(child, inner)

    visit(ast.parse(source), [])
    return found


def _listed() -> dict[str, Any]:
    return load_yaml(LIST).data


def _names(data: dict[str, Any]) -> Iterator[str]:
    for names in data["settings"].values():
        yield from names
    yield from data["arguments"]
    for group in data["fixed"]:
        yield from group["limits"]


def test_every_limit_in_the_code_is_listed():
    code = {
        f"{path.relative_to(SRC).as_posix()}:{name}"
        for path in SRC.rglob("*.py")
        for name in limits_in(path.read_text(encoding="utf-8"))
    }
    names = Counter(_names(_listed()))
    new, gone = sorted(code - set(names)), sorted(set(names) - code)
    assert not new, (
        "hard-coded limits that tests/unit/limits.yaml doesn't have. Make each a setting if someone "
        f"might need to change it, then list it there: {new}"
    )
    assert not gone, f"remove from tests/unit/limits.yaml, they aren't in the code: {gone}"
    assert not [n for n, times in names.items() if times > 1], "listed twice"


def test_every_fixed_limit_has_a_reason():
    assert all(len(group["why"]) > 10 for group in _listed()["fixed"])


def _in_schema(path: list[str], schema: dict[str, Any]) -> bool:
    """Whether the JSON Schema has this setting, through lists, references and optional parts."""
    nodes = [schema]
    for key in [*path, None]:
        flat: list[dict[str, Any]] = []
        while nodes:
            n = nodes.pop()
            if "$ref" in n:
                nodes.append(schema["$defs"][n["$ref"].rsplit("/", 1)[-1]])
            nodes += [*n.get("anyOf", []), *n.get("allOf", [])]
            nodes += [n["items"]] if isinstance(n.get("items"), dict) else []
            flat.append(n)
        if key is None:
            return True
        nodes = [n["properties"][key] for n in flat if key in n.get("properties", {})]
        if not nodes:
            return False
    return False


def test_every_setting_named_there_exists():
    from hillab.station.drivers import registry

    drivers = {(d.slot, d.name): d.cls for d in registry.drivers()}
    schemas = {
        kind: json.loads((ROOT / "schemas" / f"{kind}.schema.json").read_text(encoding="utf-8"))
        for kind in ("config", "inventory")
    }
    for setting in _listed()["settings"]:
        kind, *path = setting.split(".")
        if kind == "driver":
            slot, name, option = path
            assert option in inspect.signature(drivers[slot, name]).parameters, setting
        else:
            assert _in_schema(path, schemas[kind]), setting
    assert not _in_schema(["repos", "nope"], schemas["config"])


@pytest.mark.parametrize(
    ("source", "found"),
    [
        ("OP_TIMEOUT_S = 900.0", {"OP_TIMEOUT_S"}),
        ("CLONE_TIMEOUT: str = '5m'", {"CLONE_TIMEOUT"}),
        ("class A:\n    MAX_TRIES = 3", {"A.MAX_TRIES"}),
        ("def f(x, timeout=4 * 3600): ...", {"f(timeout)"}),
        ("async def f(*, retries=2): ...", {"f(retries)"}),
        ("def f():\n    g.run(cmd, timeout=900)", {"f.run[timeout]"}),
        ("class A:\n    def f(self):\n        wait(timeout=2 * 60)", {"A.f.wait[timeout]"}),
        ("def f(c):\n    c.expect('x', timeout='2m')", {"f.expect[timeout]"}),
        # not limits, or not hard-coded, or too short to matter in a call
        ("NAME = 3\nMAX_ITEMS = other()\nTIMEOUT = 'soon'", set()),
        ("def f(x=3, timeout=None, delay_s=0): ...", set()),
        ("def f(t):\n    g(timeout=t)\n    g(timeout=5)", set()),
    ],
)
def test_what_counts_as_a_hard_coded_limit(source, found):
    assert limits_in(source) == found
