"""Publish a run to its forge and chat rooms (Phase 2a M3).

* **Statuses:** ``hillab/<project>`` (the run) plus ``hillab/<project>/<gate>`` per gate.
  ``pending`` while running; then passed -> success, failed -> failure, unknown -> pending (a lab
  failure proves nothing either way, so it must not satisfy a required check). An override
  publishes success with who and why.
* **PR comment:** if the commit belongs to an open PR, one comment per project, edited in place:
  gates, counts, failures by diagnosis (with known-issue links), ROM/RAM deltas, links.
* **Chat:** a failed run on a watched branch (``main_failed``), the first pass after a failure
  (``main_fixed``), any finished run there by outcome (``run_passed``, ``run_failed``,
  ``run_incomplete``, ``run_error``), and a station becoming quarantined, suspect or drained.
  A room gets the events in its ``events`` list; one message per run at most.

Only daemon runs of configured repos publish; local directory runs never do. Errors are the
caller's to log: publishing never changes a run's outcome.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from hillab.home import Config, Home, RepoConfig
from hillab.integrations import chat
from hillab.integrations.forge import Forge, PullRequest, State, forge_for
from hillab.integrations.webhooks import norm_url
from hillab.records.models import GateRecord, RunRecord
from hillab.records.writer import ResultsTree
from hillab.report import summary as S
from hillab.sched.approvals import pr_closed
from hillab.util.ci import ci_label
from hillab.util.http import Http

GATE_STATE: dict[str, State] = {"passed": "success", "failed": "failure", "unknown": "pending"}
RUN_STATE: dict[str, State] = {
    "passed": "success",
    "failed": "failure",
    "incomplete": "pending",
    "awaiting_approval": "pending",
    "error": "error",
    "running": "pending",
    "queued": "pending",
}


def repo_config(config: Config, run: RunRecord) -> RepoConfig | None:
    if not run.repo:
        return None
    want = norm_url(run.repo)
    return next((r for r in config.repos if norm_url(r.url) == want), None)


def run_link(config: Config, run: RunRecord) -> str | None:
    base = config.report_url()
    return f"{base.rstrip('/')}/runs/{run.run_id}.html" if base else None


def ci_link(run: RunRecord) -> str | None:
    """The CI job that started the run, as a Markdown link (its URL was checked on the way in:
    nothing in it can end the link)."""
    return f"[{ci_label(run.ci_url)}]({run.ci_url})" if run.ci_url else None


def marker(run: RunRecord) -> str:
    return f"<!-- hillab:{run.project} -->"


# ------------------------------------------------------------------ statuses
@dataclass
class Status:
    context: str
    state: State
    description: str


def _override_text(run: RunRecord, prefix: str = "overridden") -> str:
    o = run.override or {}
    return f"{prefix} by {o.get('by', '?')}: {o.get('reason', '')}"


def _gate_text(g: GateRecord) -> str:
    return "; ".join(g.details + g.notes) or g.result


def statuses(run: RunRecord, gate_ids: list[str] | None = None) -> list[Status]:
    """The statuses to publish for a run (``gate_ids``: the plan's gates, for a run in flight)."""
    ctx = f"hillab/{run.project}"
    if run.outcome in ("queued", "running"):
        n = len(run.jobs)
        out = [Status(ctx, "pending", f"running {n} job{'s' * (n != 1)}")]
        return out + [
            Status(f"{ctx}/{g}", "pending", "waiting for the run") for g in gate_ids or []
        ]
    overridden = run.override is not None
    counts = Counter(j.status for j in run.jobs)
    summary = ", ".join(
        f"{counts[k]} {k}" for k in ("passed", "failed", "broken", "skipped") if counts[k]
    )
    if overridden:
        top = Status(ctx, "success", _override_text(run))
    elif run.outcome == "incomplete":
        top = Status(ctx, "pending", f"incomplete (lab failure, re-run needed): {summary}")
    elif run.outcome == "awaiting_approval":
        held = sum(1 for j in run.jobs if j.reason == "pending_approval")
        top = Status(
            ctx,
            "pending",
            f"{held} job{'s' * (held != 1)} wait for approval: /hillab approve {(run.commit or '')[:10]}",
        )
    elif run.outcome == "error":
        top = Status(ctx, "error", run.message or "the run could not start")
    else:
        top = Status(ctx, RUN_STATE.get(run.outcome, "error"), f"{run.outcome}: {summary}")
    out = [top]
    for g in run.gates:
        if overridden and g.result != "passed":
            out.append(Status(f"{ctx}/{g.id}", "success", _override_text(run)))
        else:
            out.append(Status(f"{ctx}/{g.id}", GATE_STATE[g.result], _gate_text(g)))
    return out


# ------------------------------------------------------------------ PR comment
def _cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def comment(
    run: RunRecord,
    tree: ResultsTree | None = None,
    links: dict[str, dict[str, str]] | None = None,
    report_url: str | None = None,
) -> str:
    verdict = "overridden" if run.override else run.outcome
    counts = Counter(j.status for j in run.jobs)
    lines = [
        f"### HIL Lab · {run.project} · **{verdict}**",
        "",
        " · ".join(
            p
            for p in (
                f"commit `{(run.commit or '?')[:10]}`" + (f" on `{run.ref}`" if run.ref else ""),
                f"run [{run.run_id}]({report_url})" if report_url else f"run `{run.run_id}`",
                ci_link(run),
                ", ".join(
                    f"{counts[k]} {k}"
                    for k in ("passed", "failed", "broken", "skipped")
                    if counts[k]
                ),
            )
            if p
        ),
    ]
    if run.approval:
        lines += ["", f"Approved by {run.approval.get('by', '?')} for this commit."]
    if run.override:
        lines += ["", f"> {_cell(_override_text(run, 'Overridden'))}"]
    elif run.outcome == "awaiting_approval":
        held = [S.job_label(j) for j in run.jobs if j.reason == "pending_approval"]
        sha = (run.commit or "")[:10]
        lines += [
            "",
            f"> **Waiting for approval.** This PR comes from a fork, so its code is untrusted: "
            f"{len(held)} job{'s' * (len(held) != 1)} ({_cell(', '.join(held[:6]))}"
            f"{' …' if len(held) > 6 else ''}) will run once a maintainer has reviewed this commit "
            f"and approves it by commenting:",
            ">",
            f"> `/hillab approve {sha}`",
            ">",
            f"> or running `hillab approve {sha}` on the lab. A new push needs a new approval.",
        ]
    elif run.outcome == "incomplete" and pr_closed(run.message):
        lines += [
            "",
            "> **Not run.** This pull request was closed while its run waited for approval. If "
            "you reopen it, push a commit to start a new run.",
        ]
    elif run.outcome == "incomplete":
        lines += [
            "",
            "> No gate failed, but some jobs are broken (station, infrastructure or test defect). The code wasn't proven wrong; it wasn't proven right either: re-run, or `hillab override` if the lab is at fault.",
        ]
    if run.gates:
        lines += ["", "| Gate | Result | Details |", "|---|---|---|"]
        lines += [f"| {g.id} | {g.result} | {_cell(_gate_text(g))} |" for g in run.gates]
    cats = S.categories(run, links)
    if cats:
        lines += [
            "",
            "**Failures by diagnosis**",
            "",
            "| Diagnosis | Jobs | Known issue |",
            "|---|---|---|",
        ]
        for c in cats:
            jobs = ", ".join(c.jobs[:4]) + (f" +{len(c.jobs) - 4}" if len(c.jobs) > 4 else "")
            known = (
                f"[{_cell(c.known.get('note') or 'issue')}]({c.known['url']})" if c.known else ""
            )
            lines.append(f"| `{c.code}` | {len(c.jobs)}: {_cell(jobs)} | {known} |")
    if tree is not None:
        baseline = S.read_baseline(tree, run)
        sizes = S.sizes(tree, run, baseline)
        if sizes:
            vs = f" (vs `{baseline.run_id}`)" if baseline else " (no baseline)"
            lines += [
                "",
                f"**Size**{vs}",
                "",
                "| Build | ROM | Δ ROM | RAM | Δ RAM |",
                "|---|--:|--:|--:|--:|",
            ]
            for s in sizes:
                lines.append(
                    f"| {s.label} | {S.fmt_bytes(s.rom)} | {S.fmt_delta(s.rom, s.base_rom)} | "
                    f"{S.fmt_bytes(s.ram)} | {S.fmt_delta(s.ram, s.base_ram)} |"
                )
    lines += ["", marker(run)]
    return "\n".join(lines)


# ------------------------------------------------------------------ chat
RUN_EVENTS = {
    "passed": "run_passed",
    "failed": "run_failed",
    "incomplete": "run_incomplete",
    "error": "run_error",
}


def chat_message(run: RunRecord, event: str, report_url: str | None) -> str:
    name = f"[{run.run_id}]({report_url})" if report_url else f"`{run.run_id}`"
    where = f"`{run.ref}` @ `{(run.commit or '?')[:10]}`"
    if event == "main_fixed":
        return f"**{run.project}**: {where} passes again (run {name})"
    if event == "run_passed":
        return f"**{run.project}**: {where} passed (run {name}, {run.event})"
    ci = f"\nCI job: {ci_link(run)}" if run.ci_url else ""
    if event == "run_error":
        why = f": {run.message}" if run.message else ""
        return f"**{run.project}**: {where} could not run (run {name}, {run.event}){why}{ci}"
    if event == "run_incomplete":
        broken = [S.job_label(j) for j in run.jobs if j.status == "broken"]
        lines = [
            f"**{run.project}**: {where} is **incomplete**: the lab failed, not the code "
            f"(run {name}, {run.event})"
        ]
        if broken:
            lines.append(
                "broken: "
                + ", ".join(broken[:5])
                + (f" +{len(broken) - 5}" if len(broken) > 5 else "")
            )
        return "\n".join(lines) + ci
    failed = [S.job_label(j) for j in run.jobs if j.status == "failed"]
    cats = S.categories(run)
    lines = [f"**{run.project}**: {where} **failed** (run {name}, {run.event})"]
    gates = [g.id for g in run.gates if g.result == "failed"]
    if gates:
        lines.append("failed gates: " + ", ".join(gates))
    if failed:
        lines.append(
            "failed: " + ", ".join(failed[:5]) + (f" +{len(failed) - 5}" if len(failed) > 5 else "")
        )
    if cats:
        lines.append("by diagnosis: " + ", ".join(f"`{c.code}` x{len(c.jobs)}" for c in cats[:5]))
    return "\n".join(lines) + ci


def chat_events(run: RunRecord, previous_outcome: str | None, branches: list[str]) -> list[str]:
    """The events a finished run is, most specific first: a room is sent the first of them it
    listens for, so a run is one message at most."""
    if run.ref not in branches:
        return []
    out: list[str] = []
    if run.outcome == "failed":
        out.append("main_failed")
    if run.outcome == "passed" and previous_outcome == "failed":
        out.append("main_fixed")
    if run.outcome in RUN_EVENTS:
        out.append(RUN_EVENTS[run.outcome])
    return out


def chat_event(run: RunRecord, previous_outcome: str | None, branches: list[str]) -> str | None:
    """The default rooms' event for a run (``main_failed`` or ``main_fixed``), if any."""
    return next(
        (e for e in chat_events(run, previous_outcome, branches) if e.startswith("main_")), None
    )


STATION_TEXT = {
    "quarantined": "Fix it, then `hillab lab requalify {station}`.",
    "suspect": "A canary checks it before its next job.",
    "drained": "It takes no jobs until `hillab lab undrain {station}`.",
}


# ------------------------------------------------------------------ orchestration
@dataclass
class Publisher:
    home: Home
    config: Config
    http: Http | None = None
    errors: list[str] = field(default_factory=list)
    forge_down: bool = False

    def _forge(self, run: RunRecord) -> tuple[RepoConfig, Forge] | None:
        repo = repo_config(self.config, run)
        if repo is None or repo.forge is None or not run.commit:
            return None
        forge = forge_for(repo, self.http)
        return (repo, forge) if forge else None

    def _try(self, what: str, fn: Any, *a: Any) -> Any:
        if what != "forge" and not what.startswith("notify") and self.forge_down:
            return None
        try:
            return fn(*a)
        except Exception as e:  # one adapter failing mustn't stop the others
            self.errors.append(f"{what}: {e}")
            if isinstance(e, OSError) and not what.startswith("notify"):
                # unreachable (timeout, DNS, refused): skip its other calls this time
                self.forge_down = True
            return None

    def wants(self, run: RunRecord) -> bool:
        """Does a finished or started run publish: a configured repo's, with a forge or chat
        rooms, and not a partial run (a ``--only`` subset)?"""
        cfg = repo_config(self.config, run)
        return (
            cfg is not None
            and (cfg.forge is not None or bool(self.config.notify))
            and not (run.partial)
        )

    def started(self, run: RunRecord, gate_ids: list[str]) -> None:
        if run.partial:  # some jobs only: says nothing about the commit
            return
        found = self._try("forge", self._forge, run)
        if not found or not found[0].forge or not found[0].forge.statuses:
            return
        _, forge = found
        url = run_link(self.config, run)
        for s in statuses(run, gate_ids):
            self._try(
                f"status {s.context}",
                forge.set_status,
                run.commit,
                s.context,
                s.state,
                s.description,
                url,
            )

    def finished(self, run: RunRecord, previous_outcome: str | None = None) -> None:
        if run.partial:
            return
        url = run_link(self.config, run)
        found = self._try("forge", self._forge, run)
        if found:
            repo, forge = found
            assert repo.forge is not None
            if repo.forge.statuses:
                for s in statuses(run):
                    self._try(
                        f"status {s.context}",
                        forge.set_status,
                        run.commit,
                        s.context,
                        s.state,
                        s.description,
                        url,
                    )
            if repo.forge.pr_comment:
                pr = (
                    PullRequest(run.pr)
                    if run.pr is not None
                    else self._try("PR lookup", forge.pull_request_for, run.commit)
                )
                if pr is not None:
                    links = S.TriageLinks(self.home.triage).load()
                    body = comment(run, ResultsTree(self.home.results), links, url)
                    self._try("PR comment", forge.upsert_comment, pr, marker(run), body)
        if repo_config(self.config, run) is None or run.override is not None:
            return
        for target in self.config.notify:
            candidates = chat_events(run, previous_outcome, target.branches)
            ev = next((e for e in candidates if e in target.events), None)
            if ev:
                self._try(
                    f"notify {target.kind}",
                    chat.send,
                    target,
                    chat_message(run, ev, url),
                    self.http,
                    ev,
                )

    def station(self, station: str, state: str, detail: str) -> None:
        """A station became ``state``: tell the rooms that listen for it."""
        if state not in STATION_TEXT:
            return
        why = f": {detail}" if detail else ""
        text = f"station **{station}** {state}{why}. " + STATION_TEXT[state].format(station=station)
        for target in self.config.notify:
            if state in target.events:
                self._try(f"notify {target.kind}", chat.send, target, text, self.http, state)

    def quarantined(self, station: str, detail: str) -> None:
        self.station(station, "quarantined", detail)

    def equipment(self, piece: str, state: str, detail: str, stations: list[str]) -> None:
        """Shared equipment was quarantined (decision 0039): one message, naming its stations,
        to the rooms told of quarantines."""
        if state != "quarantined":
            return
        why = f": {detail}" if detail else ""
        held = ", ".join(f"**{s}**" for s in stations) or "no stations"
        text = (
            f"equipment **{piece}** quarantined{why}. It holds {held}: they take no jobs until "
            f"it's fixed. Replug or power-cycle it, or `hillab lab requalify {piece}`."
        )
        for target in self.config.notify:
            if "equipment_quarantined" in target.events or "quarantined" in target.events:
                self._try(
                    f"notify {target.kind}",
                    chat.send,
                    target,
                    text,
                    self.http,
                    "equipment_quarantined",
                )
