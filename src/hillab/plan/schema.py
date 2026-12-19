"""Generate the published JSON Schemas from the Pydantic models.

Run ``python -m hillab.plan.schema [outdir]``; a test fails if ``schemas/`` is stale.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from pydantic import BaseModel

from hillab.home import Config
from hillab.plan.compile import JobGraph
from hillab.plan.models import Plan
from hillab.records.models import Provenance, RunRecord, TestRecord
from hillab.station.inventory import InventoryFile

SCHEMAS: dict[str, type[BaseModel]] = {
    "plan.schema.json": Plan,
    "inventory.schema.json": InventoryFile,
    "record.schema.json": TestRecord,
    "run.schema.json": RunRecord,
    "provenance.schema.json": Provenance,
    "jobgraph.schema.json": JobGraph,
    "config.schema.json": Config,
}


def render(model: type[BaseModel], name: str) -> str:
    schema = model.model_json_schema(by_alias=True)
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"https://hillab.dev/schemas/v1/{name}",
        **schema,
    }
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


def export(outdir: Path) -> list[Path]:
    outdir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, model in SCHEMAS.items():
        p = outdir / name
        p.write_text(render(model, name), encoding="utf-8")
        written.append(p)
    from hillab.api.app import openapi_document

    p = outdir / "openapi.json"
    p.write_text(openapi_document(), encoding="utf-8")
    written.append(p)
    return written


if __name__ == "__main__":
    for p in export(Path(sys.argv[1] if len(sys.argv) > 1 else "schemas")):
        print(p)
