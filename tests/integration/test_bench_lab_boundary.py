"""tests/bench/lab_boundary.py against the real API: two labs, each admin's token, and a run on
each lab's board (test_lab_tokens' fixtures)."""

from __future__ import annotations

from typing import Any

from tests.bench import lab_boundary as lb
from tests.integration.test_lab_tokens import api, runs  # noqa: F401  (fixtures)
from tests.integration.test_labs import two_labs  # noqa: F401  (a fixture)


def caller(client) -> lb.Call:
    def call(token: str, method: str, path: str, body: dict[str, Any] | None):
        r = client.request(
            method,
            path,
            headers={"Authorization": f"Bearer {token}"},
            json=body,
        )
        try:
            return r.status_code, r.json()
        except ValueError:
            return r.status_code, r.text

    return call


def test_each_lab_admin_is_refused_on_the_other_lab_and_reads_its_own(api):  # noqa: F811
    client, tokens = api
    _, fake = tokens.create("fake-admin", ["read", "lab"], labs=["fake-bench"])
    _, other = tokens.create("other-admin", ["read", "lab"], labs=["other-bench"])
    checks = lb.boundary(caller(client), {"fake-bench": fake, "other-bench": other})
    failed = [c for c in checks if not c["ok"]]
    assert not failed, failed
    got = {(c["lab"], c["check"]): (c["expect"], c["status"]) for c in checks}
    for lab in ("fake-bench", "other-bench"):
        assert got[(lab, "own station events")] == ("allowed", 200)
        assert got[(lab, "own console")] == ("allowed", 200)
        assert got[(lab, "drain")] == ("refused", 403)
        assert got[(lab, "requalify")] == ("refused", 403)
        assert got[(lab, "lease")] == ("refused", 409)
        assert got[(lab, "station events")] == ("refused", 404)
        for name in ("job", "job record", "attempts", "console"):
            assert got[(lab, name)] == ("refused", 404), name
        for name in ("stations list", "leases list", "status"):
            assert got[(lab, name)] == ("hidden", 200), name
    # nothing of the other lab changed
    states = {s["id"]: s["state"] for s in client.get("/stations", headers=h(fake)).json()}
    assert states == {"fake-bench/nrf-a": "ready"}


def h(secret: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {secret}"}


def test_a_token_that_crosses_the_boundary_fails_and_its_change_is_undone(api):  # noqa: F811
    client, tokens = api
    _, fake = tokens.create("fake-admin", ["read", "lab"], labs=["fake-bench"])
    _, everywhere = tokens.create("every-lab", ["read", "lab"])  # not a lab's admin
    checks = lb.boundary(caller(client), {"fake-bench": fake, "other-bench": everywhere})
    drain = next(c for c in checks if c["lab"] == "other-bench" and c["check"] == "drain")
    assert not drain["ok"] and drain["status"] == 200 and "undrained" in drain["undone"]
    lease = next(c for c in checks if c["lab"] == "other-bench" and c["check"] == "lease")
    assert not lease["ok"] and "lease ended" in lease["undone"]
    states = {s["id"]: s["state"] for s in client.get("/stations", headers=h(fake)).json()}
    assert states["fake-bench/nrf-a"] != "drained"
