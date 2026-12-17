from __future__ import annotations

from pathlib import Path

import pytest

from hillab.plan.schema import SCHEMAS, render

SCHEMA_DIR = Path(__file__).parents[2] / "schemas"


def test_committed_schemas_are_fresh():
    stale = [
        name
        for name, model in SCHEMAS.items()
        if not (SCHEMA_DIR / name).exists()
        or (SCHEMA_DIR / name).read_text() != render(model, name)
    ]
    assert not stale, f"regenerate with: python -m hillab.plan.schema  (stale: {stale})"


@pytest.mark.plugin("audit")
def test_committed_openapi_is_fresh():
    from hillab.api.app import openapi_document

    assert (SCHEMA_DIR / "openapi.json").read_text() == openapi_document(), (
        "regenerate with: python -m hillab.plan.schema"
    )


@pytest.mark.plugin("audit")
def test_api_reference_is_fresh():
    from hillab.api.reference import api_reference

    docs = Path(__file__).parents[2] / "docs" / "api.md"
    assert docs.read_text() == api_reference(), (
        "regenerate with: python -m hillab.api.reference > docs/api.md"
    )
