"""The docs hook that marks the command on each shell line (docs/hooks/shell_commands.py)."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytest.importorskip("pygments")
from pygments.lexers import get_lexer_by_name
from pygments.token import Name

HOOK = Path(__file__).parents[2] / "docs" / "hooks" / "shell_commands.py"
spec = importlib.util.spec_from_file_location("docs_shell_commands_hook", HOOK)
assert spec is not None and spec.loader is not None
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


def commands(source: str, language: str = "sh") -> list[str]:
    lexer = get_lexer_by_name(hook.LANGUAGES[language], filters=[hook.ShellCommands()])
    tokens = list(lexer.get_tokens(source))
    assert "".join(value for _, value in tokens) == source  # only the tags change
    return [value for kind, value in tokens if kind is Name.Function]


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("hil run --only hardware\nhil report\n", ["hil", "hil"]),
        ("cd app && hil run | tail -3; echo done\n", ["cd", "hil", "tail", "echo"]),
        ("docker run \\\n  -v a:/b \\\n  image\n", ["docker"]),  # one command over three lines
        ("TOKEN=abc hil worker --home x\n", ["hil"]),
        ("F=/tmp/image.itb\n", []),
        ('UV="$(command -v uv)"\n', ["command"]),
        ("hil check > log 2>&1\n", ["hil"]),
        ("dd if=/dev/zero of=x\n", ["dd"]),
        ("for i in 1 2; do hil run; done\n", ["hil"]),
        ("hil run  # hil x\n# hil y\nsudo A=b hil z\n", ["hil", "sudo"]),
        ("# hil run\n--known-issues x.yaml\n", []),
        ("tee x <<'EOF'\nDHCP=no\nplain words\nEOF\n", ["tee"]),
    ],
)
def test_the_first_word_of_each_command_is_marked(source, expected):
    assert commands(source) == expected


def test_a_session_marks_what_was_typed_and_not_what_was_printed():
    assert commands("$ hil whoami\nlocal (alice)\n$ hil logout\n", "console") == ["hil", "hil"]


def test_powershell():
    assert commands("winget install astral-sh.uv\nhil run\n", "powershell") == ["winget", "hil"]
    assert commands("C:\\hillab\\venv\\Scripts\\hillab --version\n", "powershell") == []


def test_the_languages_are_added_to_what_the_config_has():
    mine = {"name": "x", "lang": "text"}
    config = {"mdx_configs": {"pymdownx.highlight": {"extend_pygments_lang": [mine]}}}
    names = [
        entry["name"]
        for entry in hook.on_config(config)["mdx_configs"]["pymdownx.highlight"][
            "extend_pygments_lang"
        ]
    ]
    assert names == ["x", *hook.LANGUAGES, *hook.STAND_INS]
