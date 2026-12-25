"""Text from outside, made safe to print or log."""

from __future__ import annotations

from typing import Any

# line and paragraph separators, and bidi controls: they rearrange what a terminal shows
BIDI_AND_SEPARATORS = frozenset({0x2028, 0x2029, *range(0x202A, 0x202F), *range(0x2066, 0x206A)})


def esc(text: Any) -> str:
    """Control characters escaped: a terminal shows what's there, never acts on it."""
    s = "" if text is None else str(text)
    out = []
    for ch in s:
        o = ord(ch)
        if o < 0x20 or o == 0x7F or 0x80 <= o < 0xA0 or o in BIDI_AND_SEPARATORS:
            out.append(f"\\x{o:02x}" if o < 0x100 else f"\\u{o:04x}")
        else:
            out.append(ch)
    return "".join(out)
