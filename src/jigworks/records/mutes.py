"""Mutes: the plan's ``known_issues:`` (decision 0024, section 3).

A failure that matches an unexpired entry is still recorded ``failed``, with ``muted: <issue>``;
gates count it neither way and list it. Only ``failed`` is muted: ``broken`` is the lab's, and a
gate already counts it apart.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from fnmatch import fnmatchcase
from typing import TYPE_CHECKING

from jigworks.records.models import TestRecord

if TYPE_CHECKING:
    from jigworks.plan.models import KnownIssue


def failing_cases(record: TestRecord) -> list[str]:
    return [path for c in record.cases for path, leaf in c.leaves() if leaf.status == "failed"]


def _texts(record: TestRecord) -> list[str]:
    """What ``match:`` is looked for in: the record's message, its code diagnoses' and its
    failing cases'."""
    out = [record.message or ""]
    out += [d.message for d in record.diagnoses if d.kind == "code"]
    out += [
        leaf.message or ""
        for c in record.cases
        for _, leaf in c.leaves()
        if leaf.status == "failed"
    ]
    return out


def matches(
    issue: KnownIssue,
    record: TestRecord,
    *,
    test_id: str,
    variant: str | None,
    target: str | None,
    station: str | None,
) -> bool:
    """Whether ``issue`` covers this failed record (expiry aside). ``test_id``: the plan's id.
    With ``test::case``, every failing case must match: another failure in the same suite isn't
    the known issue."""
    for want, have in ((issue.variant, variant), (issue.target, target), (issue.station, station)):
        if want is not None and not fnmatchcase(have or "", want):
            return False
    test_pat, sep, case_pat = issue.test.partition("::")
    if not fnmatchcase(test_id, test_pat):
        return False
    if sep:
        cases = failing_cases(record)
        if not cases or not all(fnmatchcase(c, case_pat) for c in cases):
            return False
    return issue.match is None or any(issue.match in t for t in _texts(record))


def find_mute(
    issues: Sequence[KnownIssue],
    record: TestRecord,
    *,
    test_id: str,
    variant: str | None,
    target: str | None,
    station: str | None,
    today: date | None = None,
) -> KnownIssue | None:
    """The first unexpired entry that mutes this record, if it failed."""
    if record.status != "failed":
        return None
    for issue in issues:
        if issue.expired(today):
            continue
        if matches(issue, record, test_id=test_id, variant=variant, target=target, station=station):
            return issue
    return None
