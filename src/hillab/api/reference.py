"""``docs/api.md``: the HTTP API reference, rendered from the OpenAPI document.

Regenerate with ``python -m hillab.api.reference > docs/api.md`` (a test checks it's fresh).
"""

from __future__ import annotations

import json
import re
from typing import Any

# The code cites its design decisions ("decision 0023, section 3"); the published docs don't.
_DECISION = re.compile(
    r"\s*\(decision \d{4}(?:, section [\d.]+)?\)|;\s*decision \d{4}(?:, section [\d.]+)?(?=\))"
)

INTRO = """\
---
description: Every route of the coordinator's HTTP API, with its parameters, responses and the token scope it needs.
---

# HTTP API reference

The coordinator's daemon serves this API on its Unix socket, `<home>/daemon.sock`. The CLI, `hil`
(an alias for `hillab`), talks to it there, and needs no token.

With `api.listen` set in `config.yaml`, the daemon also serves the API over TCP. There, each call
needs `Authorization: Bearer <token>` with the scope listed for it, or a person's login session
(its cookie or bearer; see [logging in and roles](identity.md)). A token with `admin` has every
scope. [The API, tokens and TLS](operating.md#the-api-tokens-and-tls) says what each scope is
for and how to create tokens. A few routes need neither, such as `/hooks`, which is verified by
the webhook's secret, `/healthz` and `/readyz`;
[exposing the whole API](deploying.md#exposing-the-whole-api) lists them all.

Put TLS in front of the TCP listener with a reverse proxy mounted at the root of its name
([HTTPS and webhooks](deploying.md#https-and-webhooks)).

Errors are JSON, `{"error": "..."}`, with the matching HTTP status. Over TCP:

* A request body can be at most 1 MiB, or 5 MiB for `/hooks`. A larger body gets 413
  `too_large`. Artifact uploads through the station proxy are streamed instead, and a lease or
  attempt may upload up to 8 GiB in all (`limits.upload_gb`).
* `POST /runs` only accepts the daemon's configured repos. `plan_root` and `inventory` work only
  on the Unix socket.
* `by` fields are replaced with the token's name.

This page leaves out the dashboard's pages under `/ui` (see [the live dashboard](dashboard.md)),
the agents' tunnel `/agents/{name}/tunnel`, a WebSocket (see
[remote stations and workers](remote-agent.md)), and the station proxy that leases use to drive
boards (see [working from your laptop](remote-access.md)).

This page is generated from [`schemas/openapi.json`](https://github.com/hillab-dev/hillab/blob/main/schemas/openapi.json).
Regenerate both with `python -m hillab.plan.schema` and `python -m hillab.api.reference > docs/api.md`.
"""

SECTIONS = [
    ("Runs", ("/runs", "/status", "/events", "/me")),
    ("Jobs and records", ("/jobs",)),
    ("Stations and leases", ("/stations", "/equipment", "/leases")),
    ("History", ("/tests", "/timeline")),
    ("Report", ("/report",)),
    ("Decisions", ("/approvals", "/submit")),
    ("Imported results", ("/imports",)),
    ("Identity", ("/auth",)),
    ("API tokens", ("/tokens",)),
    ("People's access", ("/access",)),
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


def _public(text: str) -> str:
    return _DECISION.sub("", " ".join(text.split()))


def _cell(text: str | None) -> str:
    return _public(text or "").replace("|", "\\|")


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
        out += [_public(desc).replace("``", "`"), ""]
    scope = op.get("x-hillab-scope")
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
    from hillab.api.app import openapi_document

    return render(json.loads(openapi_document()))


if __name__ == "__main__":
    print(api_reference(), end="")
