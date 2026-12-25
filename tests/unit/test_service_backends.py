"""The kinds and backends inside the plug-ins: forges, notifiers, sandboxes, secret stores,
audit sinks and mirrors, each from its entry-point group, with a fake registered here."""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from importlib.metadata import EntryPoint
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

from hillab.home import (
    AUDIT_SINKS,
    FORGES,
    MIRRORS,
    NOTIFIERS,
    SANDBOXES,
    SECRET_STORES,
    Config,
    Home,
    MirrorConfig,
    NotifyConfig,
    RepoConfig,
    SandboxConfig,
    SecretConfig,
)
from hillab.util import registry

Register = Callable[[str, str, str], None]


@pytest.fixture
def register(monkeypatch: pytest.MonkeyPatch) -> Iterator[Register]:
    """``register(group, name, "module:attr")``: an entry point as if a package declared it."""
    added: dict[str, list[EntryPoint]] = {}
    real = registry.entry_points

    def entry_points(group: str) -> list[EntryPoint]:
        return [*real(group=group), *added.get(group, [])]

    monkeypatch.setattr(registry, "entry_points", entry_points)

    def add(group: str, name: str, value: str) -> None:
        added.setdefault(group, []).append(EntryPoint(name, value, group))
        registry.clear_all()

    registry.clear_all()
    yield add
    added.clear()
    registry.clear_all()


# ------------------------------------------------------------------ the shared registry
class Thing:
    kind = "thing"

    def go(self) -> None:
        pass


class Other:
    kind = "other"


def test_a_registry_skips_broken_mislabelled_and_second_entries(register, caplog):
    group = "hillab.test_things"
    register(group, "thing", f"{__name__}:Thing")
    register(group, "thing", f"{__name__}:Other")  # a second package: the first wins
    register(group, "broken", "no.such.module:Thing")
    register(group, "other", f"{__name__}:Other")  # no go()
    register(group, "wrong", f"{__name__}:Thing")  # its kind is "thing"
    register(group, "Bad Name", f"{__name__}:Thing")
    things: registry.Registry[type[Any]] = registry.Registry(
        group, "thing kind", attr="kind", needs=("go",)
    )
    with caplog.at_level(logging.WARNING, logger="hillab.util.registry"):
        assert things.names() == ["thing"]
        assert things.get("thing") is Thing
    log = caplog.text
    assert "registered it first" in log and "ModuleNotFoundError" in log
    assert "not a valid name" in log and "needs kind 'wrong'" in log
    with pytest.raises(ValueError, match="registered but did not load"):
        things.require("broken")
    with pytest.raises(ValueError, match=r"unknown thing kind 'nope' \(known: thing\)"):
        things.require("nope")
    assert registry.declared(group) == ("broken", "other", "thing", "wrong")
    assert set(things.failed()) == {"broken", "other", "wrong"}


class FutureForge:
    kind = "future"
    api = 2

    def default_api(self) -> None: ...
    def set_status(self) -> None: ...
    def pull_request_for(self) -> None: ...


def test_a_kind_at_an_unsupported_api_does_not_load(register):
    register(FORGES, "future", f"{__name__}:FutureForge")
    forges = registry.Registry.of(FORGES)
    assert "future" not in forges.names()
    assert "hillab.forges API 2" in forges.failed()["future"]
    assert "github" in forges.names()


# ------------------------------------------------------------------ config: unknown kinds
@pytest.mark.parametrize(
    "raw, match",
    [
        (
            {"repos": [{"url": "https://x/y.git", "forge": {"kind": "githb"}}]},
            r"unknown forge kind 'githb' \(known: forgejo, gitea, github, gitlab",
        ),
        (
            {"notify": [{"kind": "teams", "url": "https://x"}]},
            r"unknown notify kind 'teams' \(known: matrix, ntfy, slack, zulip",
        ),
        ({"sandbox": {"backend": "vm"}}, r"unknown sandbox backend 'vm' \(known: oci"),
        ({"secret_store": {"backend": "vault"}}, r"unknown secret store backend 'vault'"),
        ({"audit": {"backend": "syslog"}}, r"unknown audit backend 'syslog' \(known: files"),
        (
            {"store": {"mirror": {"backend": "gcs", "url": "gs://b"}}},
            r"unknown mirror backend 'gcs' \(known: s3",
        ),
        (
            {"store": {"mirror": {"url": "gs://b", "access_key": "env:A", "secret_key": "env:B"}}},
            "the s3 backend needs s3://",
        ),
        ({"store": {"mirror": {"url": "s3://b", "access_key": "env:A"}}}, "secret_key"),
    ],
)
def test_an_unknown_kind_or_backend_is_a_config_error(raw: dict[str, Any], match: str):
    with pytest.raises(ValidationError, match=match):
        Config.model_validate(raw)


def test_the_defaults_are_the_built_in_backends():
    c = Config.model_validate({"notify": [{"url": "https://x"}]})
    assert c.notify[0].kind == "slack"
    assert (c.sandbox.backend, c.secret_store.backend, c.audit.backend) == ("oci", "files", "files")
    mirror = MirrorConfig(url="s3://b", access_key="env:A", secret_key="env:B")
    assert mirror.backend == "s3"


# ------------------------------------------------------------------ forges
class Bitbucket:
    kind = "bitbucket"
    made: list[tuple[str, str, str]] = []

    def __init__(self, api: str, project: str, token: str, http: Any = None):
        Bitbucket.made.append((api, project, token))

    @classmethod
    def default_api(cls, host: str) -> str:
        return f"https://api.{host}/2.0"

    @classmethod
    def claims_host(cls, host: str) -> bool:
        return host == "bitbucket.org"

    def set_status(self, *a: Any) -> None:
        pass

    def pull_request_for(self, sha: str) -> None:
        return None


def test_a_plug_in_forge_is_configured_and_found_by_its_host(register, monkeypatch):
    from hillab.integrations.forge import GitHub, forge_for

    register(FORGES, "bitbucket", f"{__name__}:Bitbucket")
    monkeypatch.setenv("BB_TOKEN", "t0k")
    Bitbucket.made.clear()
    named = RepoConfig.model_validate(
        {
            "url": "https://bb.acme.dev/fw/app.git",
            "forge": {"kind": "bitbucket", "token": "env:BB_TOKEN"},
        }
    )
    assert isinstance(forge_for(named), Bitbucket)
    by_host = RepoConfig.model_validate(
        {"url": "https://bitbucket.org/fw/app.git", "forge": {"token": "env:BB_TOKEN"}}
    )
    assert isinstance(forge_for(by_host), Bitbucket)
    assert Bitbucket.made == [
        ("https://api.bb.acme.dev/2.0", "fw/app", "t0k"),
        ("https://api.bitbucket.org/2.0", "fw/app", "t0k"),
    ]
    github = RepoConfig.model_validate(
        {"url": "https://github.com/fw/app.git", "forge": {"token": "env:BB_TOKEN"}}
    )
    assert isinstance(forge_for(github), GitHub)


# ------------------------------------------------------------------ notifiers
class Teams:
    kind = "teams"
    sent: list[tuple[str, str, str | None, dict[str, Any]]] = []

    def send(self, target: NotifyConfig, url: str, text: str, http: Any, event: str | None):
        Teams.sent.append((url, text, event, target.options))


def test_a_plug_in_notifier_gets_the_room_its_url_and_options(register, monkeypatch):
    from hillab.integrations import chat

    register(NOTIFIERS, "teams", f"{__name__}:Teams")
    monkeypatch.setenv("TEAMS_URL", "https://teams.example/hook")
    Teams.sent.clear()
    room = NotifyConfig(kind="teams", url="env:TEAMS_URL", options={"card": "compact"})
    chat.send(room, "**fw** failed", event="main_failed")
    assert Teams.sent == [
        ("https://teams.example/hook", "**fw** failed", "main_failed", {"card": "compact"})
    ]


# ------------------------------------------------------------------ sandboxes
class VmBackend:
    name = "vm"

    def __init__(self, engine: str, cfg: SandboxConfig, home: Path):
        self.engine, self.cfg = engine, cfg

    def check(self) -> None:
        pass

    def prepare(self, image: str, *, hillab: bool) -> Any:
        return None

    def command(self, *a: Any, **kw: Any) -> list[str]:
        return ["vm-run"]


def test_the_sandbox_backend_comes_from_config(register, tmp_path):
    from hillab.service.workers.sandbox import OciBackend, Sandbox, SandboxError

    register(SANDBOXES, "vm", f"{__name__}:VmBackend")
    cfg = SandboxConfig(backend="vm", options={"kernel": "/boot/vmlinuz"})
    sb = Sandbox("firecracker", cfg, tmp_path)
    assert isinstance(sb.backend, VmBackend) and sb.backend.engine == "firecracker"
    assert sb.backend.cfg.options == {"kernel": "/boot/vmlinuz"}
    assert isinstance(Sandbox("podman", SandboxConfig(), tmp_path).backend, OciBackend)
    with pytest.raises(SandboxError) as e:
        Sandbox("firecracker", SandboxConfig(), tmp_path)  # oci: podman or docker
    assert e.value.code == "sandbox_unknown"


# ------------------------------------------------------------------ secret stores
class MemoryStore:
    backend = "memory"
    kept: dict[tuple[str, str], tuple[str, SecretConfig]] = {}

    @classmethod
    def from_config(cls, home: Home, cfg: Any) -> MemoryStore:
        return cls()

    def projects(self) -> list[str]:
        return sorted({p for p, _ in self.kept})

    def names(self, project: str) -> list[str]:
        return sorted(n for p, n in self.kept if p == project)

    def binding(self, project: str, name: str) -> SecretConfig | None:
        got = self.kept.get((project, name))
        return got[1] if got else None

    def all(self) -> list[tuple[str, SecretConfig]]:
        return [(p, b) for (p, _), (_, b) in sorted(self.kept.items())]

    def exists(self, project: str, name: str) -> bool:
        return (project, name) in self.kept

    def value(self, cfg: SecretConfig) -> str | None:
        assert isinstance(cfg.projects, list)
        got = self.kept.get((cfg.projects[0], cfg.name))
        return got[0] if got else None

    def set(self, project: str, name: str, value: str, binding: dict[str, Any]) -> SecretConfig:
        cfg = SecretConfig.model_validate({**binding, "name": name, "projects": [project]})
        self.kept[(project, name)] = (value, cfg)
        return cfg

    def remove(self, project: str, name: str) -> bool:
        return self.kept.pop((project, name), None) is not None


def test_secrets_set_and_read_go_to_the_configured_store(register, tmp_path):
    from hillab.audit import MemorySink, installed
    from hillab.principal import Principal
    from hillab.service.secrets import StaticSource
    from hillab.service.secrets.manage import list_secrets, remove_secret, set_secret
    from hillab.service.secrets.store import store_for

    register(SECRET_STORES, "memory", f"{__name__}:MemoryStore")
    MemoryStore.kept.clear()
    home = Home.resolve(tmp_path / "home").ensure()
    config = Config.model_validate({"secret_store": {"backend": "memory"}})
    admin = Principal(kind="local", id="local", name="local")
    with installed(MemorySink()):
        set_secret(
            config,
            home,
            "fw",
            "API_KEY",
            "hunter2",
            {"refs": ["refs/heads/main"]},
            admin,
            via="cli",
        )
        assert [s["name"] for s in list_secrets(config, home, "fw")] == ["API_KEY"]
        source = StaticSource(config, store_for(home, config))
        binding = source.binding("fw", "API_KEY")
        assert binding is not None and source.value(binding) == "hunter2"
        assert not (home.secrets / "fw").exists()  # nothing on disk
        remove_secret(config, home, "fw", "API_KEY", admin, via="cli")
    assert MemoryStore.kept == {}


# ------------------------------------------------------------------ audit sinks
class ListSink:
    backend = "list"
    events: list[dict[str, Any]] = []

    @classmethod
    def from_config(cls, home: Home, cfg: Any) -> ListSink:
        sink = cls()
        sink.options = cfg.options
        return sink

    def write(self, event: dict[str, Any], required: bool) -> None:
        self.events.append(event)


def test_the_audit_backend_comes_from_config(register, tmp_path):
    from hillab.audit import NullSink
    from hillab.service.audit.sink import FileSink, open_sink

    register(AUDIT_SINKS, "list", f"{__name__}:ListSink")
    home = Home.resolve(tmp_path / "home").ensure()
    sink = open_sink(
        home, Config.model_validate({"audit": {"backend": "list", "options": {"a": 1}}})
    )
    assert isinstance(sink, ListSink) and sink.options == {"a": 1}
    assert isinstance(open_sink(home, Config()), FileSink)
    assert isinstance(
        open_sink(home, Config.model_validate({"audit": {"enabled": False}})), NullSink
    )


# ------------------------------------------------------------------ mirrors
class MemoryBucket:
    backend = "memory"
    max_put = 1 << 20

    def __init__(self, url: str):
        self.url = url
        self.objects: dict[str, bytes] = {}

    @classmethod
    def from_config(cls, cfg: MirrorConfig, url: str | None = None) -> MemoryBucket:
        return cls(url or cfg.url)

    def key(self, *parts: str) -> str:
        return "/".join(parts)

    def put(self, key: str, body: bytes | Path, *, sha256: str | None = None) -> None:
        self.objects[key] = body.read_bytes() if isinstance(body, Path) else body

    def get(self, key: str) -> bytes:
        from hillab.service.store.bucket import BucketError

        if key not in self.objects:
            raise BucketError(f"{key}: not found", 404)
        return self.objects[key]

    def describe(self) -> str:
        return self.url


def test_the_mirror_writes_to_the_configured_backend(register, tmp_path):
    from hillab.service.store.bucket import bucket_for
    from hillab.service.store.mirror import Mirror
    from hillab.service.store.s3 import S3

    register(MIRRORS, "memory", f"{__name__}:MemoryBucket")
    cfg = MirrorConfig(backend="memory", url="mem://lab1")
    home = Home.resolve(tmp_path / "home").ensure()
    m = Mirror(home, cfg)
    assert m.sweep(histories=True)
    assert isinstance(m.client, MemoryBucket)
    assert m.client.objects["store-id"].decode().strip() == home.ensure_store_id()
    assert m.status()["url"] == "mem://lab1"
    assert isinstance(bucket_for(MirrorConfig(backend="memory", url="mem://x")), MemoryBucket)
    s3 = MirrorConfig(url="s3://b/p", access_key="env:A", secret_key="env:B")
    assert s3.backend == "s3" and S3.backend == "s3" and "s3" in registry.declared(MIRRORS)


# ------------------------------------------------------------------ identity providers
def test_each_identity_provider_kind_is_one_class():
    from hillab.home import ProviderConfig
    from hillab.service.auth.oidc import KINDS, GitHubProvider, OIDCProvider, provider

    assert (KINDS["github"], KINDS["oidc"]) == (GitHubProvider, OIDCProvider)
    assert set(KINDS) == {"github", "google", "entra", "oidc"}
    gh = ProviderConfig(name="gh", kind="github", client_id="x")
    assert isinstance(provider(gh), GitHubProvider)
    oidc = ProviderConfig(
        name="sso", kind="oidc", client_id="x", allow={"orgs": ["acme"], "users": ["bob"]}
    )
    errors = OIDCProvider.config_errors(oidc, "p")
    assert any("needs its issuer" in e for e in errors)
    assert any("orgs and teams are GitHub's" in e for e in errors)
    assert any("bob" in e for e in errors)
    assert GitHubProvider.stable_logins and not OIDCProvider.stable_logins
