"""``jigworks override``: publish a run blocked by the lab as success, with who and why.

Allowed only when every job that kept the run from passing failed for station reasons: each
failed or broken job's diagnoses are all ``station`` kind (``info`` aside). A ``code`` or
``test`` diagnosis, a job with no diagnosis, a cancelled job or a failed measurement gate (ROM,
RAM) is about the code or the test, and is refused.

The run's recorded outcome doesn't change; ``override`` records the decision next to it, and the
forge statuses and PR comment show success with the person and the reason.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from jigworks.records.models import RunRecord
from jigworks.records.writer import ResultsTree
from jigworks.report.summary import job_label, latest_record
from jigworks.util.timefmt import iso

if TYPE_CHECKING:  # pragma: no cover
    from jigworks.records.index import Index


class OverrideRefused(Exception):
    def __init__(self, reasons: list[str]):
        self.reasons = reasons
        super().__init__("; ".join(reasons))


def refusals(tree: ResultsTree, run: RunRecord) -> list[str]:
    """Why this run can't be overridden; empty when it can."""
    if run.outcome not in ("failed", "incomplete"):
        return [f"the run is {run.outcome}: only failed or incomplete runs can be overridden"]
    if run.override:
        return [f"already overridden by {run.override.get('by')}: {run.override.get('reason')}"]
    if run.partial:
        return ["the run covered only some jobs (filters or repro): it can't stand for the commit"]
    out: list[str] = []
    for g in run.gates:
        if g.kind == "measurement" and g.result != "passed":
            out.append(f"gate {g.id} ({g.result}) measures the build: that's the code, not the lab")
    for j in run.jobs:
        label = job_label(j)
        if j.status in ("queued", "running"):
            out.append(f"{label} is still {j.status}")
        elif j.status == "skipped" and j.reason == "cancelled":
            out.append(f"{label} was cancelled, so it never ran")
        elif j.status in ("failed", "broken"):
            rec = latest_record(tree, run.run_id, j.job_id)
            diags = [d for d in (rec.diagnoses if rec else []) if d.kind != "info"]
            if not diags:
                out.append(f"{label} {j.status} without a diagnosis")
            for d in diags:
                if d.kind != "station":
                    out.append(f"{label}: {d.code} is a {d.kind} diagnosis")
    return out


def apply_override(
    tree: ResultsTree,
    index: Index | None,
    run_id: str,
    *,
    by: str,
    reason: str,
    principal: Any = None,
    project_of: Callable[[str | None], str | None] | None = None,
    lab_of: Callable[[str], str | None] | None = None,
) -> RunRecord:
    """``project_of``: the config's project for the run's repo (the audit event's project; a
    plan's own name could be anything). ``lab_of``: a station's lab (the daemon's inventory;
    without it, a qualified station id's lab). A refusal is audited too (``outcome: refused``,
    best effort: the refusal stands if it can't be recorded). The event carries the labs its
    failed jobs ran in, so their lab-admins read it."""
    from jigworks.principal import local
    from jigworks.service import audit
    from jigworks.service.auth.policy import override_labs

    actor = principal if principal is not None else local(by)
    if not reason.strip():
        try:
            run = tree.read_run(run_id)
        except (FileNotFoundError, ValueError):
            raise OverrideRefused(["give a reason (--reason)"]) from None
        why = ["give a reason (--reason)"]
    else:
        run = tree.read_run(run_id)
        why = refusals(tree, run)
    labs = override_labs(run, tree, lab_of)
    if why:
        audit.refused(
            "run.overridden",
            actor=actor,
            subject=audit.Subject("run", run.run_id),
            project=project_of(run.repo) if project_of is not None else run.project,
            reason="; ".join(why),
            labs=labs,
        )
        raise OverrideRefused(why)
    # required: if it can't be recorded, the override isn't made (decision 0016, section 6.2)
    audit.emit(
        "run.overridden",
        actor=actor,
        subject=audit.Subject("run", run.run_id),
        labs=labs,
        project=project_of(run.repo) if project_of is not None else run.project,
        reason=reason.strip(),
        outcome_before=run.outcome,
    )
    run.override = {"by": by, "reason": reason.strip(), "at": iso()}
    if principal is not None and getattr(principal, "id", None):
        run.override["by_id"] = principal.id
    tree.write_run(run)
    if index is not None:
        index.upsert_run(run)
    return run
