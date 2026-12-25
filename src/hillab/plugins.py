"""Plug-ins (decision 0020): how the optional service and integrations attach to core.

A plug-in is an object registered in the ``hillab.plugins`` entry-point group. It implements
any of the hooks below; core calls each hook through this module and falls back to its own
default when no active plug-in implements it. Core never imports a plug-in's package.

A plug-in is **active** when it is installed and its ``configured(config)`` says yes (usually:
its section of ``config.yaml``, or its entry under ``plugins:``, is present). With none
configured, HIL Lab behaves as the simple setup: tokens, no audit log, no secrets,
priority-then-age scheduling, test code in the coordinator's process.

``HILLAB_PLUGINS`` limits which plug-ins load: ``none``, or a comma-separated list of names.
CI runs the core suite with ``none``.

Each hook's signature is a Protocol in ``hillab.extensions`` (decision 0029), which also
checks a plug-in's ``api`` version at load. Most hooks are called on every active plug-in
that has them. A few take one answer, from the first plug-in in name order that gives one:
those say why one answer is right.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from importlib.metadata import entry_points
from typing import Any, Protocol, runtime_checkable

from hillab import extensions

log = logging.getLogger(__name__)

GROUP = extensions.PLUGINS


@runtime_checkable
class Plugin(Protocol):
    """The one required part of a plug-in. Hooks are optional methods, found by name; each
    hook's signature is a Protocol in ``hillab.extensions``. ``api`` (optional, an int): the
    plug-in API version it was written against, 1 when it doesn't say."""

    name: str

    def configured(self, config: Any) -> bool: ...


def _allowed() -> set[str] | None:
    """Names ``HILLAB_PLUGINS`` allows; None: no limit."""
    raw = os.environ.get("HILLAB_PLUGINS")
    if raw is None:
        return None
    raw = raw.strip()
    if raw in ("", "none"):
        return set()
    return {n.strip() for n in raw.split(",") if n.strip()}


class StartRefused(ValueError):
    """Raised by a plug-in's ``daemon_init``: the daemon mustn't start with this config. The
    message is for whoever starts it."""


_installed: list[Plugin] | None = None
_sources: dict[str, str] = {}  # name -> the distribution and version, or the entry's value
_failed: dict[str, str] = {}  # name -> why it didn't load
_skipped: list[str] = []  # names HILLAB_PLUGINS left out


def installed() -> list[Plugin]:
    """Every plug-in installed and allowed by ``HILLAB_PLUGINS``, in name order. Loaded once."""
    global _installed
    if _installed is None:
        allowed = _allowed()
        found: list[Plugin] = []
        for ep in entry_points(group=GROUP):
            if allowed is not None and ep.name not in allowed:
                _skipped.append(ep.name)
                continue
            dist = getattr(ep, "dist", None)
            source = f"{dist.name} {dist.version}" if dist is not None else ep.value
            try:
                obj = ep.load()
            except Exception as e:  # a broken plug-in must not stop core
                log.exception("plug-in %s failed to load", ep.name)
                _failed[ep.name] = f"{type(e).__name__}: {e}"
                continue
            if not isinstance(obj, Plugin):
                _failed[ep.name] = "not a hillab Plugin (needs name, configured())"
                log.error("plug-in %s is %s", ep.name, _failed[ep.name])
                continue
            refused = extensions.api_refusal(GROUP, obj)
            if refused:
                _failed[ep.name] = refused
                log.error("plug-in %s (%s): %s", ep.name, source, refused)
                continue
            unknown = extensions.unknown_hooks(obj)
            if unknown:
                log.warning(
                    "plug-in %s (%s): %s %s not a hook; misspelled?",
                    ep.name,
                    source,
                    ", ".join(unknown),
                    "is" if len(unknown) == 1 else "are",
                )
            _sources[obj.name] = source
            found.append(obj)
        _installed = sorted(found, key=lambda p: p.name)
    return _installed


def failed() -> dict[str, str]:
    """Plug-ins that are registered but didn't load, name -> why."""
    installed()
    return dict(_failed)


def skipped() -> list[str]:
    """Registered plug-ins ``HILLAB_PLUGINS`` didn't allow."""
    installed()
    return sorted(_skipped)


def source(plugin: Plugin) -> str:
    """Where an installed plug-in comes from: its distribution and version, or its entry."""
    return _sources.get(plugin.name, type(plugin).__module__)


def reset() -> None:
    """Forget what was loaded (tests, and after ``HILLAB_PLUGINS`` changes)."""
    global _installed
    _installed = None
    _sources.clear()
    _failed.clear()
    _skipped.clear()


def active(config: Any) -> list[Plugin]:
    """The installed plug-ins this config turns on."""
    out = []
    for p in installed():
        try:
            if p.configured(config):
                out.append(p)
        except Exception:
            log.exception("plug-in %s: configured() failed; treated as off", p.name)
    return out


def implementing(hook: str, plugins: list[Plugin]) -> Iterator[Any]:
    """The bound ``hook`` method of each plug-in that has one."""
    for p in plugins:
        fn = getattr(p, hook, None)
        if callable(fn):
            yield fn


def get(name: str) -> Plugin | None:
    """An installed plug-in by name (for commands that belong to it)."""
    return next((p for p in installed() if p.name == name), None)


# ------------------------------------------------------------------ hooks, with core defaults
# Each function below is what core calls. A plug-in implements the hook of the same name.


def audit_sink(home: Any, config: Any) -> Any:
    """The sink audit events go to: the first active plug-in's ``audit_sink(home, config)``;
    core's default keeps nothing. One sink: the audit log is a single hash chain, and a
    ``required`` write must succeed or the action is refused, which two sinks could disagree
    on."""
    from hillab.audit import NullSink

    for fn in implementing("audit_sink", active(config)):
        sink = fn(home, config)
        if sink is not None:
            return sink
    return NullSink()


def secrets_broker(config: Any, home: Any) -> Any:
    """Who answers the engine's questions about secrets: the first active plug-in's
    ``secrets_broker(config, home)``; core's default has none, so a job that names a secret
    is refused (``secrets_not_configured``). One broker: a job's secrets must come from one
    place, or two could each answer a name with a different value."""
    from hillab.secrets import NoSecrets

    for fn in implementing("secrets_broker", active(config)):
        broker = fn(config, home)
        if broker is not None:
            return broker
    return NoSecrets()


def config_errors(config: Any) -> list[str]:
    """Errors in plug-ins' config sections (``secrets:``, say): each installed plug-in's
    ``config_errors(config)``, so a mistake is found whether the plug-in is active or not."""
    out: list[str] = []
    for fn in implementing("config_errors", installed()):
        out += fn(config)
    return out


def check_settings(entries: dict[str, dict[str, Any]]) -> tuple[dict[str, Any], list[str]]:
    """``config.yaml``'s ``plugins:`` (decision 0036): each entry validated by its plug-in's
    ``Settings`` model, as a plan's ``with:`` is by its runner's. Returns the models by name and
    the errors, each at ``plugins.<name>.<key>``. An entry for a plug-in ``HILLAB_PLUGINS``
    leaves out, or one that failed to load, is kept unchecked: the same file must load with
    and without it."""
    from hillab.plan import extension_settings

    allowed = _allowed()
    by_name = {p.name: p for p in installed()}
    settings: dict[str, Any] = {}
    errors: list[str] = []
    for name, given in entries.items():
        plugin = by_name.get(name)
        if plugin is None:
            if (allowed is not None and name not in allowed) or name in _failed:
                continue
            known = ", ".join(sorted(by_name)) or "none"
            errors.append(
                f"plugins.{name}: no plug-in of that name is installed (installed: {known})"
            )
            continue
        checked = extension_settings.check(plugin, given)
        errors += [
            f"plugins.{name}{''.join(f'.{p}' for p in loc)}: {why}" for loc, why in checked.errors
        ]
        if checked.settings is not None:
            settings[name] = checked.settings
    return settings, errors


class NullPublisher:
    """Core's publisher: a run is published nowhere."""

    errors: list[str]

    def __init__(self) -> None:
        self.errors = []

    def wants(self, run: Any) -> bool:
        return False

    def started(self, run: Any, gate_ids: list[str]) -> None:
        pass

    def finished(self, run: Any, previous_outcome: str | None = None) -> None:
        pass

    def station(self, station: str, state: str, detail: str) -> None:
        pass

    def quarantined(self, station: str, detail: str) -> None:
        pass

    def equipment(self, piece: str, state: str, detail: str, stations: list[str]) -> None:
        pass


class FanOutPublisher:
    """Every active plug-in's publisher, behind one publisher's interface. A run goes to each
    publisher that wants it; one that raises doesn't stop the others, and what it raised is
    one of ``errors``, after the errors the publishers kept themselves."""

    def __init__(self, publishers: list[tuple[str, Any]]) -> None:
        self.publishers = publishers  # (plug-in name, its publisher)
        self._errors: list[str] = []

    @property
    def errors(self) -> list[str]:
        out: list[str] = []
        for _, pub in self.publishers:
            out += getattr(pub, "errors", None) or []
        return out + self._errors

    def _each(self, call: str, *a: Any, run: Any = None) -> None:
        for name, pub in self.publishers:
            try:
                if run is not None and not pub.wants(run):
                    continue
                getattr(pub, call)(*a)
            except Exception as e:  # one publisher failing mustn't stop the others
                self._errors.append(f"{name}: {e}")

    def wants(self, run: Any) -> bool:
        for name, pub in self.publishers:
            try:
                if pub.wants(run):
                    return True
            except Exception as e:
                self._errors.append(f"{name}: {e}")
        return False

    def started(self, run: Any, gate_ids: list[str]) -> None:
        self._each("started", run, gate_ids, run=run)

    def finished(self, run: Any, previous_outcome: str | None = None) -> None:
        self._each("finished", run, previous_outcome, run=run)

    def station(self, station: str, state: str, detail: str) -> None:
        """A station became ``state`` (``quarantined``, ``suspect`` or ``drained``). A publisher
        without ``station`` (written before it) is still told about a quarantine."""
        for name, pub in self.publishers:
            try:
                if callable(getattr(pub, "station", None)):
                    pub.station(station, state, detail)
                elif state == "quarantined":
                    pub.quarantined(station, detail)
            except Exception as e:  # one publisher failing mustn't stop the others
                self._errors.append(f"{name}: {e}")

    def quarantined(self, station: str, detail: str) -> None:
        self.station(station, "quarantined", detail)

    def equipment(self, piece: str, state: str, detail: str, stations: list[str]) -> None:
        """Shared equipment changed state (decision 0039). A publisher without ``equipment``
        (written before it) isn't told."""
        for name, pub in self.publishers:
            try:
                if callable(getattr(pub, "equipment", None)):
                    pub.equipment(piece, state, detail, stations)
            except Exception as e:  # one publisher failing mustn't stop the others
                self._errors.append(f"{name}: {e}")


def publisher(home: Any, config: Any, http: Any = None) -> Any:
    """Where a run's statuses, PR comment and chat messages go: every active plug-in's
    ``publisher(home, config, http)``, behind a ``FanOutPublisher`` (``wants``, ``started``,
    ``finished``, ``station``, ``quarantined``, and the ``errors`` they met), so a forge and a dashboard
    can both publish. Core's default publishes nowhere. ``http``: tests' recorded replies."""
    pubs: list[tuple[str, Any]] = []
    for p in active(config):
        fn = getattr(p, "publisher", None)
        if not callable(fn):
            continue
        try:
            pub = fn(home, config, http)
        except Exception:  # a broken publisher must not stop the others, or the run
            log.exception("plug-in %s: publisher() failed", p.name)
            continue
        if pub is not None:
            pubs.append((p.name, pub))
    return FanOutPublisher(pubs) if pubs else NullPublisher()


def after_run(config: Any, root: Any, run: Any) -> list[str]:
    """A run is finished and recorded: each active plug-in's ``after_run(config, root, run)``
    (``root``: the checkout the plan came from). Returns the errors, one per plug-in that
    failed: none of them changes the run's outcome."""
    errors: list[str] = []
    for p in active(config):
        fn = getattr(p, "after_run", None)
        if fn is None:
            continue
        try:
            fn(config, root, run)
        except Exception as e:
            errors.append(f"{p.name}: {e}")
    return errors


def stations_ready(daemon: Any) -> None:
    """The daemon's station book exists: each active plug-in's ``stations_ready(daemon)``
    (fair share sets ``daemon.stations.fair``, its usage ledger)."""
    for fn in implementing("stations_ready", active(daemon.config)):
        fn(daemon)


def queue_rank(daemon: Any) -> Any:
    """The admission rank for ``SchedState.claim_next(rank=...)``: the first active plug-in's
    ``queue_rank(daemon)`` that gives one; core's default (None) is priority, then oldest
    first. One rank: the queue has one order, and two ranks can't be combined into one without
    a policy core doesn't have."""
    for fn in implementing("queue_rank", active(daemon.config)):
        key = fn(daemon)
        if key is not None:
            return key
    return None


def daemon_init(daemon: Any) -> None:
    """A daemon was made (not started: tests build apps from one): each active plug-in's
    ``daemon_init(daemon)`` (auth: ``daemon.sessions``, people's logins). It may raise
    ``StartRefused``."""
    for fn in implementing("daemon_init", active(daemon.config)):
        fn(daemon)


def identify(daemon: Any, request: Any, bearer: str, caller: list[Any]) -> Any:
    """Who sent an API request whose credential isn't a token: the first installed plug-in's
    ``identify(daemon, request, bearer, caller)`` that knows it (auth: a session, by bearer or
    cookie, when the daemon has a session store). A plug-in appends whoever it found to
    ``caller`` before refusing them (an audit of the refusal names them), and raises
    HTTPException to refuse. None: nobody. The first that knows the caller answers: a request
    has one sender, and a plug-in that refuses must be final."""
    for fn in implementing("identify", installed()):
        p = fn(daemon, request, bearer, caller)
        if p is not None:
            return p
    return None


def require_fresh(principal: Any, action: str, config: Any) -> None:
    """A person's sensitive action needs a recent login: each installed plug-in's
    ``require_fresh(principal, action, config)``, which raises to refuse (a person exists
    only where a plug-in logged them in)."""
    if config is None:
        return
    for fn in implementing("require_fresh", installed()):
        fn(principal, action, config)


def index_foreign(index: Any) -> None:
    """A rebuilt index belonged to another results tree: each installed plug-in's
    ``index_foreign(index)`` drops what was that tree's (auth: its logins)."""
    for fn in implementing("index_foreign", installed()):
        fn(index)


def stored_credential(url: str) -> str | None:
    """What this machine keeps for a coordinator at ``url`` (``hillab login``'s session): the
    first installed plug-in's ``stored_credential(url)``; None: nothing. One credential: a
    request carries one bearer, so a second store's could only go unused."""
    for fn in implementing("stored_credential", installed()):
        got = fn(url)
        if got:
            return got
    return None


def worker_sandbox(kind: str, config: Any, root: Any) -> Any:
    """A sandbox of ``kind`` for this worker's untrusted attempts: the first installed
    plug-in's ``worker_sandbox(kind, config, root)`` (ValueError: it can't run here). None:
    no plug-in runs workers. One plug-in: an attempt runs in one sandbox."""
    for fn in implementing("worker_sandbox", installed()):
        return fn(kind, config, root)
    return None


def worker_jobs(home: Any, offers: Any, artifact_path: Any, **kw: Any) -> Any:
    """The jobs a worker takes from its coordinator: the first installed plug-in's
    ``worker_jobs(home, offers, artifact_path, **kw)``. None: no plug-in runs workers. One
    plug-in: a worker takes each job once, from one loop."""
    for fn in implementing("worker_jobs", installed()):
        return fn(home, offers, artifact_path, **kw)
    return None


def decide_pr(daemon: Any, repo: Any, trigger: Any) -> Any:
    """Whether to run a PR head the poller found, and its trust: the first active plug-in's
    ``decide_pr(daemon, repo, trigger)`` (the forge's: who wrote it). Core's default runs it
    untrusted: it waits for ``hillab approve`` before any hardware job. One answer: a PR head
    runs once, with one trust, and core has no rule for weighing one plug-in's trust against
    another's."""
    from hillab.sched.approvals import PrDecision

    for fn in implementing("decide_pr", active(daemon.config)):
        d = fn(daemon, repo, trigger)
        if d is not None:
            return d
    return PrDecision(True, "untrusted", why="no forge plug-in: PR authors can't be checked")


def comment_refusal(
    daemon: Any, repo: str | None, login: str, author_id: int | str | None
) -> str | None:
    """Why a PR comment's author can't approve, from any active plug-in's
    ``comment_refusal(daemon, repo, login, author_id)`` (auth's: they're suspended); None:
    nothing against it. A plug-in that fails refuses: it might have said no."""
    for p in active(daemon.config):
        for fn in implementing("comment_refusal", [p]):
            try:
                why = fn(daemon, repo, login, author_id)
            except Exception:
                log.exception("plug-in %s: comment_refusal() failed; refused", p.name)
                why = f"the {p.name} plug-in couldn't check who may approve"
            if why:
                return why
    return None


def after_poll(daemon: Any, repo: Any) -> list[str]:
    """A repo was polled: each active plug-in's ``after_poll(daemon, repo)`` (the forge's:
    ``/hillab approve`` comments). Returns the errors, one per plug-in that failed."""
    errors: list[str] = []
    for p in active(daemon.config):
        fn = getattr(p, "after_poll", None)
        if fn is None:
            continue
        try:
            fn(daemon, repo)
        except Exception as e:
            errors.append(f"{p.name}: {e}")
    return errors


def on_start(daemon: Any) -> None:
    """The daemon has its index and writer lock: each active plug-in's ``start(daemon)``."""
    for fn in implementing("start", active(daemon.config)):
        fn(daemon)


def on_ready(daemon: Any) -> None:
    """The daemon's start has redacted what a stopped daemon left: each active plug-in's
    ``ready(daemon)`` (the mirror starts uploading)."""
    for fn in implementing("ready", active(daemon.config)):
        fn(daemon)


def mirror_status(home: Any, config: Any, daemon: Any = None) -> dict[str, Any]:
    """The store mirror's state for ``GET /store``: the first active plug-in's
    ``mirror_status(home, config, daemon)``; core's default has none. One status:
    ``config.yaml`` has one ``store.mirror``, so one plug-in mirrors the store."""
    for fn in implementing("mirror_status", active(config)):
        got = fn(home, config, daemon)
        if got is not None:
            return got
    return {"configured": False}


def readiness(daemon: Any) -> list[str]:
    """``/readyz``'s codes from plug-ins: each active plug-in's ``readiness(daemon)`` (the
    audit log: ``audit`` when its directory can't be written)."""
    out: list[str] = []
    for fn in implementing("readiness", active(daemon.config)):
        out += fn(daemon)
    return out


def on_stop(daemon: Any) -> None:
    """The daemon is stopping: each active plug-in's ``stop(daemon)``, in reverse order."""
    for fn in reversed(list(implementing("stop", active(daemon.config)))):
        fn(daemon)


def status(daemon: Any) -> dict[str, Any]:
    """Entries for ``/status``: each active plug-in's ``status(daemon)``, merged."""
    out: dict[str, Any] = {}
    for fn in implementing("status", active(daemon.config)):
        out.update(fn(daemon))
    return out


def metadata() -> list[Any]:
    """SQLAlchemy MetaData of plug-ins' tables in the index's database. Every installed
    plug-in's, configured or not, so the database's tables don't depend on config."""
    out: list[Any] = []
    for fn in implementing("metadata", installed()):
        out += fn()
    return out


def rebuild_index(index: Any, results_root: Any, dirs: dict[str, Any]) -> None:
    """The index was rebuilt from the results tree: each installed plug-in's
    ``rebuild_index(index, results_root, dirs)`` refills its own tables. ``dirs`` may name a
    plug-in's own directory (``{"audit": path}``); a plug-in picks its default otherwise."""
    for fn in implementing("rebuild_index", installed()):
        fn(index, results_root, dirs)


def offline_audit_sink(home: Any) -> Any:
    """The audit sink for a CLI command that changes state with no daemon running: the home's
    config decides, as for the daemon (a broken config.yaml: the defaults)."""
    try:
        config = home.config()
    except Exception:
        from hillab.home import Config

        config = Config()
    return audit_sink(home, config)


def routers(daemon: Any, need: Any, *, tcp: bool) -> list[Any]:
    """FastAPI routers of the active plug-ins: each one's ``routers(daemon, need, tcp=tcp)``.
    ``need(scope)`` is the API's permission dependency, as for core's routes."""
    config = getattr(daemon, "config", None)
    plugs = active(config) if config is not None else installed()
    out: list[Any] = []
    for fn in implementing("routers", plugs):
        out += fn(daemon, need, tcp=tcp)
    return out


def register_commands(app: Any) -> None:
    """Each installed plug-in's ``commands(app)`` adds its commands to the CLI. Commands are
    there whether or not the plug-in is configured: they say so when it isn't."""
    for fn in implementing("commands", installed()):
        try:
            fn(app)
        except Exception:
            log.exception("plug-in commands failed to register")
