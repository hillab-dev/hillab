"""``hil history TEST --case``'s table: a JUnit message is its message, then its traceback; the
MESSAGE column shows the first line only."""

from __future__ import annotations

from hillab.cli import history

SUMMARY = {
    "runs": 1,
    "passed": 0,
    "failed": 1,
    "broken": 0,
    "pass_rate": 0.0,
    "first_try": 0,
    "retried": 0,
    "flaky": 0,
}


def test_the_case_table_shows_a_messages_first_line(capsys):
    message = (
        "Failed: gateway didn't answer within 2 s\n\n"
        "def test_link_to_gateway(dut):\n>       raise TimeoutError"
    )
    data = {
        "series": [
            {
                "project": "fw",
                "test": "smoke",
                "variant": "hw",
                "target": None,
                "plan": "demo",
                "truncated": False,
                "case": "tests/test_link.py::test_link_to_gateway",
                "absent": 0,
                "summary": SUMMARY,
                "rows": [
                    {
                        "run_id": "01RUN00001",
                        "started_at": "2026-12-10T10:00:00.000Z",
                        "commit": "abc",
                        "status": "failed",
                        "recorded": "failed",
                        "attempts": 1,
                        "stations": ["lab/a"],
                        "emulated": False,
                        "duration_ms": 2100,
                        "message": message,
                    }
                ],
            }
        ]
    }
    history._print_case_history(data)
    out = capsys.readouterr().out
    assert "Failed: gateway didn't answer within 2 s" in out
    assert "def test_link" not in out


def test_first_line_skips_blank_lines_and_squeezes_spaces():
    assert history._first_line("\n  a   b \nc") == "a b"
    assert history._first_line(None) == ""
