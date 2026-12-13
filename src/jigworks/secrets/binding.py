"""Who gets a secret (decision 0016, section 5.1): a binding against a run and one of its jobs.

Every condition must hold; the first that doesn't is the refusal's reason, named in the job's
``secret_not_bound`` diagnosis:

* the run is ``trusted`` (never ``untrusted`` or ``approved``) and of a configured repo (never a
  local directory: a run whose plan a local client named with ``plan_root`` is one, whatever
  ``repo`` it gives);
* its project is one of the secret's ``projects``;
* its event is one of the secret's ``events``;
* the job's kind is the secret's ``jobs`` (tests, builds or both);
* its ref matches one of ``refs`` (globs): for ``pr`` runs the PR's base branch, and only a
  same-repo PR's head (a branch of the repo holds it); for every other event (``push``,
  ``tag``, ``schedule``, ``manual``, ``submit``) the commit must be reachable from the ref in
  the coordinator's own mirror: whoever names the event or the ref, the mirror decides;
* the worker is in ``workers``, when it pins some (checked for each attempt).
"""

from __future__ import annotations

import fnmatch
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from jigworks.home import SecretConfig


@dataclass(frozen=True)
class RunFacts:
    """What a binding is checked against, from the run's request."""

    trust: str
    repo: str | None
    project: str | None
    event: str
    ref: str | None  # full (refs/heads/main), or short (main): a branch, a tag for tag runs
    commit: str | None
    base_ref: str | None = None  # a PR's base branch
    pr: int | None = None


Git = Callable[[list[str]], bool]  # git arguments in the repo's mirror -> it succeeded


REF_PREFIXES = ("refs/heads/", "refs/tags/")


def pattern_errors(patterns: list[str]) -> list[str]:
    """Why each of a secret's ``refs`` isn't a full ref pattern (R-S4): ``refs/heads/...`` or
    ``refs/tags/...``, globs after the prefix. A short one (``main``) would match a tag of the
    same name as well as the branch."""
    return [
        f"ref {p!r} isn't a full ref: write refs/heads/<branch> or refs/tags/<tag> "
        "(globs allowed after the prefix)"
        for p in patterns
        if not any(p.startswith(x) and len(p) > len(x) for x in REF_PREFIXES)
    ]


def full_refs(ref: str, event: str) -> list[str]:
    """The run's ref as a full ref: a short name is a tag for a ``tag`` run, else a branch
    (never both: a tag named like a branch isn't that branch)."""
    if ref.startswith("refs/"):
        return [ref]
    return [f"refs/tags/{ref}" if event == "tag" else f"refs/heads/{ref}"]


def ref_matches(patterns: list[str], ref: str) -> bool:
    """A full ref against full patterns (``pattern_errors``): no short-name matching."""
    return ref.startswith("refs/") and any(fnmatch.fnmatchcase(ref, p) for p in patterns)


def run_why(run: RunFacts) -> str | None:
    """Why no job of this run may have any secret, or None."""
    if run.trust != "trusted":
        return f"the run is {run.trust}: secrets go to trusted runs only"
    if run.repo is None:
        return "a run from a local directory (or a repo config.yaml doesn't list) gets no secrets"
    return None


def why_not(
    cfg: SecretConfig,
    run: RunFacts,
    job_kind: str,
    *,
    git: Git | None = None,
) -> str | None:
    """None if the binding lets this run's job have the secret; else the failed condition."""
    why = run_why(run)
    if why is not None:
        return why
    if cfg.projects != "*" and run.project not in cfg.projects:
        return f"project {run.project!r} isn't in its projects {list(cfg.projects)}"
    if run.event not in cfg.events:
        return f"event {run.event!r} isn't in its events {list(cfg.events)}"
    kind = "tests" if job_kind == "test" else "builds"
    if cfg.jobs not in ("both", kind):
        return f"it's for {cfg.jobs}, not {kind}"
    if run.event == "pr":
        if not run.base_ref:
            return "the PR's base branch is unknown"
        base = run.base_ref if run.base_ref.startswith("refs/") else f"refs/heads/{run.base_ref}"
        if not ref_matches(cfg.refs, base):
            return f"the PR's base {base} matches none of its refs {cfg.refs}"
        if (
            run.commit is None
            or git is None
            or not git(
                [
                    "for-each-ref",
                    "--count=1",
                    f"--contains={run.commit}",
                    "--format=%(refname)",
                    "refs/heads",
                ]
            )
        ):
            return "the PR's head isn't on a branch of the repo (a fork's PR)"
        return None
    if not run.ref:
        return "the run names no ref"
    candidates = full_refs(run.ref, run.event)
    matching = [r for r in candidates if ref_matches(cfg.refs, r)]
    if not matching:
        return f"ref {run.ref} matches none of its refs {cfg.refs}"
    # Whatever the event: the requester (a client of POST /runs, say) may name it and the ref,
    # so they count only if this coordinator's own fetch shows the commit on the ref.
    if run.commit is None or git is None:
        return f"commit isn't known to be on {matching[0]}"
    if not any(git(["merge-base", "--is-ancestor", run.commit, r]) for r in matching):
        return f"commit {run.commit[:10]} isn't on {' or '.join(matching)} in the mirror"
    return None


def worker_ok(cfg: SecretConfig, worker: str | None) -> str | None:
    """None if the secret may go to this worker (None: the coordinator itself)."""
    if not cfg.workers:
        return None
    if worker is None:
        return f"it's pinned to workers {cfg.workers}; this attempt runs on the coordinator"
    if worker not in cfg.workers:
        return f"worker {worker!r} isn't in its workers {cfg.workers}"
    return None


def mirror_git(repos_dir: Path, repo: str) -> Git:
    """``git`` in the coordinator's mirror of ``repo`` (triggers/git.Mirror's)."""
    from jigworks.triggers.git import Mirror

    path = Mirror(repos_dir, repo).path

    def run(args: list[str]) -> bool:
        if not path.is_dir():
            return False
        try:
            out = subprocess.run(
                ["git", *args], cwd=path, capture_output=True, text=True, timeout=60, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        if args[0] == "for-each-ref":
            return out.returncode == 0 and bool(out.stdout.strip())
        return out.returncode == 0

    return run
