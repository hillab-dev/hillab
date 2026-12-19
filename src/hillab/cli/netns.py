"""``hillab netns``: the helper behind simulated IP networks (D30, amended).

Ubuntu (24.04 on) restricts unprivileged user namespaces with AppArmor. ``install`` copies the
small ``hillab-netns`` helper to /usr/local/libexec/hillab/ and loads an AppArmor profile
that lets that one file create them; the rest of the system keeps the restriction. ``check``
(no root) builds a throwaway network to show it works.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import typer

from hillab.cli import app
from hillab.station.network import APPARMOR_PROFILE, INSTALLED_HELPER

netns_app = typer.Typer(
    help="The helper behind simulated IP networks (native_sim topologies).",
    no_args_is_help=True,
)
app.add_typer(netns_app, name="netns")

PROFILE = f"""\
# HIL Lab (D30): lets the hillab-netns helper create the user and network namespace of a
# simulated topology's network. Only this file gets the permission; it creates the namespace
# and waits. Installed by `hillab netns install`; removed by `hillab netns uninstall`.
abi <abi/4.0>,
include <tunables/global>

profile hillab-netns {INSTALLED_HELPER} flags=(unconfined) {{
  userns,

  include if exists <local/hillab-netns>
}}
"""

SYSTEM_PYTHON = "/usr/bin/python3"


def _need_root() -> None:
    if sys.platform != "linux":
        typer.echo("simulated networks need Linux", err=True)
        raise typer.Exit(2)
    if os.geteuid() != 0:
        typer.echo("run it as root: sudo $(which hillab) netns ...", err=True)
        raise typer.Exit(2)


def _apparmor() -> bool:
    return (
        Path("/sys/kernel/security/apparmor").exists()
        and shutil.which("apparmor_parser") is not None
    )


@netns_app.command("install")
def install() -> None:
    """Install the helper (and on AppArmor systems its profile). Run with sudo."""
    _need_root()
    py = subprocess.run(
        [
            SYSTEM_PYTHON,
            "-c",
            "import os, sys; print(hasattr(os, 'unshare'), sys.version.split()[0])",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if not py.stdout.startswith("True"):
        typer.echo(
            f"the helper needs {SYSTEM_PYTHON} 3.12 or later ({py.stdout.strip() or py.stderr.strip()})",
            err=True,
        )
        raise typer.Exit(2)
    src = Path(__file__).resolve().parents[1] / "station" / "netns_helper.py"
    INSTALLED_HELPER.parent.mkdir(parents=True, exist_ok=True)
    os.chmod(INSTALLED_HELPER.parent, 0o755)
    tmp = INSTALLED_HELPER.with_suffix(".new")
    shutil.copyfile(src, tmp)
    # Only the installing user's group may run it (sudo tells us who that is).
    gid = int(os.environ.get("SUDO_GID", "0"))
    os.chown(tmp, 0, gid)
    os.chmod(tmp, 0o750 if gid else 0o755)
    os.replace(tmp, INSTALLED_HELPER)
    typer.echo(f"installed {INSTALLED_HELPER}")
    if _apparmor():
        APPARMOR_PROFILE.write_text(PROFILE, encoding="utf-8")
        os.chmod(APPARMOR_PROFILE, 0o644)
        res = subprocess.run(
            ["apparmor_parser", "-r", str(APPARMOR_PROFILE)],
            capture_output=True,
            text=True,
            check=False,
        )
        if res.returncode != 0:
            typer.echo(f"apparmor_parser failed: {res.stderr.strip()}", err=True)
            raise typer.Exit(1)
        typer.echo(f"loaded the AppArmor profile {APPARMOR_PROFILE}")
    else:
        typer.echo("no AppArmor here: the helper runs unconfined")
    typer.echo("now, as yourself (not root): hillab netns check")


@netns_app.command("uninstall")
def uninstall() -> None:
    """Remove the helper and its profile. Run with sudo."""
    _need_root()
    if APPARMOR_PROFILE.exists():
        if _apparmor():
            subprocess.run(["apparmor_parser", "-R", str(APPARMOR_PROFILE)], check=False)
        APPARMOR_PROFILE.unlink()
        typer.echo(f"removed {APPARMOR_PROFILE}")
    if INSTALLED_HELPER.exists():
        INSTALLED_HELPER.unlink()
        typer.echo(f"removed {INSTALLED_HELPER}")


@netns_app.command("check")
def check() -> None:
    """Build a throwaway two-node network with an impairment, then tear it down."""
    import tempfile

    from hillab.station.drivers.base import ActionLog, DriverError
    from hillab.station.network import SimNetwork, helper_command

    if sys.platform != "linux":
        typer.echo("simulated networks need Linux", err=True)
        raise typer.Exit(2)
    typer.echo(f"helper: {' '.join(helper_command())}")
    net = SimNetwork(Path(tempfile.mkdtemp(prefix="hillab-netns-")), ActionLog())
    try:
        net.start()
        net.build(["a", "b"], [{"link": "a-b", "delay": "10ms", "loss": "1%"}])
        links = net.run(["ip", "-brief", "link"]).stdout
        qdiscs = net.run(["tc", "qdisc", "show", "dev", "hl-0"]).stdout
    except DriverError as e:
        typer.echo(f"failed: {e}", err=True)
        raise typer.Exit(1) from e
    finally:
        net.stop()
    typer.echo(links.rstrip())
    typer.echo(qdiscs.rstrip())
    if not net.verify_stopped():
        typer.echo("the namespace outlived the check", err=True)
        raise typer.Exit(1)
    typer.echo("ok: simulated networks work here")
