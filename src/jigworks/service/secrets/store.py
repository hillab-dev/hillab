"""The secret store: ``<home>/secrets/<project>/NAME.value`` (0600, in 0700 directories) and
its binding, ``NAME.yaml`` (decision 0016, section 5.1). Written by ``jigworks secret set``
or ``PUT /secrets/{project}/{name}``; read for each attempt, so a new value applies to the next
one."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

from jigworks.home import SecretConfig

NAME = re.compile(r"^[A-Z][A-Z0-9_]{0,63}$")
PROJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")


class StoreError(ValueError):
    pass


def check_names(project: str, name: str) -> None:
    if not PROJECT.match(project):
        raise StoreError(f"bad project name {project!r}")
    if not NAME.match(name):
        raise StoreError(f"bad secret name {name!r}: A-Z, 0-9 and _, starting with a letter")


class SecretStore:
    def __init__(self, root: Path):
        self.root = root

    def _dir(self, project: str) -> Path:
        return self.root / project

    def paths(self, project: str, name: str) -> tuple[Path, Path]:
        check_names(project, name)
        d = self._dir(project)
        return d / f"{name}.value", d / f"{name}.yaml"

    # ------------------------------------------------------------------ reading
    def projects(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(p.name for p in self.root.iterdir() if p.is_dir() and PROJECT.match(p.name))

    def names(self, project: str) -> list[str]:
        d = self._dir(project)
        if not PROJECT.match(project) or not d.is_dir():
            return []
        return sorted(p.stem for p in d.glob("*.yaml") if NAME.match(p.stem))

    def binding(self, project: str, name: str) -> SecretConfig | None:
        """The binding of a stored secret (its ``file`` is the value's path), or None."""
        value, meta = self.paths(project, name)
        if not meta.is_file():
            return None
        from jigworks.util.yamlio import load_yaml

        data = load_yaml(meta).data or {}
        data = {k: v for k, v in data.items() if k not in ("value", "file", "projects", "name")}
        return SecretConfig.model_validate(
            {**data, "name": name, "projects": [project], "file": str(value)}
        )

    def all(self) -> list[tuple[str, SecretConfig]]:
        out = []
        for project in self.projects():
            for name in self.names(project):
                b = self.binding(project, name)
                if b is not None:
                    out.append((project, b))
        return out

    # ------------------------------------------------------------------ writing
    def set(self, project: str, name: str, value: str, binding: dict[str, Any]) -> SecretConfig:
        """Write the value (0600) and its binding; returns the binding as stored."""
        if not value:
            raise StoreError("an empty value")
        value_path, meta = self.paths(project, name)
        cfg = SecretConfig.model_validate(
            {**binding, "name": name, "projects": [project], "file": str(value_path)}
        )
        if not cfg.refs:
            raise StoreError("a secret needs refs (the branches or tags it's for)")
        for d in (self.root, self._dir(project)):
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(d, 0o700)
        _write_private(value_path, value.encode())
        meta_doc = cfg.model_dump(mode="json", by_alias=True, exclude={"name", "value", "file"})
        meta_doc.pop("projects", None)
        # JSON is YAML: the binding stays readable and editable
        _write_private(meta, (json.dumps(meta_doc, indent=2) + "\n").encode())
        return cfg

    def remove(self, project: str, name: str) -> bool:
        value, meta = self.paths(project, name)
        found = meta.exists() or value.exists()
        if value.exists():
            # overwrite before unlinking: what's on disk stays no longer than it must
            size = value.stat().st_size
            with value.open("r+b") as f:
                f.write(b"\0" * size)
                f.flush()
                os.fsync(f.fileno())
        value.unlink(missing_ok=True)
        meta.unlink(missing_ok=True)
        return found


def _write_private(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())
    tmp.replace(path)


def read_value(cfg: SecretConfig) -> str | None:
    """A secret's value now (``env:NAME`` or a file), or None if it isn't there."""
    if cfg.value is not None and cfg.value.startswith("env:"):
        return os.environ.get(cfg.value[4:].strip()) or None
    from jigworks.service.secrets import file_path

    p = file_path(cfg)  # a literal value is refused by validate_config: never used
    if p is not None:
        try:
            text = p.read_text()
        except OSError:
            return None
        return text.removesuffix("\n") or None
    return None
