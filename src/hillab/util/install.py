"""How to add one of HIL Lab's extras to the install that is running: a ``uv tool`` environment,
a pipx one, or a plain virtualenv. Messages about a missing extra print the matching command."""

from __future__ import annotations

import sys
import tomllib
from pathlib import Path


def _uv_tool_command(prefix: Path, extra: str) -> str | None:
    """``uv tool install`` with the extras and ``--with`` packages already installed, plus
    ``extra``: re-running it replaces the environment, so leaving any out would drop them."""
    try:
        receipt = tomllib.loads((prefix / "uv-receipt.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return None
    extras: list[str] = []
    withs: list[str] = []
    for req in receipt.get("tool", {}).get("requirements", []):
        if not isinstance(req, dict) or "name" not in req:
            continue
        if req["name"] == "hillab":
            extras = list(req.get("extras", []))
        else:
            withs.append(_spec(req))
    if extra not in extras:
        extras.append(extra)
    cmd = f"uv tool install 'hillab[{','.join(extras)}]'"
    return cmd + "".join(f" --with '{w}'" for w in withs)


def _spec(req: dict) -> str:
    """A receipt's requirement as something ``--with`` takes: a path, a URL or a name."""
    for key in ("directory", "path", "url", "git"):
        if req.get(key):
            return str(req[key])
    extras = f"[{','.join(req['extras'])}]" if req.get("extras") else ""
    return f"{req['name']}{extras}{req.get('specifier', '')}"


def _extra_packages(extra: str) -> list[str]:
    """The requirements HIL Lab's ``extra`` adds, from the installed package's metadata."""
    from importlib.metadata import PackageNotFoundError, requires

    try:
        from packaging.requirements import Requirement  # pytest's dependency, so always here

        reqs = requires("hillab") or []
    except (ImportError, PackageNotFoundError):
        return []
    out = []
    for line in reqs:
        req = Requirement(line)
        if req.marker is None or not req.marker.evaluate({"extra": extra}):
            continue
        if req.marker.evaluate({"extra": ""}):
            continue  # a base requirement with a platform marker, not part of this extra
        req.marker = None
        out.append(str(req))
    return out


def extra_command(extra: str, prefix: str | Path | None = None) -> str:
    """The command that adds HIL Lab's ``extra`` to this install."""
    root = Path(prefix if prefix is not None else sys.prefix)
    if (root / "uv-receipt.toml").is_file():
        cmd = _uv_tool_command(root, extra)
        if cmd:
            return cmd
    if (root / "pipx_metadata.json").is_file():
        packages = _extra_packages(extra)
        if packages:
            return "pipx inject hillab " + " ".join(f"'{p}'" for p in packages)
    return f"uv pip install 'hillab[{extra}]' (or pip install), in HIL Lab's environment"


def extra_hint(extra: str) -> str:
    """``needs the X extra: <command>``, for error messages."""
    return f"needs HIL Lab's {extra} extra: {extra_command(extra)}"
