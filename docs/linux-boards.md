# Yocto images and Linux boards

Jigworks builds Yocto images with [kas](https://kas.readthedocs.io), then tests them in QEMU and
on a real board: Yocto's own `ptest` and `oeqa` runtime tests, with the same plan, records,
diagnoses and gates as an MCU. A Linux board is a lab station like any other, except that
writing it means a whole disk image (minutes, not seconds) and booting it goes through U-Boot,
a kernel and a login. This page is the guide; the [plan format](plan-format.md#yocto-builds) has
every key, and decisions [0011](decisions/0011-yocto.md) and
[0012](decisions/0012-linux-stations.md) have the design.

The example is
[examples/yocto-qemu](https://github.com/jigworks-dev/jigworks/tree/main/examples/yocto-qemu):
`core-image-minimal` for QEMU's arm64 machine and for NXP's FRDM-IMX93, with the ptests of zlib,
lzo and bzip2 and an SSH server. Both run nightly on the reference bench.

## Building

```yaml
builds:
  - id: image
    system: yocto
    kas: kas/qemuarm64.yml
    machine: qemuarm64
  - id: frdm
    system: yocto
    kas: kas/frdm-imx93.yml
    machine: imx93-11x11-lpddr4x-frdm
```

* A Yocto build runs `kas build` in the kas container image (pinned by digest), on a Linux
  machine with Docker or Podman. Builds take hours the first time and minutes after: each
  build keeps a work dir per machine, and downloads and sstate are shared by every build on
  the machine.
* Give Yocto builds a machine of their own if you can: a [worker](remote-agent.md) with
  CPU and memory limits (`builds: {cpus, memory}` in its `config.yaml`), so a build doesn't
  starve the coordinator or the machine's other users.
* NXP's BSP (meta-imx) is under NXP's EULA: a machine builds it only if its owner accepted it
  (`builds: {accept_licenses: [fsl-eula]}` in that machine's `config.yaml`). A plan can't
  accept it; `jigworks check` warns about kas files that need it.
* The record keeps the kas lock and each layer's commit, so a build can be repeated.

## Testing in QEMU

```yaml
tests:
  - id: ptest
    build: image
    runner: ptest
    packages: [zlib, lzo, bzip2]
    timeout: 30m
    variants:
      qemu: { provider: qemu }
  - id: oeqa
    build: image
    runner: oeqa
    args: [ping, ssh, scp, date, df]
    variants:
      qemu: { provider: qemu }
```

`ptest` boots the image with the build's own QEMU and runs `ptest-runner` on the console; each
package's results become cases (`ptest:zlib`, ...). `oeqa` runs Yocto's `testimage` on the
machine that built the image. Both run where the image was built, on Linux.

## A Linux board in the lab

A board is a station whose flash driver writes a whole image:

```yaml
stations:
  - id: frdm-imx93-a
    labels: { board: frdm-imx93 }
    canary: { image: canaries/frdm-imx93.wic.zst, expect: "login:", timeout: 5m }
    devices:
      - role: dut
        target: imx93-11x11-lpddr4x-frdm
        flash: { driver: recovery, usb: "1-1.2", recovery_block: 60547072 }
        console: { driver: serial, port: /dev/serial/by-id/usb-1a86_USB_Dual_Serial_...-if00, baud: 115200 }
        power: { driver: uhubctl, hub: "1-1.3", port: 4, powers_console: false }
```

* **The target is the Yocto machine**, so a build for that machine runs on this station.
* **Writing it.** `fastboot`: U-Boot's fastboot over USB, for boards whose U-Boot has USB.
  `recovery`: for boards whose U-Boot can't use USB (the FRDM-IMX93 as shipped), a small
  recovery Linux kept in the eMMC's last blocks is started from U-Boot and writes the image over
  a USB network link, then reads back the `.bmap`'s ranges and checks them. The recovery image is
  built by the example (`jigworks-recovery`) and written to the board once, by hand. See the
  [inventory format](inventory-format.md) for each driver's settings.
* **Booting it.** A power cycle, then one boot sequence for every Linux target, each step with
  its own timeout and diagnosis: U-Boot (`bootloader_timeout`), the kernel (`kernel_timeout`
  when QEMU starts none, `kernel_panic` at any point), a login prompt (`login_timeout`), a root
  shell (`shell_timeout`), SSH (`ssh_unreachable`); a board that restarts mid-boot is
  `unexpected_reset`, and a missing USB network link `network_setup_failed`. Every one is the
  lab's, in ptest, oeqa and a pytest test's `dut.boot_to_shell()` alike: the job is `broken` and
  retried elsewhere, never `failed`. Once the board is up, a `dut.shell` command that doesn't
  finish (`shell_timeout`), or fails under `run_ok` (`command_failed`), is the test's: `failed`. Images log `root` in without a password (`empty-root-password`).
* **The canary** is a known-good image: written and booted to a login prompt to qualify the
  station, and written back after every job, so the next job starts from known software.
* **Power** must cut the board itself (here a hub port feeding its power input), not its
  console, which stays up through a power cycle.

The same tests run on the board with a `lab` variant on the board's build:

```yaml
  - id: ptest-frdm
    build: frdm
    runner: ptest
    packages: [zlib, lzo, bzip2]
    share_lease: true
    variants:
      hw: { provider: lab }
  - id: oeqa-frdm
    build: frdm
    runner: oeqa
    args: [ping, ssh, scp, date, df]
    share_lease: true
    variants:
      hw: { provider: lab }
```

* `ptest` writes the image, boots it and runs `ptest-runner` on the console, as in QEMU.
* `oeqa` on a board runs the tests Yocto exported at build time: the build needs
  `IMAGE_CLASSES += "testexport"` and the `do_testexport` task (see the example's
  `kas/frdm-imx93.yml`), and the bench host runs `oe-test` against the board over SSH on its USB
  network link. oeqa's ping test is skipped there (SSH goes through a local port forward).
* `share_lease: true` lets consecutive tests of one run share the board: after a test passes,
  the next one that shares and tests the same build boots the image already written, and the
  known-good image goes back only after the last (lease reuse). A failure ends sharing; so
  does an untrusted run. The run record counts each job's `image_writes` and
  `known_good_writes`.

## The bench host

The bench host (usually a [remote agent](remote-agent.md)) needs `ssh`, and NXP's `uuu` for the
`fastboot` driver; images are decompressed on the board. The board's USB device port appears on it as a network interface each
time the board boots; Jigworks only needs that interface up with an IPv6 link-local address. On
a host managed by `systemd-networkd`, set it up once as the
[bench guide](bench-guide.md#a-linux-boards-usb-network-link) says, or networkd may disturb the
host's other routes (Tailscale's, for one) on every board boot.

Measured on the reference bench (FRDM-IMX93 through a Beelink mini PC): a write ~30 s (U-Boot
to recovery Linux 8 s, 1 GiB image decompressed on the board 11 s, check 1.3 s), then the image
to a root shell in ~35 s; `ptest` of the three packages ~7.5 min, `oeqa`'s five suites ~7 s.
