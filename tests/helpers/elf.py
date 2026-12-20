"""Write a minimal 32-bit little-endian ARM ELF with .text, .rodata, .data and .bss, and with
``symbols``, a symbol table naming them."""

from __future__ import annotations

import struct
from pathlib import Path

SHT_PROGBITS, SHT_SYMTAB, SHT_NOBITS, SHT_STRTAB = 1, 2, 8, 3
SHF_WRITE, SHF_ALLOC, SHF_EXEC = 1, 2, 4


def write_elf(
    path: Path,
    text: int = 1000,
    rodata: int = 200,
    data: int = 64,
    bss: int = 512,
    symbols: list[str] | None = None,
) -> None:
    # (name, type, flags, size, content, link, info, entsize)
    sections: list[tuple[str, int, int, int, bytes | None, int, int, int]] = [
        (".text", SHT_PROGBITS, SHF_ALLOC | SHF_EXEC, text, None, 0, 0, 0),
        (".rodata", SHT_PROGBITS, SHF_ALLOC, rodata, None, 0, 0, 0),
        (".data", SHT_PROGBITS, SHF_ALLOC | SHF_WRITE, data, None, 0, 0, 0),
        (".bss", SHT_NOBITS, SHF_ALLOC | SHF_WRITE, bss, None, 0, 0, 0),
    ]
    if symbols is not None:
        strtab = b"\0" + b"".join(n.encode() + b"\0" for n in symbols)
        symtab, at = b"\0" * 16, 1
        for n in symbols:  # global objects in .data (section 3)
            symtab += struct.pack("<IIIBBH", at, 0, 4, 0x11, 0, 3)
            at += len(n) + 1
        strtab_index = len(sections) + 2  # after the null section header and .symtab
        sections.append((".symtab", SHT_SYMTAB, 0, len(symtab), symtab, strtab_index, 1, 16))
        sections.append((".strtab", SHT_STRTAB, 0, len(strtab), strtab, 0, 0, 0))
    names = b"\0" + b"".join(n.encode() + b"\0" for n, *_ in sections) + b".shstrtab\0"
    body = b""
    offsets = []
    off = 52
    for _, typ, _, size, content, *_ in sections:
        offsets.append(off)
        if typ != SHT_NOBITS:
            body += content if content is not None else b"\0" * size
            off += size
    strtab_off = off
    body += names
    off += len(names)
    shoff = off
    shdrs = [b"\0" * 40]
    name_idx = 1
    for (name, typ, flags, size, _, link, info, entsize), o in zip(sections, offsets, strict=True):
        shdrs.append(struct.pack("<10I", name_idx, typ, flags, 0, o, size, link, info, 4, entsize))
        name_idx += len(name) + 1
    shdrs.append(
        struct.pack("<10I", name_idx, SHT_STRTAB, 0, 0, strtab_off, len(names), 0, 0, 1, 0)
    )
    ident = b"\x7fELF" + bytes([1, 1, 1, 0]) + b"\0" * 8
    header = ident + struct.pack(
        "<HHIIIIIHHHHHH", 2, 40, 1, 0, 0, shoff, 0, 52, 0, 0, 40, len(shdrs), len(shdrs) - 1
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + body + b"".join(shdrs))
