"""Redaction of secret values (decision 0016, section 5.3).

A ``Redactor`` replaces each value, its base64 (standard and URL-safe, at each of the three
byte alignments a value can have inside a longer encoded text), its percent-encoded forms and
each 8+-byte line of a multi-line value with ``***NAME***``. It also replaces Jigworks' own
token and session secrets (``jwt_...``, ``jwsess_...``) wherever they turn up in a log.

It catches accidents: test code that has a secret can transform it any other way.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.parse
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

# shorter forms would match by chance (a 2-character value replaced everywhere wrecks a log)
MIN_FORM = 6
MIN_LINE = 8
# Jigworks' own bearer secrets: a token (api/tokens.py) or a session (auth/sessions.py)
TOKEN_SHAPED = re.compile(rb"\b(jwt|jwsess)_[A-Za-z0-9_-]{20,}")


def forms(value: str) -> list[bytes]:
    """Every form of ``value`` the redactor replaces, longest first."""
    raw = value.encode()
    out: set[bytes] = set()
    if len(raw) >= 4:
        out.add(raw)
    pieces = [raw]
    lines = [ln.strip() for ln in raw.splitlines()]
    if len(lines) > 1:
        pieces += [ln for ln in lines if len(ln) >= MIN_LINE]
        out.update(ln for ln in lines if len(ln) >= MIN_LINE)
    for piece in pieces:
        for enc in (base64.b64encode, base64.urlsafe_b64encode):
            whole = enc(piece)
            out.add(whole)
            out.add(whole.rstrip(b"="))
            # inside a longer text the value starts at any of three alignments: the characters
            # of its whole 3-byte groups are the same whatever surrounds it
            for skip in range(3):
                rest = piece[skip:]
                keep = len(rest) // 3 * 4
                if keep:
                    out.add(enc(rest)[:keep])
        text = piece.decode(errors="replace")
        for quoted in (
            json.dumps(text)[1:-1],  # inside a JSON string (a record, a JSON log line)
            urllib.parse.quote(piece, safe=""),
            urllib.parse.quote(piece),
            urllib.parse.quote_plus(piece),
        ):
            out.add(quoted.encode())
    return sorted((f for f in out if len(f) >= MIN_FORM or f == raw), key=len, reverse=True)


class Redactor:
    """Replaces the forms of named values. Empty (no values): changes only token-shaped
    strings."""

    def __init__(self, values: Mapping[str, str] | Iterable[tuple[str, str]] = ()):
        pairs: list[tuple[str, str]] = []
        if isinstance(values, Mapping):
            pairs = [(str(k), str(v)) for k, v in values.items()]
        else:
            pairs = [(str(k), str(v)) for k, v in values]
        self.names = sorted({n for n, _ in pairs})
        by_form: dict[bytes, str] = {}
        for name, value in pairs:
            for f in forms(value):
                by_form.setdefault(f, name)
        self._name = by_form
        self.longest = max((len(f) for f in by_form), default=0)
        self._re = (
            re.compile(b"|".join(re.escape(f) for f in sorted(by_form, key=len, reverse=True)))
            if by_form
            else None
        )

    def __bool__(self) -> bool:
        return self._re is not None

    def __repr__(self) -> str:
        return f"Redactor({self.names})"

    # -------------------------------------------------------------- bytes and text
    def bytes(self, data: bytes) -> tuple[bytes, set[str]]:
        """``data`` redacted, and the names that were found."""
        found: set[str] = set()
        if self._re is not None:

            def sub(m: re.Match[bytes]) -> bytes:
                name = self._name[m.group(0)]
                found.add(name)
                return f"***{name}***".encode()

            data = self._re.sub(sub, data)

        def token(m: re.Match[bytes]) -> bytes:
            found.add(m.group(1).decode())
            return b"***" + m.group(1) + b"_token***"

        data = TOKEN_SHAPED.sub(token, data)
        return data, found

    def text(self, s: str) -> str:
        return self.bytes(s.encode())[0].decode(errors="replace")

    def scan(self, data: bytes) -> set[str]:
        """The secret names whose forms ``data`` contains (artifacts: never changed)."""
        if self._re is None:
            return set()
        return {self._name[m.group(0)] for m in self._re.finditer(data)}

    def obj(self, value: Any) -> Any:
        """A JSON-like value with every string redacted."""
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.obj(k) if isinstance(k, str) else k: self.obj(v) for k, v in value.items()}
        if isinstance(value, list | tuple):
            return [self.obj(v) for v in value]
        return value

    # -------------------------------------------------------------- files
    def file(self, path: Path) -> set[str]:
        """Redact a file in place (an attachment or a record); the names found."""
        try:
            data = path.read_bytes()
        except OSError:
            return set()
        out, found = self.bytes(data)
        if out != data:
            if path.suffix == ".json":
                out = _keep_json(data, out, self)
            tmp = path.with_name(path.name + ".redacting")
            tmp.write_bytes(out)
            tmp.replace(path)
        return found

    def tree(self, root: Path) -> set[str]:
        """Every file under ``root`` redacted in place."""
        found: set[str] = set()
        if root.is_file():
            return self.file(root)
        if not root.is_dir():
            return found
        for p in sorted(root.rglob("*")):
            if p.is_file() and not p.is_symlink():
                found |= self.file(p)
        return found

    def scan_files(self, paths: Iterable[Path]) -> dict[str, set[str]]:
        """Which secrets each file contains (path -> names), reading in chunks."""
        out: dict[str, set[str]] = {}
        if self._re is None:
            return out
        overlap = max(self.longest - 1, 0)
        for p in paths:
            names: set[str] = set()
            try:
                with p.open("rb") as f:
                    tail = b""
                    while chunk := f.read(1 << 20):
                        names |= self.scan(tail + chunk)
                        tail = (tail + chunk)[-overlap:] if overlap else b""
            except OSError:
                continue
            if names:
                out[str(p)] = names
        return out

    def stream(self) -> StreamRedactor:
        return StreamRedactor(self)


def _keep_json(before: bytes, after: bytes, r: Redactor) -> bytes:
    """A JSON file stays JSON: redact its strings if the byte pass broke it (an escaped form)."""
    try:
        json.loads(after)
        return after
    except ValueError:
        pass
    try:
        return json.dumps(r.obj(json.loads(before)), indent=2).encode()
    except ValueError:
        return after


class StreamRedactor:
    """For a live stream (console lines, log chunks): holds back the last few bytes of each
    chunk, which could be the start of a value the next chunk completes."""

    def __init__(self, redactor: Redactor):
        self.r = redactor
        self.carry = b""
        self.found: set[str] = set()

    def feed(self, chunk: bytes | str) -> bytes:
        data = self.carry + (chunk.encode() if isinstance(chunk, str) else chunk)
        hold = max(self.r.longest - 1, 64)  # 64: a token-shaped string's head
        cut = max(len(data) - hold, 0)
        if self.r._re is not None:
            for m in self.r._re.finditer(data):
                if m.start() < cut < m.end():
                    cut = m.end()
        for m in TOKEN_SHAPED.finditer(data):
            if m.start() < cut < m.end():
                # one that reaches the end may go on in the next chunk: hold all of it
                cut = m.start() if m.end() == len(data) else m.end()
        head, self.carry = data[:cut], data[cut:]
        out, found = self.r.bytes(head)
        self.found |= found
        return out

    def flush(self) -> bytes:
        out, found = self.r.bytes(self.carry)
        self.found |= found
        self.carry = b""
        return out
