"""Helpers for runners that report a results tree (groups -> cases), and the JUnit XML reader
the ``command`` runner and ``hillab import junit`` share."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path

from hillab.records.models import CaseRecord

MESSAGE_MAX = 2000

# A file named in a test's output: the Jenkins JUnit Attachments convention, which pytest
# users print from a test or a fixture (GitLab reads the same marker).
ATTACHMENT_MARK = re.compile(r"\[\[ATTACHMENT\|([^\]\r\n]+)\]\]")
# ... and as a property (``record_property("attachment", path)`` in pytest)
ATTACHMENT_PROPS = frozenset({"attachment", "attachments", "attachment_path"})


def rollup(cases: list[CaseRecord]) -> str:
    """Status of a set of cases: failed > broken > passed > skipped."""
    statuses = {s for _, c in [leaf for cr in cases for leaf in cr.leaves()] if (s := c.status)}
    for s in ("failed", "broken", "passed"):
        if s in statuses:
            return s
    return "skipped"


@dataclass
class JUnitOutput:
    """What a suite or a case printed, and the files it names, by the case path they belong to
    (None: the suite's own)."""

    case: str | None
    stdout: str = ""
    stderr: str = ""
    files: list[str] = field(default_factory=list)


@dataclass
class JUnitSuite:
    """One top-level ``<testsuite>``: its cases (nested suites as groups), when it started,
    how long it took, and the output and files of the suite and its cases."""

    name: str
    cases: list[CaseRecord]
    timestamp: str | None = None
    duration_ms: int = 0
    outputs: list[JUnitOutput] = field(default_factory=list)


def _ms(value: str | None) -> int:
    try:
        return max(0, int(float(value or 0) * 1000))
    except ValueError:
        return 0


def _text(el: ET.Element | None) -> str:
    return (el.text or "") if el is not None else ""


# pytest's junit_logging sections ("----- Captured Out -----"): a heading alone is no output
PYTEST_HEADING = re.compile(r"^-{3,} Captured \w+ -{3,}$", re.MULTILINE)


def _said(text: str) -> str:
    return text if PYTEST_HEADING.sub("", text).strip() else ""


def _message(el: ET.Element, tag: str) -> str:
    """A failure's, error's or skip's message, then its details (a traceback) if they add
    to it."""
    short = (el.get("message") or "").strip()
    body = (el.text or "").strip()
    text = short if not body or body == short else f"{short}\n\n{body}" if short else body
    return (text or tag)[:MESSAGE_MAX]


def _output(el: ET.Element, case: str | None) -> JUnitOutput | None:
    """``<system-out>``, ``<system-err>`` and the files they or the properties name."""
    out = JUnitOutput(
        case, _said(_text(el.find("system-out"))), _said(_text(el.find("system-err")))
    )
    for text in (out.stdout, out.stderr):
        out.files += [m.strip() for m in ATTACHMENT_MARK.findall(text)]
    props = el.find("properties")
    for p in props.findall("property") if props is not None else []:
        if (p.get("name") or "").lower() in ATTACHMENT_PROPS:
            value = p.get("value") or p.text or ""
            out.files += [v.strip() for v in value.splitlines() if v.strip()]
    out.files = list(dict.fromkeys(out.files))
    return out if out.stdout or out.stderr or out.files else None


def _case_name(tc: ET.Element, group: str) -> str:
    name = tc.get("name") or "case"
    cls = tc.get("classname")
    # Twister repeats the class in the name (kernel.common / kernel.common.foo): once is enough
    if cls and cls != group and not name.startswith(f"{cls}."):
        name = f"{cls}.{name}"
    return name


def _suite_cases(
    suite: ET.Element, prefix: str, error_status: str, outputs: list[JUnitOutput]
) -> list[CaseRecord]:
    """A suite's direct cases as leaves and its nested suites as groups, in file order."""
    group = suite.get("name") or ""
    out: list[CaseRecord] = []
    for el in suite:
        if el.tag == "testsuite":
            name = el.get("name") or "suite"
            path = f"{prefix}/{name}" if prefix else name
            nested = CaseRecord(name=name, duration_ms=_ms(el.get("time")))
            nested.children = _suite_cases(el, path, error_status, outputs)
            if (o := _output(el, path)) is not None:
                outputs.append(o)
            if nested.children:
                out.append(nested)
            continue
        if el.tag != "testcase":
            continue
        name = _case_name(el, group)
        status, message = "passed", None
        for tag, st in (("failure", "failed"), ("error", error_status), ("skipped", "skipped")):
            found = el.find(tag)
            if found is not None:
                status = st
                message = _message(found, tag)
                break
        out.append(
            CaseRecord(
                name=name,
                status=status,  # type: ignore[arg-type]
                duration_ms=_ms(el.get("time")),
                message=message,
            )
        )
        if (o := _output(el, f"{prefix}/{name}" if prefix else name)) is not None:
            outputs.append(o)
    return out


def read_junit(
    path: Path, *, error_status: str = "failed", strict: bool = True
) -> list[JUnitSuite]:
    """The top-level suites of a JUnit XML file (``<testsuites>`` or a lone ``<testsuite>``).
    ``error_status``: what an ``<error>`` is (the command runner: ``failed``; an import:
    ``broken``). Raises ``ValueError`` for a file that isn't XML, and unless ``strict`` is
    False, for XML that isn't JUnit (False: no suites)."""
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as e:
        raise ValueError(f"not XML: {e}") from None
    if root.tag not in ("testsuites", "testsuite"):
        if not strict:
            return []
        raise ValueError(f"not JUnit XML: the root element is <{root.tag}>")
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    out = []
    for suite in suites:
        outputs: list[JUnitOutput] = []
        cases = _suite_cases(suite, "", error_status, outputs)
        if (o := _output(suite, None)) is not None:
            outputs.insert(0, o)
        out.append(
            JUnitSuite(
                name=suite.get("name") or path.stem,
                cases=cases,
                timestamp=suite.get("timestamp"),
                duration_ms=_ms(suite.get("time")),
                outputs=outputs,
            )
        )
    return out


def parse_junit(path: Path) -> list[CaseRecord]:
    """A JUnit XML file as one group per suite (the ``command`` runner's cases)."""
    return [
        CaseRecord(name=s.name, duration_ms=s.duration_ms, children=s.cases)
        for s in read_junit(path, strict=False)  # another XML file in $HILLAB_OUT: no cases
    ]
