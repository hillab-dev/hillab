"""MkDocs hook: what the stylesheet needs so that a table never scrolls sideways (DESIGN.md, Tables).

Under 760px each row of a table stacks, so every cell carries its column's name (``data-label``).
A stacked table isn't laid out as one, and a browser may then stop calling it a table to a screen
reader: the ARIA roles keep it one. Long code gets places to break,
and a flag such as ``--only`` never breaks after its dashes.
"""

from __future__ import annotations

import html
import re
from typing import Any

TABLE = re.compile(r"<table>.*?</table>", re.S)  # Markdown's own; highlighted code has a class
ROW = re.compile(r"<tr>.*?</tr>", re.S)
CELL = re.compile(r"<(t[hd])((?:\s[^>]*)?)>(.*?)</\1>", re.S)
CODE = re.compile(r"<code>([^<]+)</code>")
TAG = re.compile(r"<[^>]+>")
NOTHING = {"", "-", "\u2013", "\u2014"}  # a hyphen, an en dash, an em dash
FLAG = re.compile(r"(?<![\w-])--?[A-Za-z][\w-]*")
LONG_CODE = 24  # a word of code this long may break
LONG_CELL = 32  # a stacked cell this long takes the full width, under its label


def text(cell: str) -> str:
    return " ".join(html.unescape(TAG.sub("", cell)).split())


def breakable(code: re.Match[str]) -> str:
    whole = FLAG.sub(r'<span class="flag">\g<0></span>', code[1])
    if whole != code[1]:  # a command line: it breaks at its spaces
        return f"<code>{whole}</code>"
    words = [
        re.sub(r"(?<=[./_(,=:])(?=[^\s./_(,=:])", "<wbr>", w)
        if len(html.unescape(w)) >= LONG_CODE
        else w
        for w in code[1].split(" ")
    ]
    return f"<code>{' '.join(words)}</code>"


def table(match: re.Match[str]) -> str:
    whole = match[0]
    names = [text(c[3]) for c in CELL.finditer(whole.partition("</thead>")[0])]

    def row(m: re.Match[str]) -> str:
        column = -1

        def cell(c: re.Match[str]) -> str:
            nonlocal column
            column += 1
            tag, attrs, inner = c[1], c[2], c[3]
            said = text(inner)
            if tag == "th":
                return f'<th{attrs} role="columnheader">{inner}</th>'
            label = html.escape(names[column] if column < len(names) else "")
            kind = "none" if said in NOTHING else "long" if len(said) > LONG_CELL else ""
            kind = f' class="{kind}"' if kind else ""
            inner = CODE.sub(breakable, inner)
            return f'<td{attrs}{kind} role="cell" data-label="{label}">{inner}</td>'

        return CELL.sub(cell, m[0]).replace("<tr>", '<tr role="row">', 1)

    out = ROW.sub(row, whole)
    out = out.replace("<thead>", '<thead role="rowgroup">').replace(
        "<tbody>", '<tbody role="rowgroup">'
    )
    return out.replace("<table>", f'<table role="table" data-columns="{len(names)}">', 1)


def on_page_content(content: str, **_: Any) -> str:
    return TABLE.sub(table, content)
