"""Listing, setting and removing secrets (decision 0016, section 5.4), for ``jigworks secret``
and the API. Nothing here returns a value."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from jigworks.service.secrets.store import SecretStore, StoreError, check_names

if TYPE_CHECKING:
    from jigworks.home import Config, Home, SecretConfig
    from jigworks.principal import Actor, Principal


class ConfigDefined(StoreError):
    """The secret is defined in config.yaml: read-only here (409)."""


class NotFound(StoreError):
    pass


def describe(cfg: SecretConfig, project: str | None, source: str) -> dict[str, Any]:
    """A secret's name and binding (never its value)."""
    return {
        "name": cfg.name,
        "project": project,
        "projects": cfg.projects if cfg.projects == "*" else list(cfg.projects),
        "source": source,  # config (read-only) or store
        "refs": list(cfg.refs),
        "events": list(cfg.events),
        "jobs": cfg.jobs,
        "workers": list(cfg.workers),
        "as": cfg.as_,
        "from": cfg.value if cfg.value is not None and source == "config" else "file",
    }


def list_secrets(config: Config, home: Home, project: str | None = None) -> list[dict[str, Any]]:
    """Every secret, config's first; ``project``: those bound to it."""
    out: list[dict[str, Any]] = []
    for s in config.secrets:
        projects = ["*"] if s.projects == "*" else list(s.projects)
        for p in projects:
            if project is None or p in (project, "*"):
                out.append(describe(s, None if p == "*" else p, "config"))
    for p, cfg in SecretStore(home.secrets).all():
        if project is None or p == project:
            out.append(describe(cfg, p, "store"))
    return out


def config_defines(config: Config, project: str, name: str) -> bool:
    return any(
        s.name == name and (s.projects == "*" or project in s.projects) for s in config.secrets
    )


def set_secret(
    config: Config,
    home: Home,
    project: str,
    name: str,
    value: str,
    binding: dict[str, Any],
    actor: Principal | Actor,
    *,
    via: str,
) -> dict[str, Any]:
    """Store a value and its binding; audited (required) before it's written."""
    from jigworks.home import SecretConfig
    from jigworks.service import audit

    check_names(project, name)
    if config_defines(config, project, name):
        raise ConfigDefined(f"{name} is defined in config.yaml for {project}: change it there")
    if not value:
        raise StoreError("an empty value")
    store = SecretStore(home.secrets)
    # the binding checked before anything is recorded or written
    cfg = SecretConfig.model_validate(
        {**binding, "name": name, "projects": [project], "file": "/dev/null"}
    )
    if not cfg.refs:
        raise StoreError("a secret needs refs (the branches or tags it's for)")
    from jigworks.service.secrets.binding import pattern_errors

    if bad := pattern_errors(list(cfg.refs)):
        raise StoreError("; ".join(bad))
    replaced = store.binding(project, name) is not None
    audit.emit(
        "secret.set",
        actor=actor,
        subject=audit.Subject("secret", f"{project}/{name}"),
        project=project,
        name=name,
        refs=list(cfg.refs),
        events=list(cfg.events),
        jobs=cfg.jobs,
        workers=list(cfg.workers),
        delivery=cfg.as_,
        replaced=replaced,
        via=via,
    )
    stored = store.set(project, name, value, binding)
    return describe(stored, project, "store")


def remove_secret(
    config: Config, home: Home, project: str, name: str, actor: Principal | Actor, *, via: str
) -> None:
    from jigworks.service import audit

    check_names(project, name)
    if config_defines(config, project, name):
        raise ConfigDefined(f"{name} is defined in config.yaml for {project}: remove it there")
    store = SecretStore(home.secrets)
    if store.binding(project, name) is None and not store.paths(project, name)[0].exists():
        raise NotFound(f"no secret {name} for {project}")
    audit.emit(
        "secret.removed",
        actor=actor,
        subject=audit.Subject("secret", f"{project}/{name}"),
        project=project,
        name=name,
        via=via,
    )
    store.remove(project, name)
