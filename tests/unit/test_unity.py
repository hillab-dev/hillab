"""testkit.unity against a console scripted like an ESP-IDF Unity test app."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from hillab.station.drivers.base import Console
from hillab.testkit import unity

MENU = (
    "\r\nHere's the test menu, pick your combo:\r\n"
    '(1)\t"adds" [math]\r\n(2)\t"fails" [math]\r\n\r\nEnter test for running.\r\n'
)
RUN_ALL = (
    "Running adds...\r\n"
    "main/test_math.c:10:adds:\x1b[42mPASS\x1b[0m\r\n"
    "Running fails...\r\n"
    "main/test_math.c:21:fails:\x1b[41mFAIL\x1b[0m:Expected 2 Was 3\r\n"
    "Running later...\r\n"
    "main/test_math.c:30:later:IGNORE\r\n"
    "\r\n-----------------------\r\n3 Tests 1 Failures 1 Ignored \r\nFAIL\r\n"
    "Enter next test, or 'enter' to see menu\r\n"
)
CRASH = (
    "Running boom...\r\n"
    "Guru Meditation Error: Core  0 panic' ed (Load access fault). Exception was unhandled.\r\n"
)


class App(Console):
    """Answers enter with the menu and a selection with ``answers[selection]``."""

    def __init__(self, answers: dict[str, str], booted: bool = True):
        super().__init__()
        self.answers = answers
        self.booted = booted
        self.sent: list[str] = []

    def _write(self, data: bytes) -> None:
        line = data.decode().strip()
        self.sent.append(line)
        if not self.booted:  # the first enter is lost while the app starts
            self.booted = True
            return
        self._feed((MENU if line == "" else self.answers.get(line, "")).encode())


def ctx(console: Console) -> SimpleNamespace:
    t = SimpleNamespace(dut=SimpleNamespace(console=console), groups={})
    t.add_cases = lambda group, cases: t.groups.__setitem__(group, cases)
    return t


def test_results_become_cases_and_a_failure_fails_the_phase():
    app = App({"*": RUN_ALL})
    app.open()
    t = ctx(app)
    with pytest.raises(unity.UnityError, match=r"1 of 3 Unity tests failed: 'fails' \(Expected"):
        unity.run(t)  # type: ignore[arg-type]
    cases = t.groups["unity"]
    assert [(c.name, c.status) for c in cases] == [
        ("adds", "passed"),
        ("fails", "failed"),
        ("later", "skipped"),
    ]
    assert cases[1].message == "main/test_math.c:21: Expected 2 Was 3"
    assert app.sent == ["", "*"]


def test_a_passing_selection_returns_its_results():
    ok = RUN_ALL.split("Running fails")[0] + "1 Tests 0 Failures 0 Ignored \r\nOK\r\n"
    app = App({"[math]": ok})
    app.open()
    t = ctx(app)
    res = unity.run(t, "[math]", group="math")  # type: ignore[arg-type]
    assert res.ok and [c.name for c in res.cases] == ["adds"]
    assert [c.name for c in t.groups["math"]] == ["adds"]


def test_a_crash_fails_the_running_test_with_the_crash_line():
    app = App({"*": CRASH})
    app.open()
    t = ctx(app)
    with pytest.raises(unity.UnityError, match="crashed: Guru Meditation Error"):
        unity.run(t)  # type: ignore[arg-type]
    (case,) = t.groups["unity"]
    assert case.name == "boom" and case.status == "failed"
    assert case.message and case.message.startswith("Guru Meditation Error")


def test_the_menu_is_waited_for_while_the_app_starts():
    app = App({"*": RUN_ALL}, booted=False)
    app.open()
    unity.wait_for_menu(app, timeout=10, nudge=0.1)
    assert app.sent == ["", ""]  # the first enter went unanswered


def test_silence_after_a_test_starts_names_the_test():
    app = App({"*": "Running hangs...\r\n"})
    app.open()
    with pytest.raises(unity.UnityError, match=r"no Unity result for 0\.2s in 'hangs'"):
        unity.collect(app, "*", timeout=0.2)


def test_a_selection_that_runs_nothing_fails():
    empty = "Running tests matching '[nope]'...\r\n\r\n0 Tests 0 Failures 0 Ignored \r\nOK\r\n"
    app = App({"[nope]": empty})
    app.open()
    with pytest.raises(unity.UnityError, match=r"no Unity test matched '\[nope\]'"):
        unity.run(ctx(app), "[nope]")  # type: ignore[arg-type]
    app2 = App({"[nope]": empty})
    app2.open()
    assert unity.run(ctx(app2), "[nope]", allow_empty=True).cases == []  # type: ignore[arg-type]


class Slow(App):
    """Its output comes a character at a time, each looked at before the next: a console hands
    on whatever has arrived."""

    def expect(self, pattern, timeout=10):
        from hillab.station.drivers.base import ExpectTimeout

        while True:
            try:
                return super().expect(pattern, timeout=0)
            except ExpectTimeout:
                if not self.pending:
                    raise
                super()._feed(self.pending[:1])
                self.pending = self.pending[1:]

    pending = b""

    def _feed(self, data, at=None):
        self.pending += data


@pytest.mark.parametrize("eol", ["\r\n", "\n", "\r\r\n"])
def test_a_result_is_read_whole_however_it_arrives(eol):
    app = Slow({"*": RUN_ALL.replace("\r\n", eol)})
    app.open()
    result = unity.collect(app, "*")
    assert [(c.name, c.status) for c in result.cases] == [
        ("adds", "passed"),
        ("fails", "failed"),
        ("later", "skipped"),
    ]
    assert result.cases[1].message == "Expected 2 Was 3"


def test_a_failure_only_unitys_summary_shows_still_fails():
    garbled = RUN_ALL.replace("fails:\x1b[41mFAIL", "fails\x1b[41mFA#L")
    app = App({"*": garbled})
    app.open()
    with pytest.raises(unity.UnityError, match="counted 1 failures, but only 0"):
        unity.run(ctx(app))  # type: ignore[arg-type]
