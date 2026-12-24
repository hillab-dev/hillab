"""``lab console``'s keyboard on Windows, with a stand-in for ``msvcrt``."""

import sys
import threading
import types

from hillab.cli import lab_drive


def test_keys_reach_the_board_until_the_escape(monkeypatch):
    keys = list("a\x1b[A\x03\xfc\x1db")  # a, up arrow, Ctrl-C, an umlaut, Ctrl-], b
    fake = types.SimpleNamespace(kbhit=lambda: bool(keys), getwch=lambda: keys.pop(0))
    monkeypatch.setitem(sys.modules, "msvcrt", fake)
    sent = []
    board = types.SimpleNamespace(send=sent.append)
    lab_drive._send_windows_keys(board, threading.Event())
    assert b"".join(sent) == b"a\x1b[A\x03" + "ü".encode()
    assert keys == ["b"]
