"""Mutes (decision 0024, section 3): what an entry covers, expiry, and the plan check."""

from __future__ import annotations

from datetime import date, timedelta

import pytest

from jigworks.plan.models import KnownIssue
from jigworks.records.models import CaseRecord, DiagnosisRecord, TestRecord
from jigworks.records.mutes import find_mute

TODAY = date(2026, 12, 16)


def issue(**kw) -> KnownIssue:
    base = {"test": "net", "issue": "#1", "owner": "a", "expires": TODAY + timedelta(days=5)}
    return KnownIssue.model_validate({**base, **kw})


def rec(status="failed", cases=None, message=None, diag=None) -> TestRecord:
    return TestRecord(
        test_id="p/net",
        job_id="j",
        run_id="r",
        status=status,
        started_at="2026-12-16T00:00:00Z",
        message=message,
        diagnoses=[DiagnosisRecord(code="assertion_failed", kind="code", message=diag)]
        if diag
        else [],
        cases=[
            CaseRecord(
                name="ptest",
                children=[
                    CaseRecord(name=n, status=s, message=f"{n} said {s}") for n, s in cases.items()
                ],
            )
        ]
        if cases
        else [],
    )


def find(i: KnownIssue, r: TestRecord, **kw):
    args = {"test_id": "net", "variant": "hw", "target": "nrf", "station": "lab/a", "today": TODAY}
    return find_mute([i], r, **{**args, **kw})


def test_a_test_entry_mutes_its_failures_only():
    assert find(issue(), rec()) is not None
    assert find(issue(), rec(status="broken")) is None  # the lab's, not muted
    assert find(issue(), rec(status="passed")) is None
    assert find(issue(test="ne*"), rec()) is not None
    assert find(issue(test="other"), rec()) is None


def test_variant_target_and_station_narrow_it():
    assert find(issue(variant="hw", target="nrf*", station="lab/*"), rec()) is not None
    assert find(issue(variant="emu"), rec()) is None
    assert find(issue(station="other/*"), rec()) is None


def test_a_case_entry_needs_every_failing_case_to_match():
    one = rec(cases={"tcp-retry": "failed", "udp": "passed"})
    two = rec(cases={"tcp-retry": "failed", "dns": "failed"})
    assert find(issue(test="net::ptest/tcp-*"), one) is not None
    assert find(issue(test="net::ptest/tcp-*"), two) is None  # dns is another failure
    assert find(issue(test="net::ptest/tcp-*"), rec()) is None  # no cases: not this issue


def test_match_looks_in_the_message_code_diagnoses_and_failing_cases():
    assert find(issue(match="timeout"), rec(message="timeout waiting")) is not None
    assert find(issue(match="LED on"), rec(diag="expected LED on")) is not None
    assert find(issue(match="tcp-retry said"), rec(cases={"tcp-retry": "failed"})) is not None
    assert find(issue(match="nope"), rec(message="timeout")) is None


def test_expiry_is_the_last_day_it_mutes():
    i = issue(expires=TODAY)
    assert find(i, rec()) is not None
    assert find(i, rec(), today=TODAY + timedelta(days=1)) is None


def test_an_entry_too_far_ahead_does_not_load():
    with pytest.raises(ValueError, match="more than 90 days ahead"):
        issue(expires=date.today() + timedelta(days=200))


def test_check_warns_before_and_after_expiry_and_about_unused_entries(tmp_path):
    from jigworks.plan.check import _check_known_issues
    from jigworks.plan.loader import load_plan

    (tmp_path / "jigworks.yaml").write_text(
        'schema_version: "1"\nname: p\ntests:\n'
        "  - { id: net, runner: command, args: ['true'], variants: { sim: { provider: native_sim } } }\n"
    )
    lp = load_plan(tmp_path / "jigworks.yaml")
    assert lp.plan is not None, [str(d) for d in lp.diagnostics]
    lp.plan.known_issues = [
        issue(expires=TODAY - timedelta(days=1)),
        issue(expires=TODAY + timedelta(days=3)),
        issue(expires=TODAY + timedelta(days=30), test="gone"),
    ]
    lp.diagnostics.clear()
    _check_known_issues(lp, lp.plan, today=TODAY)
    codes = [d.code for d in lp.diagnostics]
    assert codes == ["mute_expired", "mute_expiring", "mute_unused"], [
        str(d) for d in lp.diagnostics
    ]
    assert "in 3 days" in lp.diagnostics[1].message
