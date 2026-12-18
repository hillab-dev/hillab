"""``hillab extensions``: the drivers, runners, plug-ins, kinds and backends installed here
(decision 0029)."""

from __future__ import annotations

from typing import Any

import typer

from hillab import extensions
from hillab.cli import HomeOpt, JsonOpt, app
from hillab.cli.output import emit_json


def _config(home: Any) -> tuple[Any, str | None]:
    """The home's config, or None and why it couldn't be read."""
    from hillab.home import Home

    try:
        return Home.resolve(home).config(), None
    except Exception as e:  # a broken config.yaml: list what's installed anyway
        return None, f"{type(e).__name__}: {e}"


def collect(home: Any = None) -> dict[str, Any]:
    """Every extension, by group, with where it comes from, its API version and its state."""
    from hillab import plugins
    from hillab.plan.extension_settings import settings_class
    from hillab.runners import registry as runners
    from hillab.station.drivers import registry as drivers
    from hillab.util.registry import Registry

    config, config_error = _config(home)
    active = {p.name for p in plugins.active(config)} if config is not None else None
    failed: list[dict[str, str]] = []
    for group, broken in (
        ("driver", drivers.failed()),
        ("runner", runners.failed()),
        ("plugin", plugins.failed()),
    ):
        failed += [{"kind": group, "name": n, "error": why} for n, why in sorted(broken.items())]
    kinds: list[dict[str, Any]] = []
    for group, k in extensions.KINDS.items():
        reg = Registry.of(group)
        kinds += [
            {
                "group": group,
                "what": k.what,
                "name": name,
                "api": extensions.api_of(group, f.obj),
                "source": f.source,
            }
            for name, f in reg.found()
        ]
        failed += [
            {"kind": k.what, "name": n, "error": why} for n, why in sorted(reg.failed().items())
        ]
    return {
        "drivers": [
            {
                "name": f"{d.slot}.{d.name}",
                "slot": d.slot,
                "api": extensions.api_of(extensions.DRIVERS, d.cls),
                "maturity": d.maturity,
                "source": d.source,
            }
            for d in drivers.drivers()
        ],
        "runners": [
            {
                "name": f.runner.name,
                "api": extensions.api_of(extensions.RUNNERS, f.runner),
                "source": f.source,
            }
            for f in runners.found()
        ],
        "plugins": [
            {
                "name": p.name,
                "api": extensions.api_of(extensions.PLUGINS, p),
                "source": plugins.source(p),
                "active": None if active is None else p.name in active,
                "unknown_hooks": extensions.unknown_hooks(p),
                # a Settings model for its entry under plugins:, and whether there is one
                "settings": settings_class(p) is not None,
                "entry": None if config is None else p.name in config.plugins,
            }
            for p in plugins.installed()
        ],
        "kinds": kinds,
        "plugins_skipped": plugins.skipped(),
        "failed": failed,
        "config_error": config_error,
    }


@app.command("extensions")
def extensions_cmd(home: HomeOpt = None, json_out: JsonOpt = False) -> None:
    """The drivers, runners, plug-ins, providers, build systems, kinds and backends installed here, and any that didn't
    load."""
    data = collect(home)
    if json_out:
        emit_json("extensions", data)
        return
    rows: list[tuple[str, ...]] = []
    for d in data["drivers"]:
        rows.append(("driver", d["name"], f"api {d['api']}", d["maturity"], d["source"]))
    for r in data["runners"]:
        rows.append(("runner", r["name"], f"api {r['api']}", "", r["source"]))
    for p in data["plugins"]:
        state = {True: "active", False: "off", None: "?"}[p["active"]]
        rows.append(("plugin", p["name"], f"api {p['api']}", state, p["source"]))
    for k in data["kinds"]:
        rows.append((k["what"], k["name"], f"api {k['api']}", "", k["source"]))
    widths = [max((len(r[i]) for r in rows), default=0) for i in range(4)]
    for r in rows:
        typer.echo("  ".join(f"{c:<{w}}" for c, w in zip(r[:4], widths, strict=True)) + f"  {r[4]}")
    for p in data["plugins"]:
        if p["unknown_hooks"]:
            names = ", ".join(p["unknown_hooks"])
            typer.echo(f"plugin {p['name']}: {names}: not a hook name", err=True)
    if data["plugins_skipped"]:
        names = ", ".join(data["plugins_skipped"])
        typer.echo(f"plug-ins not loaded (HILLAB_PLUGINS): {names}", err=True)
    for f in data["failed"]:
        typer.echo(f"{f['kind']} {f['name']}: did not load ({f['error']})", err=True)
    if data["config_error"]:
        typer.echo(f"config.yaml: {data['config_error']} (plug-ins shown as ?)", err=True)
