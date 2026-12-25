"""``hillab restore``: a backup into an empty home and index (decision 0017, section 3.8).

In order: the writer lock (no daemon may run); the home and index must be empty (``force``
empties them); the archive is extracted to a staging directory inside the home, every member
checked (names, types, hashes) before anything moves into place; modes are set; runs that were
queued or running are finished as ``error``; the index is rebuilt and the audit log refilled
and verified; the counts are compared with the manifest; ``home.restored`` is recorded.
"""

from __future__ import annotations

import errno
import hashlib
import os
import re
import secrets
import shutil
import tarfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import IO, Any

from hillab.home import Config, Home
from hillab.service.ops.backup import EXTERNAL, member_name_ok
from hillab.service.ops.manifest import NAME, Manifest, ManifestError

# directories and files that hold credentials or the log: owner only
PRIVATE_DIRS = ("audit", "secrets", "auth", "agents")
PRIVATE_FILES = ("tokens.json", "config.yaml")


class RestoreRefused(Exception):
    """The home or index isn't empty, or a daemon runs on it (exit 2)."""


class BadArchive(Exception):
    """The archive is broken, tampered with or unsafe (exit 1): nothing was put in place."""


class PartiallyRestored(Exception):
    """Putting the files in place failed after the home was changed (exit 1): what's there is
    part of the backup, maybe after ``--force`` emptied the home. Fix the cause and restore
    again with ``--force``."""


@dataclass
class Restored:
    manifest: Manifest
    files: int = 0
    settled: list[str] = field(default_factory=list)
    counts: dict[str, int] | None = None
    mismatches: dict[str, tuple[Any, int]] = field(default_factory=dict)
    audit_problems: list[str] = field(default_factory=list)
    audit_recorded: bool = False
    audit_error: str | None = None
    notes: list[str] = field(default_factory=list)
    access: dict[str, Any] | None = None  # who has access now, as `hillab access list --json`
    access_error: str | None = None

    @property
    def ok(self) -> bool:
        return not self.mismatches and not self.audit_problems and self.audit_error is None

    def to_json(self) -> dict[str, Any]:
        m = self.manifest
        return {
            "backup": {
                "created": m.created,
                "hostname": m.hostname,
                "version": m.version,
                "runs": m.runs,
                "no_secrets": m.no_secrets,
            },
            "files": self.files,
            "settled": self.settled,
            "counts": self.counts,
            "expected": m.counts,
            "mismatches": {k: {"expected": e, "got": g} for k, (e, g) in self.mismatches.items()},
            "audit_problems": self.audit_problems,
            "audit_recorded": self.audit_recorded,
            "audit_error": self.audit_error,
            "notes": self.notes,
            "access": self.access,
            "access_error": self.access_error,
        }


# ------------------------------------------------------------------ the index's tables
def hillab_metadata() -> list[Any]:
    """Every MetaData whose tables HIL Lab keeps in the index's database: the index's own,
    the audit log's and people's sessions'."""
    from hillab.records.migrations import _metadatas

    return _metadatas()


def _table_names() -> set[str]:
    return {t for md in hillab_metadata() for t in md.tables}


def index_tables(location: Path | str) -> list[str]:
    """The HIL Lab tables the index's database has (none is made if it's missing)."""
    from sqlalchemy import create_engine
    from sqlalchemy import inspect as sa_inspect

    from hillab.records.index import is_db_url

    if not is_db_url(location):
        if str(location) == ":memory:" or not Path(location).exists():
            return []
        url = f"sqlite:///{location}"
    else:
        url = str(location)
    engine = create_engine(url)
    try:
        have = set(sa_inspect(engine).get_table_names())
    finally:
        engine.dispose()
    return sorted(have & _table_names())


def drop_all_tables(location: Path | str) -> None:
    """Empty the index's database of HIL Lab: every table of the three MetaData (a SQLite
    index: its file and sidecars)."""
    from sqlalchemy import create_engine

    from hillab.records.index import SQLITE_SIDECARS, is_db_url

    if not is_db_url(location):
        for suffix in ("", *SQLITE_SIDECARS):
            Path(str(location) + suffix).unlink(missing_ok=True)
        return
    engine = create_engine(str(location))
    try:
        for md in reversed(hillab_metadata()):
            md.drop_all(engine)
    finally:
        engine.dispose()


# ------------------------------------------------------------------ the home
def home_truth(home: Home, config: Config) -> list[Path]:
    """The truth paths inside the home that hold a file (``results/.store-id`` aside: a new
    home makes one)."""
    from hillab.store import durable

    found = []
    for d in durable(home, config):
        p = d.path
        if not p.is_relative_to(home.root) or p == home.store_id_file:
            continue
        if p.is_file() or (p.is_dir() and any(q.is_file() for q in p.rglob("*"))):
            found.append(p)
    return found


def _to_clear(home: Home, config: Config, with_artifacts: bool) -> list[Path]:
    """What ``--force`` removes: the durable paths inside the home (never the home itself, nor
    a path whose real place is outside it)."""
    from hillab.store import durable

    paths = [d.path for d in durable(home, config)]
    if with_artifacts:
        paths.append(home.artifacts)
    root = home.root.resolve()
    out = []
    for p in paths:
        if not p.is_relative_to(home.root):
            continue
        real = p.parent.resolve() / p.name  # p itself may be a link: that's what goes
        if real == root or not real.is_relative_to(root):
            continue
        out.append(p)
    return out


def _clear_home(paths: list[Path]) -> None:
    for p in paths:
        if p.is_dir() and not p.is_symlink():
            shutil.rmtree(p)
        else:
            p.unlink(missing_ok=True)


# ------------------------------------------------------------------ members
def check_member(m: tarfile.TarInfo) -> str | None:
    """Why a member may not be extracted (None: it may). Only regular files and directories,
    with relative names that stay in the tree. The manual check behind tarfile's ``data``
    filter, and the whole check on a Python without it."""
    name = m.name
    if not name or "\0" in name or "\\" in name:
        return "a bad name"
    p = PurePosixPath(name)
    if p.is_absolute() or name.startswith("/"):
        return "an absolute path"
    if any(part == ".." for part in p.parts):
        return "a path out of the tree (..)"
    if m.islnk() or m.issym():
        return "a link"
    if m.ischr() or m.isblk() or m.isfifo() or m.isdev():
        return "a device or special file"
    if not (m.isreg() or m.isdir()):
        return "not a regular file"
    return None


def checked(m: tarfile.TarInfo, dest: Path, *, use_filter: bool = True) -> tarfile.TarInfo:
    """``m`` if it may be extracted under ``dest``: tarfile's ``data`` filter where Python has
    it (3.11.4+), and the manual check, which is stricter (the filter makes an absolute name
    relative; a backup never has one, so it's refused). Raises BadArchive."""
    why = check_member(m)
    if why:
        raise BadArchive(f"{m.name}: refused ({why})")
    data_filter = getattr(tarfile, "data_filter", None)
    if use_filter and data_filter is not None:
        try:
            m = data_filter(m, str(dest))
        except tarfile.FilterError as e:
            raise BadArchive(f"{m.name}: refused ({e})") from e
    return m


def _write(src: IO[bytes], path: Path, mode: int) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "wb") as f:
        while chunk := src.read(1 << 20):
            h.update(chunk)
            f.write(chunk)
    os.chmod(path, mode & 0o755)
    return h.hexdigest()


def allowed_roots(manifest: Manifest, home: Home) -> list[str]:
    """Where a restore may write, by archive names: the durable paths (the fixed ones, and an
    inventory inside the home that the manifest lists, if it isn't a cache, the index or a lock),
    ``external/N`` and, with ``with_artifacts``, ``artifacts``. Raises BadArchive."""
    from hillab.store import durable, not_durable_name

    roots = [d.path.relative_to(home.root).as_posix() for d in durable(home, Config())]
    for name in manifest.durable or []:
        if name in roots:
            continue
        top = PurePosixPath(name).parts[0] if member_name_ok(name) else ""
        if not top or not_durable_name(top):
            raise BadArchive(
                f"the manifest lists {name!r} as durable: a restore doesn't write there"
            )
        roots.append(name)
    for prefix in manifest.external:
        if not re.fullmatch(rf"{EXTERNAL}/[0-9]+", prefix):
            raise BadArchive(f"the manifest lists {prefix!r} as external: not {EXTERNAL}/N")
        roots.append(prefix)
    if manifest.with_artifacts:
        roots.append(home.artifacts.name)
    return roots


def _under(name: str, roots: list[str]) -> bool:
    return any(name == r or name.startswith(r + "/") for r in roots)


def extract(
    fileobj: IO[bytes], staging: Path, *, use_filter: bool = True, home: Home | None = None
) -> Manifest:
    """Every member of the archive into ``staging``, checked against the manifest (its first
    member) and, given ``home``, against where a restore may write (``allowed_roots``). Raises
    BadArchive or ManifestError."""
    roots: list[str] | None = None
    try:
        tar = tarfile.open(fileobj=fileobj, mode="r|gz")  # noqa: SIM115  (closed below)
    except (tarfile.TarError, OSError, EOFError) as e:
        raise BadArchive(f"not a gzip tar: {e}") from e
    manifest: Manifest | None = None
    seen: dict[str, str] = {}
    try:
        with tar:
            for m in tar:
                if manifest is None:
                    if m.name != NAME or not m.isreg():
                        raise BadArchive(f"the first member is {m.name!r}, not {NAME}")
                    f = tar.extractfile(m)
                    assert f is not None
                    manifest = Manifest.from_bytes(f.read())
                    if home is not None:
                        roots = allowed_roots(manifest, home)
                    continue
                m = checked(m, staging, use_filter=use_filter)
                if m.isdir():
                    continue
                if roots is not None and not _under(m.name, roots):
                    raise BadArchive(f"{m.name}: refused (not a path a backup keeps)")
                if m.name in seen or m.name == NAME:
                    raise BadArchive(f"{m.name}: twice in the archive")
                f = tar.extractfile(m)
                assert f is not None
                seen[m.name] = _write(f, staging / m.name, m.mode)
    except (tarfile.TarError, EOFError, OSError) as e:
        raise BadArchive(f"a broken archive: {e}") from e
    if manifest is None:
        raise BadArchive(f"an empty archive (no {NAME})")
    want = {m.name: m.sha256 for m in manifest.members}
    missing = sorted(set(want) - set(seen))
    extra = sorted(set(seen) - set(want))
    bad = sorted(n for n in set(want) & set(seen) if want[n] != seen[n])
    if missing or extra or bad:
        parts = []
        if missing:
            parts.append(f"missing {', '.join(missing[:5])}")
        if extra:
            parts.append(f"not in the manifest: {', '.join(extra[:5])}")
        if bad:
            parts.append(f"hash mismatch: {', '.join(bad[:5])}")
        raise BadArchive("the archive doesn't match its manifest: " + "; ".join(parts))
    return manifest


def set_modes(home: Home) -> None:
    """Owner-only: the audit log, secrets, login state, agents' files and tokens."""
    for name in PRIVATE_DIRS:
        root = home.root / name
        if not root.is_dir():
            continue
        os.chmod(root, 0o700)
        for dirpath, dirnames, filenames in os.walk(root):
            for d in dirnames:
                os.chmod(Path(dirpath) / d, 0o700)
            for f in filenames:
                os.chmod(Path(dirpath) / f, 0o600)
    for name in PRIVATE_FILES:
        p = home.root / name
        if p.is_file():
            os.chmod(p, 0o600)


def _staged(staging: Path) -> list[Path]:
    """The staged files, by their paths relative to ``staging``."""
    return sorted(
        (Path(dirpath) / f).relative_to(staging)
        for dirpath, _, filenames in os.walk(staging)
        for f in filenames
    )


def _gone(p: Path, cleared: list[Path]) -> bool:
    return any(p == c or p.is_relative_to(c) for c in cleared)


def preflight(staging: Path, home: Home, files: list[Path], cleared: list[Path]) -> bool:
    """Before the home changes: nothing that stays (``cleared`` goes first) is in the way of a
    file to place (a directory where a file goes, a file where a directory goes). Returns
    whether a file must be copied rather than renamed (a destination on another file system
    than ``staging``). Raises RestoreRefused."""
    dev = staging.stat().st_dev
    copy = False
    checked_dirs: set[Path] = set()
    for rel in files:
        dest = home.root / rel
        if dest.exists() and not _gone(dest, cleared) and dest.is_dir() and not dest.is_symlink():
            raise RestoreRefused(f"{dest} is a directory, where the backup has a file")
        parent = dest.parent
        if parent in checked_dirs:
            continue
        checked_dirs.add(parent)
        q = parent
        while not q.exists() or _gone(q, cleared):  # the nearest that stays
            q = q.parent
        if not q.is_dir():
            raise RestoreRefused(f"{q} is a file, where the backup has a directory")
        copy = copy or q.stat().st_dev != dev
    return copy


def _copy(src: Path, dest: Path) -> None:
    """``src`` to ``dest`` across file systems: a hidden temporary copy, synced, renamed."""
    tmp = dest.with_name(f".{dest.name}.{secrets.token_hex(4)}")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as out, src.open("rb") as f:
            shutil.copyfileobj(f, out, 1 << 20)
            out.flush()
            os.fsync(out.fileno())
        shutil.copymode(src, tmp)
        os.replace(tmp, dest)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    src.unlink()


def _place(staging: Path, home: Home, files: list[Path], *, copy: bool = False) -> int:
    """Move every staged file into the home (copy: across file systems, as also on EXDEV);
    returns how many. Raises PartiallyRestored."""
    n = 0
    for rel in files:
        src, dest = staging / rel, home.root / rel
        try:
            dest.parent.mkdir(parents=True, exist_ok=True)
            if copy:
                _copy(src, dest)
            else:
                try:
                    os.replace(src, dest)
                except OSError as e:
                    if e.errno != errno.EXDEV:
                        raise
                    copy = True
                    _copy(src, dest)
        except OSError as e:
            raise PartiallyRestored(
                f"home partially restored: {n} of {len(files)} files in place, then "
                f"{rel.as_posix()}: {e}; fix that and restore again with --force"
            ) from e
        n += 1
    return n


def compare_counts(manifest: Manifest, got: dict[str, int]) -> dict[str, tuple[Any, int]]:
    """Each table's count against the manifest's: equal, or within what it was before and
    after the files were read (a backup taken while runs wrote). Runs that were queued have
    no index row yet, but a rebuild makes one from their ``run.json``."""
    after = manifest.counts
    if after is None:
        return {}
    before = manifest.counts_before or after
    out: dict[str, tuple[Any, int]] = {}
    for table, n in after.items():
        lo, hi = sorted((before.get(table, n), n))
        if table == "run":
            hi += len(manifest.queued)
        g = got.get(table, 0)
        if not lo <= g <= hi:
            out[table] = (n if lo == hi else [lo, hi], g)
    return out


# ------------------------------------------------------------------ restore
def restore(home: Home, fileobj: IO[bytes], *, force: bool = False) -> Restored:
    """Restore the archive in ``fileobj`` into ``home`` and its index. Raises RestoreRefused
    (nothing changed) or BadArchive (nothing put in place)."""
    from hillab.sched.writer_lock import WriterBusy, WriterLock

    home.root.mkdir(parents=True, exist_ok=True)
    try:
        # no store-id check: the index is about to be replaced, and an index of another tree is
        # refused below with a clearer message (it has HIL Lab tables; --force)
        lock = WriterLock(home).acquire("restore", check_store=False)
    except WriterBusy as e:
        raise RestoreRefused(f"{e}: stop the daemon first") from e
    try:
        return _restore_locked(home, fileobj, force=force)
    finally:
        lock.release()


def _target_config(home: Home) -> Config:
    try:
        return home.config()
    except Exception:  # a broken config.yaml is a file in the way, not a reason to fail here
        return Config()


def _restore_locked(home: Home, fileobj: IO[bytes], *, force: bool) -> Restored:
    location = home.index_location
    config = _target_config(home)
    in_home = home_truth(home, config)
    tables = index_tables(location)
    if (in_home or tables) and not force:
        why = []
        if in_home:
            names = ", ".join(str(p.relative_to(home.root)) for p in in_home[:5])
            why.append(f"the home {home.root} isn't empty ({names})")
        if tables:
            why.append(f"the index has HIL Lab tables ({', '.join(tables[:5])})")
        raise RestoreRefused("; ".join(why) + ": restore into an empty one, or use --force")
    staging = home.root / f".restore-{secrets.token_hex(6)}"
    staging.mkdir(mode=0o700)
    try:
        manifest = extract(fileobj, staging, home=home)
        staged = _staged(staging)
        cleared = _to_clear(home, config, manifest.with_artifacts) if force else []
        copy = preflight(staging, home, staged, cleared)
        # all checked: now the home and the index change
        if force:
            try:
                _clear_home(cleared)
            except OSError as e:
                raise PartiallyRestored(
                    f"home partially restored: emptying it failed: {e}; nothing was put in place"
                ) from e
            drop_all_tables(location)
        files = _place(staging, home, staged, copy=copy)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    result = Restored(manifest, files=files)
    for prefix, was in manifest.external.items():
        result.notes.append(
            f"{was} was outside the home: it's now in {home.root / prefix}; "
            "copy it back, or point config.yaml's inventory there"
        )
    if manifest.no_secrets:
        result.notes.append("the backup has no secret values (--no-secrets): set them again")
    home.ensure()
    set_modes(home)
    _finish(home, result)
    _who_has_access(home, result)
    return result


def _who_has_access(home: Home, result: Restored) -> None:
    """The backup's grants, suspensions and tokens are in force again, whatever was taken away
    since (decision 0043): whoever restores has to look. Its open invitations go: one may have been
    used or cancelled since, and its link would work again."""
    from hillab.api.tokens import TokenRegistry
    from hillab.service.auth.access import AccessFile
    from hillab.service.auth.access_cli import leftover, summary

    try:
        f = AccessFile.at(home)  # before the config, which may not load here
        if gone := len(f.read().invites):
            with f.change(config_admins=True) as data:
                data.invites.clear()
            result.notes.append(
                f"{gone} open invitation{'s' * (gone != 1)} in the backup won't work: "
                "make new ones if they're still wanted"
            )
        config = home.config()
        result.access = {
            **summary(f.read(), config),
            "tokens": [
                {
                    "id": t.id,
                    "name": t.name,
                    "scopes": t.scopes,
                    "expired": t.expired(),
                    "owner": t.owner.name if t.owner is not None else None,
                }
                for t in TokenRegistry(home.tokens).list()
            ],
        }
        if note := leftover(config):
            result.notes.append(note)
    except Exception as e:  # the home is restored: this only reports on it
        result.access_error = str(e)


def _finish(home: Home, result: Restored) -> None:
    from hillab.records.index import Index
    from hillab.service.audit.chain import verify
    from hillab.service.audit.store import AuditIndex
    from hillab.store import settle_unfinished

    m = result.manifest
    result.settled = settle_unfinished(
        home.results, f"interrupted: restored from a backup taken at {m.created}"
    )
    idx = Index.rebuild(home.index_location, home.results)
    try:
        store = AuditIndex(idx.engine, home.audit)
        problems = [str(p) for p in store.refill()]
        walk = verify(home.audit, store.tails())
        problems += [str(p) for p in walk.problems or [] if str(p) not in problems]
        result.audit_problems = problems
        result.counts = idx.counts()
    finally:
        idx.engine.dispose()
    result.mismatches = compare_counts(m, result.counts)
    _record(home, result)


def _record(home: Home, result: Restored) -> None:
    """``home.restored``, required: the home stays restored if it can't be written, but the
    command fails and says so."""
    from hillab import audit
    from hillab.plugins import offline_audit_sink as offline
    from hillab.principal import local

    m = result.manifest
    with audit.installed(offline(home)) as sink:
        if isinstance(sink, audit.NullSink):
            return  # the audit log is off in this home's config
        try:
            audit.emit(
                "home.restored",
                actor=local(),
                backup_created=m.created,
                backup_host=m.hostname,
                backup_version=m.version,
                runs=m.runs,
                files=result.files,
                settled=len(result.settled),
                counts_match=not result.mismatches,
                audit_problems=len(result.audit_problems),
                no_secrets=m.no_secrets,
            )
            result.audit_recorded = True
        except audit.AuditUnavailable as e:
            result.audit_error = str(e)


__all__ = [
    "EXTERNAL",
    "BadArchive",
    "ManifestError",
    "PartiallyRestored",
    "RestoreRefused",
    "Restored",
    "allowed_roots",
    "check_member",
    "checked",
    "drop_all_tables",
    "extract",
    "home_truth",
    "index_tables",
    "restore",
    "set_modes",
]
