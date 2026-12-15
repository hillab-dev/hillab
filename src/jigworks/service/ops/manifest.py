"""A backup's ``MANIFEST.json`` (decision 0017, section 3.7): the archive's first member.

It says what the archive holds and what the home looked like when it was taken, so a restore
can check both: a sha256 per member, each audit file's length and last line's hash, the run
count and the index's counts. It names the index's backend kind, never its URL (which may hold
a password)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

FORMAT = "jigworks-backup/1"
NAME = "MANIFEST.json"


class ManifestError(ValueError):
    """Not a Jigworks backup, or one this Jigworks can't read."""


@dataclass
class Member:
    """One file of the archive: its name in the archive, sha256, size and mode."""

    name: str
    sha256: str
    size: int
    mode: int
    kind: str  # records, log, state, artifacts


@dataclass
class AuditTail:
    """How much of an audit file the archive holds: up to its last complete line."""

    length: int
    last: str | None  # that line's hash (audit.chain.line_hash), None for an empty file


@dataclass
class Manifest:
    version: str  # Jigworks's
    created: str  # ISO time the backup started
    hostname: str
    home: str
    index_backend: str | None  # sqlite, postgresql... (None: no index)
    runs: int  # run directories with a run.json
    # runs queued then (placeholders: the index has no row for them, a rebuild has)
    queued: list[str] = field(default_factory=list)
    counts: dict[str, int] | None = None  # Index.counts() once the files were read
    counts_before: dict[str, int] | None = None  # ... and before: equal when nothing ran
    audit: dict[str, AuditTail] = field(default_factory=dict)
    members: list[Member] = field(default_factory=list)
    no_secrets: bool = False
    with_artifacts: bool = False
    left_out: list[str] = field(default_factory=list)  # what --no-secrets left out, and why
    notes: list[str] = field(default_factory=list)  # warnings, e.g. credentials still in it
    # the durable paths inside the home, by their archive names: a restore writes only there
    # (and in external/N/, artifacts/); None: an archive older than this list
    durable: list[str] | None = None
    # an inventory outside the home: its archive prefix -> where it was
    external: dict[str, str] = field(default_factory=dict)
    format: str = FORMAT

    @property
    def settled(self) -> bool:
        """Nothing changed the index while the files were read."""
        return self.counts == self.counts_before

    def member(self, name: str) -> Member | None:
        return next((m for m in self.members if m.name == name), None)

    def to_json(self) -> dict[str, Any]:
        d = asdict(self)
        return {"format": d.pop("format"), **d}

    def to_bytes(self) -> bytes:
        return (json.dumps(self.to_json(), indent=2, sort_keys=False) + "\n").encode()

    @classmethod
    def from_json(cls, d: Any) -> Manifest:
        if not isinstance(d, dict) or d.get("format") != FORMAT:
            got = d.get("format") if isinstance(d, dict) else None
            raise ManifestError(f"not a {FORMAT} manifest (format: {got!r})")
        try:
            return cls(
                version=str(d["version"]),
                created=str(d["created"]),
                hostname=str(d["hostname"]),
                home=str(d["home"]),
                index_backend=d.get("index_backend"),
                runs=int(d["runs"]),
                queued=list(d.get("queued") or []),
                counts=d.get("counts"),
                counts_before=d.get("counts_before"),
                audit={k: AuditTail(**v) for k, v in (d.get("audit") or {}).items()},
                members=[Member(**m) for m in d.get("members") or []],
                no_secrets=bool(d.get("no_secrets")),
                with_artifacts=bool(d.get("with_artifacts")),
                left_out=list(d.get("left_out") or []),
                notes=[str(x) for x in d.get("notes") or []],
                durable=None if d.get("durable") is None else [str(x) for x in d["durable"]],
                external=dict(d.get("external") or {}),
            )
        except (KeyError, TypeError, ValueError) as e:
            raise ManifestError(f"a broken manifest: {e}") from e

    @classmethod
    def from_bytes(cls, raw: bytes) -> Manifest:
        try:
            d = json.loads(raw)
        except ValueError as e:
            raise ManifestError(f"{NAME} isn't JSON: {e}") from e
        return cls.from_json(d)
