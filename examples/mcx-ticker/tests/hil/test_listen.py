"""Three minutes of ticks: long enough to walk to the bench and pull a cable or a network
mid-test (the guided drills in tests/bench/ interrupt this one)."""


def test_listen(booted):
    for _ in range(360):
        booted.console.expect(r"tick \d+", timeout="5s")
