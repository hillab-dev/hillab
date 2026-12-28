"""MkDocs hook: what code blocks need beyond Pygments' own languages (DESIGN.md, Docs register).

Pygments leaves a command's name as plain text, so a block of commands has nothing to scan by.
This filter tags the first word of each command as a function name, which the stylesheet sets in
bold, as it does the name of a function in Python. Only the tag changes, never the text.

Pygments has no Caddyfile or udev rules either. Both are words, braces, quoted strings and ``#``
comments, which is what its Tcl lexer marks, so a block can carry its real language's name.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Iterator
from typing import Any

from pygments.filter import Filter
from pygments.token import Comment, Generic, Keyword, Name, Operator, Punctuation, Text, _TokenType

LANGUAGES = {
    "sh": "bash",
    "bash": "bash",
    "console": "console",
    "powershell": "powershell",
}
STAND_INS = {"caddyfile": "tcl", "udev": "tcl"}
PIECE = re.compile(r"\n|[^\S\n]+|\S+")
# Not a flag, a placeholder or a lone symbol, nor the drive that PowerShell's lexer cuts off a path.
COMMAND = re.compile(r"(?![A-Z]$)[\w./~][\w./~+:-]*")
SEPARATORS = {"|", "||", "&&", ";", "&", "$(", "(", "`"}
OPENERS = {"if", "then", "else", "elif", "while", "until", "do", "!", "{"}  # a command follows

Token = tuple[_TokenType, str]


class ShellCommands(Filter):
    def filter(self, lexer: Any, stream: Iterable[Token]) -> Iterator[Token]:
        expecting = True  # the next word is a command
        assigning = False  # inside NAME=value, which may come before a command
        before = ""  # the piece before this one: "2>&1" doesn't start a command
        for kind, value in stream:
            # A comment runs to the end of its line, and its token may hold the newline.
            if kind in Generic.Prompt or kind in Comment:
                expecting, assigning = True, False
                yield kind, value
            elif kind in Generic:
                yield kind, value
            elif kind in Text or kind is Name or kind in Name.Builtin:
                for piece in PIECE.findall(value):
                    if piece.isspace():
                        assigning = False
                        expecting = expecting or piece == "\n"
                        yield kind, piece
                    elif expecting and not assigning:
                        expecting = False
                        yield (Name.Function if COMMAND.fullmatch(piece) else kind), piece
                    else:
                        yield kind, piece
                    before = piece
                continue
            else:
                word = value.strip()
                if word in SEPARATORS and not before.endswith((">", "<")):
                    expecting, assigning = True, False
                elif kind in Keyword:
                    expecting = expecting and word in OPENERS  # not dd's if=
                elif kind in Name.Variable and expecting:
                    assigning = True
                elif not assigning and (kind not in Operator and kind not in Punctuation):
                    expecting = False  # a quoted command, a number: not a name to mark
                yield kind, value
            before = value


def on_config(config: Any) -> Any:
    highlight = config["mdx_configs"].setdefault("pymdownx.highlight", {})
    highlight["extend_pygments_lang"] = [
        *highlight.get("extend_pygments_lang", []),
        *(
            {"name": name, "lang": lang, "options": {"filters": [ShellCommands()]}}
            for name, lang in LANGUAGES.items()
        ),
        *({"name": name, "lang": lang} for name, lang in STAND_INS.items()),
    ]
    return config
