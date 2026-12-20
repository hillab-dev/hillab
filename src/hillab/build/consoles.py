"""What console a built image can talk on, read from its ELF (issue #61).

A Zephyr image normally prints to a UART or to RTT, not both. A station whose console is RTT
can't hear an image with no RTT control block, so such an image shouldn't be placed there. The
control block is the ``_SEGGER_RTT`` symbol; an image with no ELF, or a stripped one, can't be
told, and is placed as before."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

RTT_SYMBOL = "_SEGGER_RTT"


@lru_cache(maxsize=256)
def elf_has_rtt(path: str) -> bool | None:
    """True if the ELF defines the RTT control block, False if it has symbols and not that
    one, None if it can't be told (no symbols, not an ELF, unreadable)."""
    from elftools.common.exceptions import ELFError
    from elftools.elf.elffile import ELFFile
    from elftools.elf.sections import SymbolTableSection

    try:
        with open(path, "rb") as f:
            elf = ELFFile(f)
            tables = [s for s in elf.iter_sections() if isinstance(s, SymbolTableSection)]
            if not tables or not any(t.num_symbols() for t in tables):
                return None
            return any(t.get_symbol_by_name(RTT_SYMBOL) for t in tables)
    except (OSError, ELFError):
        return None


def has_rtt(store: Any, artifact: str) -> bool | None:
    """Whether a build's image has RTT: True if any of its ELFs does (a sysbuild's app, beside
    a bootloader without it), False if every ELF has symbols and none does, None if the
    artifact has no ELF here to read."""
    try:
        files: dict[str, str] = store.manifest(artifact)["files"]
    except (OSError, KeyError, ValueError):
        return None
    told = False
    for rel, digest in files.items():
        if not rel.endswith(".elf"):
            continue
        path: Path = store.path(digest)
        found = elf_has_rtt(str(path)) if path.is_file() else None
        if found:
            return True
        if found is None:
            return None  # one ELF can't be told: it may be the one with RTT
        told = True
    return False if told else None
