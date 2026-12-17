"""``docs/api.md``: the HTTP API reference, rendered from the OpenAPI document.

Regenerate with ``python -m jigworks.api.reference > docs/api.md`` (a test checks it's fresh).
"""

from __future__ import annotations

import json
from typing import Any

INTRO = """\
# HTTP API reference

The daemon serves this API on its Unix socket (`<home>/daemon.sock`; the CLI uses it, no token)
and, with `api.listen` in `config.yaml`, on TCP, where a call needs `Authorization: Bearer <token>`
with the scope shown, or a person's login session (its cookie or bearer;
[identity](identity.md)). Without either: `/hooks` (verified by the webhook's secret),
`/healthz`, `/readyz` and the login routes under `/auth`. A token with `admin` has every scope.
Create tokens with `jigworks token create <name> -s <scope>`. Put TLS in front with a reverse
proxy ([operating](operating.md); [deploying](deploying.md#exposing-the-whole-api) says what a
public address exposes).

Not on this page: the dashboard's pages under `/ui` ([dashboard](dashboard.md)), the agents'
tunnel (`/agents/{name}/tunnel`, a WebSocket; [remote agents](remote-agent.md)) and the station
proxy that leases drive boards through ([remote access](remote-access.md)).

Errors are JSON: `{"error": "..."}` with the HTTP status. Over TCP a request body may be at most
1 MiB (5 MiB for `/hooks`; artifact uploads stream and aren't limited); a bigger one gets 413
`too_large`. Over TCP, `POST /runs` accepts only
the daemon's configured repos (`plan_root` and `inventory` are local-only), and `by` fields are
replaced by the token's name.

This page is generated from [`schemas/openapi.json`](https://github.com/jigworks-dev/jigworks/blob/main/schemas/openapi.json); regenerate both
with `python -m jigworks.plan.schema` and `python -m jigworks.api.reference > docs/api.md`.

| Scope | Allows |
| --- | --- |
| `read` | Runs, jobs, records, attachments, stations, leases, agents, status, history |
| `submit` | Starting runs, and cancelling them |
| `lab` | Leases, drain, requalify, repro, override, approvals |
| `agent` | A `jigworks agent` registering its stations |
| `admin` | Everything, and shutting the daemon down |
"""

SECTIONS = [
    ("Runs", ("/runs", "/status", "/events", "/me")),
    ("Jobs and records", ("/jobs",)),
    ("Stations and leases", ("/stations", "/leases")),
    ("History", ("/tests", "/timeline")),
    ("Decisions", ("/approvals", "/submit")),
    ("Identity", ("/auth",)),
    ("Secrets", ("/secrets",)),
    ("Audit log", ("/audit",)),
    ("Store", ("/store",)),
    ("Agents and workers", ("/agents", "/workers")),
    ("Webhooks", ("/hooks",)),
    ("Daemon", ("/shutdown", "/healthz", "/readyz")),
]


def _ref_name(schema: dict[str, Any]) -> str | None:
    ref = schema.get("$ref")
    return ref.rsplit("/", 1)[-1] if ref else None


def _type(schema: dict[str, Any]) -> str:
    if name := _ref_name(schema):
        return name
    if "anyOf" in schema:
        parts = [_type(s) for s in schema["anyOf"] if s.get("type") != "null"]
        return " \\| ".join(parts) or "null"
    if "enum" in schema:
        return " \\| ".join(f"`{v}`" for v in schema["enum"])
    if schema.get("const") is not None:
        return f"`{schema['const']}`"
    t = schema.get("type", "any")
    if t == "array":
        return f"list of {_type(schema.get('items', {}))}"
    return str(t)


def _cell(text: str | None) -> str:
    return " ".join((text or "").split()).replace("|", "\\|")


def _fields(doc: dict[str, Any], name: str) -> list[str]:
    schema = doc["components"]["schemas"][name]
    props = schema.get("properties", {})
    if not props:
        return []
    required = set(schema.get("required", []))
    out = ["| Field | Type | Required | Default | Description |", "| --- | --- | --- | --- | --- |"]
    for key, p in props.items():
        default = "" if "default" not in p else f"`{json.dumps(p['default'])}`"
        out.append(
            f"| `{key}` | {_type(p)} | {'yes' if key in required else ''} | {default} | "
            f"{_cell(p.get('description'))} |"
        )
    return out


def _operation(doc: dict[str, Any], method: str, path: str, op: dict[str, Any]) -> list[str]:
    out = [f"### `{method.upper()} {path}`", ""]
    if desc := op.get("description"):
        out += [" ".join(desc.split()).replace("``", "`"), ""]
    scope = op.get("x-jigworks-scope")
    if scope:
        out += [f"Scope: `{scope}`.", ""]
    elif path.startswith("/hooks"):
        out += ["No token: verified by the webhook's secret.", ""]
    else:
        out += ["No token: public.", ""]
    params = op.get("parameters", [])
    if params:
        out += ["| Parameter | In | Type | Required | Default |", "| --- | --- | --- | --- | --- |"]
        for p in params:
            s = p.get("schema", {})
            default = "" if "default" not in s else f"`{json.dumps(s['default'])}`"
            out.append(
                f"| `{p['name']}` | {p['in']} | {_type(s)} | "
                f"{'yes' if p.get('required') else ''} | {default} |"
            )
        out.append("")
    body = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema")
    optional = False
    if body and "anyOf" in body:  # an optional body: `Model | None`
        refs = [s for s in body["anyOf"] if _ref_name(s)]
        body, optional = (refs[0], True) if refs else (body, False)
    if body and (name := _ref_name(body)):
        out += [f"Body: `{name}`" + (" (optional)" if optional else ""), ""]
        rows = _fields(doc, name)
        if rows:
            out += [*rows, ""]
        for key, prop in doc["components"]["schemas"][name].get("properties", {}).items():
            inner = _ref_name(prop)
            if inner and (rows := _fields(doc, inner)):
                out += [f"`{key}` (`{inner}`):", "", *rows, ""]
    for status, resp in sorted(op.get("responses", {}).items()):
        if not status.startswith("2"):
            continue
        schema = resp.get("content", {}).get("application/json", {}).get("schema", {})
        name = _ref_name(schema)
        what = f"`{name}`" if name else _type(schema) if schema else "a file"
        if "server-sent events" in (op.get("description") or ""):
            what = "a stream of server-sent events"
        if path.endswith("{name}") and method == "get":
            what = "the file's bytes"
        out += [f"Returns {status}: {what}.", ""]
    return out


def render(doc: dict[str, Any]) -> str:
    out = [INTRO]
    seen: set[tuple[str, str]] = set()
    for title, prefixes in SECTIONS:
        ops = [
            (path, method, op)
            for path, item in doc["paths"].items()
            for method, op in item.items()
            if path.startswith(prefixes)
        ]
        if not ops:
            continue
        out += [f"## {title}", ""]
        for path, method, op in ops:
            seen.add((path, method))
            out += _operation(doc, method, path, op)
    rest = [(p, m) for p, item in doc["paths"].items() for m in item if (p, m) not in seen]
    assert not rest, f"API paths missing from the reference's sections: {rest}"
    return "\n".join(out).rstrip() + "\n"


def api_reference() -> str:
    from jigworks.api.app import openapi_document

    return render(json.loads(openapi_document()))


if __name__ == "__main__":
    print(api_reference(), end="")
