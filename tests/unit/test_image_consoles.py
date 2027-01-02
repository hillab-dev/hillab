"""An image with no RTT isn't placed on a station whose console is RTT (issue #61)."""

from __future__ import annotations

from types import SimpleNamespace

from hillab.build.artifacts import ArtifactBlobs
from hillab.build.consoles import elf_has_rtt, has_rtt
from hillab.sched.picking import consoles_fit
from tests.helpers.elf import write_elf


def _artifact(tmp_path, **elfs):
    files = {}
    for name, symbols in elfs.items():
        p = tmp_path / "out" / name / "zephyr.elf"
        write_elf(p, symbols=symbols)
        files[f"{name}/zephyr/zephyr.elf"] = p
    store = ArtifactBlobs(tmp_path / "blobs")
    artifact, _ = store.put_build(files)
    return store, artifact


def test_the_rtt_control_block_is_read_from_the_elf(tmp_path):
    write_elf(tmp_path / "rtt.elf", symbols=["main", "_SEGGER_RTT"])
    write_elf(tmp_path / "uart.elf", symbols=["main", "uart_console_init"])
    write_elf(tmp_path / "stripped.elf")
    (tmp_path / "junk.elf").write_bytes(b"\x7fELF")
    assert elf_has_rtt(str(tmp_path / "rtt.elf")) is True
    assert elf_has_rtt(str(tmp_path / "uart.elf")) is False
    assert elf_has_rtt(str(tmp_path / "stripped.elf")) is None
    assert elf_has_rtt(str(tmp_path / "junk.elf")) is None


def test_a_sysbuild_has_rtt_when_its_app_does(tmp_path):
    store, a = _artifact(tmp_path, app=["main", "_SEGGER_RTT"], mcuboot=["boot_go"])
    assert has_rtt(store, a) is True
    store, a = _artifact(tmp_path / "2", app=["main"], mcuboot=["boot_go"])
    assert has_rtt(store, a) is False
    store, a = _artifact(tmp_path / "3", app=None, mcuboot=["boot_go"])  # app stripped
    assert has_rtt(store, a) is None


def _cand(name, console):
    dev = SimpleNamespace(default_console=SimpleNamespace(driver=console) if console else None)
    return SimpleNamespace(station=SimpleNamespace(qualified_id=name), device=dev)


def _job(store, artifact):
    build = SimpleNamespace(job=SimpleNamespace(kind="build"), artifact=artifact)
    js = SimpleNamespace(job=SimpleNamespace(depends_on=["build:app"]))
    return SimpleNamespace(store=store), SimpleNamespace(jobs={"build:app": build}), js


def test_only_stations_it_can_talk_to_are_candidates(tmp_path):
    uart, rtt, none = _cand("a", "serial"), _cand("b", "rtt"), _cand("c", None)
    store, a = _artifact(tmp_path, app=["main"])
    eng, p, js = _job(store, a)
    assert consoles_fit(eng, p, js, [uart, rtt, none]) == [uart, none]  # type: ignore[arg-type]
    assert consoles_fit(eng, p, js, [rtt]) == []  # type: ignore[arg-type]

    store, a = _artifact(tmp_path / "rtt", app=["main", "_SEGGER_RTT"])
    eng, p, js = _job(store, a)
    assert consoles_fit(eng, p, js, [uart, rtt]) == [uart, rtt]  # type: ignore[arg-type]

    store, a = _artifact(tmp_path / "stripped", app=None)  # can't tell: placed as before
    eng, p, js = _job(store, a)
    assert consoles_fit(eng, p, js, [uart, rtt]) == [uart, rtt]  # type: ignore[arg-type]
