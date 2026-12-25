"""The extension contract (decision 0029): API versions, and the plug-in hooks as Protocols.

HIL Lab loads three kinds of extension from entry-point groups: plug-ins (``hillab.plugins``,
decision 0020), drivers (``hillab.drivers``, decision 0021) and runners (``hillab.runners``,
decision 0025, section 6). Each may say which version of its group's API it was written
against, with an ``api`` attribute; one that doesn't is taken to be at version 1. An extension
at a version this HIL Lab doesn't support doesn't load, and the reason is kept with the other
load failures, for ``hillab extensions`` to show.

The Protocols below are each plug-in hook's signature. A plug-in may name the ones it
implements as base classes, so pyright checks its methods against them::

    from hillab.extensions import AfterRunHook

    class Notes(AfterRunHook):
        name = "notes"

        def configured(self, config): ...
        def after_run(self, config, root, run): ...
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from hillab.audit import Sink
    from hillab.home import Config, Home
    from hillab.records.models import RunRecord
    from hillab.sched.approvals import PrDecision
    from hillab.sched.daemon import Daemon
    from hillab.secrets import Broker

PLUGINS = "hillab.plugins"
DRIVERS = "hillab.drivers"
RUNNERS = "hillab.runners"
BUILD_SYSTEMS = "hillab.build_systems"

# Groups that fill a ``kind:`` or ``backend:`` in config.yaml, report formats and build
# systems (a plan's ``system:``). Each is a ``util.registry.Registry``; the plug-in (or core
# module) that uses a group loads it.
FORGES = "hillab.forges"
NOTIFIERS = "hillab.notifiers"
SANDBOXES = "hillab.sandboxes"
SECRET_STORES = "hillab.secret_stores"
AUDIT_SINKS = "hillab.audit_sinks"
MIRRORS = "hillab.mirrors"
REPORTERS = "hillab.reporters"
PROVIDERS = "hillab.providers"


@dataclass(frozen=True)
class Kinds:
    """One registry group: what its entries are called in messages, the attribute that must
    match an entry's name, and the methods an entry must have."""

    what: str
    attr: str
    needs: tuple[str, ...] = ()


KINDS: dict[str, Kinds] = {
    FORGES: Kinds("forge kind", "kind", ("default_api", "set_status", "pull_request_for")),
    NOTIFIERS: Kinds("notify kind", "kind", ("send",)),
    SANDBOXES: Kinds("sandbox backend", "name", ("check", "prepare", "command")),
    SECRET_STORES: Kinds("secret store backend", "backend", ("from_config", "binding")),
    AUDIT_SINKS: Kinds("audit backend", "backend", ("from_config", "write")),
    MIRRORS: Kinds("mirror backend", "backend", ("from_config", "put", "get")),
    REPORTERS: Kinds("report format", "name", ("write",)),
    PROVIDERS: Kinds("provider", "name", ("requires", "open")),
    BUILD_SYSTEMS: Kinds(
        "build system",
        "name",
        (
            "command",
            "extra_files",
            "cwd",
            "environment",
            "sizes",
            "tool_versions",
            "check_toolchain",
            "toolchain_names",
            "preflight",
            "requirements",
        ),
    ),
}

GROUPS = (PLUGINS, DRIVERS, RUNNERS, *KINDS)

# The API versions of each group this HIL Lab loads. The first is the current one, which an
# extension without ``api`` is taken to be at. A change that breaks extensions adds a version;
# an old one stays here for as long as core still supports it.
SUPPORTED: dict[str, tuple[int, ...]] = {group: (1,) for group in GROUPS}


def api_of(group: str, ext: Any) -> Any:
    """The API version ``ext`` says it was written against; the group's current one if it
    doesn't say."""
    return getattr(ext, "api", SUPPORTED[group][0])


def api_refusal(group: str, ext: Any) -> str | None:
    """Why ``ext`` can't load at its API version, or None when it can."""
    version = api_of(group, ext)
    supported = SUPPORTED[group]
    if isinstance(version, int) and not isinstance(version, bool) and version in supported:
        return None
    versions = ", ".join(str(v) for v in supported)
    return f"it needs {group} API {version!r}; this HIL Lab supports {versions}"


# ------------------------------------------------------------------ plug-in hooks
# One Protocol per hook. Core calls each through the function of the same name in
# hillab.plugins (``start``, ``ready``, ``stop`` and ``commands`` through ``on_start``,
# ``on_ready``, ``on_stop`` and ``register_commands``).


class Publisher(Protocol):
    """What the ``publisher`` hook returns: where a run's statuses and messages go.

    It may also have ``station(station, state, detail)``, called when a station becomes
    ``quarantined``, ``suspect`` or ``drained``. One without it is told about quarantines
    through ``quarantined``. And ``equipment(piece, state, detail, stations)``, called when
    shared equipment changes state (decision 0039); one without it isn't told."""

    errors: list[str]

    def wants(self, run: RunRecord) -> bool: ...

    def started(self, run: RunRecord, gate_ids: list[str]) -> None: ...

    def finished(self, run: RunRecord, previous_outcome: str | None = None) -> None: ...

    def quarantined(self, station: str, detail: str) -> None: ...


class AuditSinkHook(Protocol):
    def audit_sink(self, home: Home, config: Config) -> Sink | None: ...


class SecretsBrokerHook(Protocol):
    def secrets_broker(self, config: Config, home: Home) -> Broker | None: ...


class ConfigErrorsHook(Protocol):
    def config_errors(self, config: Config) -> list[str]: ...


class PublisherHook(Protocol):
    def publisher(self, home: Home, config: Config, http: Any) -> Publisher | None: ...


class AfterRunHook(Protocol):
    def after_run(self, config: Config, root: Path, run: RunRecord) -> None: ...


class StationsReadyHook(Protocol):
    def stations_ready(self, daemon: Daemon) -> None: ...


class QueueRankHook(Protocol):
    def queue_rank(self, daemon: Daemon) -> Callable[[dict[str, Any]], tuple[Any, ...]] | None: ...


class DaemonInitHook(Protocol):
    def daemon_init(self, daemon: Daemon) -> None: ...


class IdentifyHook(Protocol):
    def identify(self, daemon: Daemon, request: Any, bearer: str, caller: list[Any]) -> Any: ...


class RequireFreshHook(Protocol):
    def require_fresh(self, principal: Any, action: str, config: Config) -> None: ...


class IndexForeignHook(Protocol):
    def index_foreign(self, index: Any) -> None: ...


class StoredCredentialHook(Protocol):
    def stored_credential(self, url: str) -> str | None: ...


class WorkerSandboxHook(Protocol):
    def worker_sandbox(self, kind: str, config: Any, root: Any) -> Any: ...


class WorkerJobsHook(Protocol):
    def worker_jobs(self, home: Any, offers: Any, artifact_path: Any, **kw: Any) -> Any: ...


class DecidePrHook(Protocol):
    def decide_pr(self, daemon: Daemon, repo: Any, trigger: Any) -> PrDecision | None: ...


class AfterPollHook(Protocol):
    def after_poll(self, daemon: Daemon, repo: Any) -> None: ...


class CommentRefusalHook(Protocol):
    def comment_refusal(
        self, daemon: Daemon, repo: str | None, login: str, author_id: int | str | None
    ) -> str | None: ...


class StartHook(Protocol):
    def start(self, daemon: Daemon) -> None: ...


class ReadyHook(Protocol):
    def ready(self, daemon: Daemon) -> None: ...


class StopHook(Protocol):
    def stop(self, daemon: Daemon) -> None: ...


class MirrorStatusHook(Protocol):
    def mirror_status(self, home: Home, config: Config, daemon: Any) -> dict[str, Any] | None: ...


class ReadinessHook(Protocol):
    def readiness(self, daemon: Daemon) -> list[str]: ...


class StatusHook(Protocol):
    def status(self, daemon: Daemon) -> dict[str, Any]: ...


class MetadataHook(Protocol):
    def metadata(self) -> list[Any]: ...


class RebuildIndexHook(Protocol):
    def rebuild_index(self, index: Any, results_root: Path, dirs: dict[str, Any]) -> None: ...


class RoutersHook(Protocol):
    def routers(self, daemon: Any, need: Any, *, tcp: bool) -> list[Any]: ...


class CommandsHook(Protocol):
    def commands(self, app: Any) -> None: ...


# Hook name -> its Protocol. A plug-in's public method that isn't here is reported at load
# (a typo such as ``audit_snk`` would otherwise be ignored without a word).
HOOKS: dict[str, type] = {
    "audit_sink": AuditSinkHook,
    "secrets_broker": SecretsBrokerHook,
    "config_errors": ConfigErrorsHook,
    "publisher": PublisherHook,
    "after_run": AfterRunHook,
    "stations_ready": StationsReadyHook,
    "queue_rank": QueueRankHook,
    "daemon_init": DaemonInitHook,
    "identify": IdentifyHook,
    "require_fresh": RequireFreshHook,
    "index_foreign": IndexForeignHook,
    "stored_credential": StoredCredentialHook,
    "worker_sandbox": WorkerSandboxHook,
    "worker_jobs": WorkerJobsHook,
    "decide_pr": DecidePrHook,
    "after_poll": AfterPollHook,
    "comment_refusal": CommentRefusalHook,
    "start": StartHook,
    "ready": ReadyHook,
    "stop": StopHook,
    "mirror_status": MirrorStatusHook,
    "readiness": ReadinessHook,
    "status": StatusHook,
    "metadata": MetadataHook,
    "rebuild_index": RebuildIndexHook,
    "routers": RoutersHook,
    "commands": CommandsHook,
}

# A plug-in's public names that aren't hooks. ``Settings``: the model of its entry under
# ``plugins:`` in config.yaml (decision 0036).
NOT_HOOKS = frozenset({"name", "configured", "api", "Settings"})


def unknown_hooks(plugin: Any) -> list[str]:
    """``plugin``'s public methods that are neither a hook nor one of ``NOT_HOOKS``."""
    out = []
    for attr in dir(plugin):
        if attr.startswith("_") or attr in HOOKS or attr in NOT_HOOKS:
            continue
        if callable(getattr(plugin, attr, None)):
            out.append(attr)
    return out
