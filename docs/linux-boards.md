# Yocto and embedded Linux

HIL Lab builds Yocto images with [kas](https://kas.readthedocs.io) and tests them in QEMU and on
real boards. It runs Yocto's own `ptest` and `oeqa` runtime tests, with the same plan, records,
diagnoses and gates you use for an MCU.

A Linux board is a lab station like any other, with two differences. Writing it means writing a
whole disk image, which takes minutes rather than seconds. Booting it goes through U-Boot, a
kernel and a login. The [plan format](plan-format.md) lists every key mentioned here.

The example is
[examples/yocto-qemu](https://github.com/hillab-dev/hillab/tree/main/examples/yocto-qemu). It
builds `core-image-minimal` for QEMU's arm64 machine and for NXP's FRDM-IMX93, with the ptests of
zlib, lzo and bzip2 and an SSH server. Both run nightly on the reference bench.

## Build an image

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

A Yocto build runs `kas build` in the kas container image, pinned by digest. It needs a Linux
machine with Docker or Podman.

The first build takes hours. Later builds take minutes, because each build keeps a work
directory per machine, and every build on the machine shares the downloads and sstate.

If you can, give Yocto builds a machine of their own: a [worker](remote-agent.md) with CPU and
memory limits (`builds: {cpus, memory}` in its `config.yaml`). That way a build doesn't starve
the coordinator or anyone else using the machine.

NXP's BSP (meta-imx) is covered by NXP's EULA. A machine builds it only if the machine's owner
has accepted the EULA, with `builds: {accept_licenses: [fsl-eula]}` in that machine's
`config.yaml`. A plan can't accept it on the owner's behalf. `hillab check` warns about kas files
that need it.

The record keeps the kas lock and each layer's commit, so you can repeat a build.

## Test in QEMU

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

The `ptest` runner boots the image with the build's own QEMU and runs `ptest-runner` on the
console. Each package's results become cases (`ptest:zlib`, and so on).

The `oeqa` runner runs Yocto's `testimage` on the machine that built the image.

Both run where the image was built, on Linux.

## Add a board to the lab

A Linux board is a station whose flash driver writes a whole image:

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

The device's `target` is the Yocto machine, so any build for that machine runs on this station.

### Writing the image

Two flash drivers write Linux images. The [inventory format](inventory-format.md) lists each
driver's settings.

* `fastboot` uses U-Boot's fastboot over USB. Use it for boards whose U-Boot supports USB.
* `recovery` is for boards whose U-Boot can't use USB, such as the FRDM-IMX93 as shipped. A small
  recovery Linux lives in the last blocks of the board's eMMC. U-Boot starts it, and it writes
  the image over a USB network link, then reads back the ranges in the image's `.bmap` and
  checks them. The example builds the recovery image (`hillab-recovery`). You write it to the
  board once, by hand.

### Power

The power driver must cut power to the board itself, not to its console. In the example that is
a hub port feeding the board's power input. The console stays up through a power cycle.

### The canary

A Linux station's `canary:` names its known-good image, a disk image such as a `.wic.zst`,
with its `.bmap` beside it to check the write. The canary check writes that image, boots it to a
root shell, and looks for the `expect` text, such as `login:`, in what it printed. HIL Lab also
writes the known-good image back after every job, so the next job starts from known software.

### How a board boots

Every Linux target, board or QEMU, boots through the same sequence from power-on. Each step
has its own timeout and its own diagnosis if it doesn't happen:

| Diagnosis | What went wrong |
| --- | --- |
| `bootloader_timeout` | U-Boot didn't come up, or it ran but started no kernel |
| `kernel_timeout` | No kernel started, on a target with no bootloader step (QEMU starts the kernel itself) |
| `kernel_panic` | The kernel panicked, at any point |
| `unexpected_reset` | The board restarted partway through booting |
| `login_timeout` | The kernel started, but no login prompt appeared |
| `shell_timeout` | There was a login prompt, but `root` got no shell |
| `ssh_unreachable` | There was a shell on the console, but SSH didn't answer |
| `network_setup_failed` | The board's USB network link didn't appear |

All of these are the lab's fault, whether they happen in ptest, oeqa or a pytest test's
`dut.boot_to_shell()`. The job is `broken` and retried on another station. It never counts as
`failed`.

Once the board is up, problems belong to the test. A `dut.shell` command that doesn't finish
(`shell_timeout`), or that fails under `run_ok` (`command_failed`), makes the job `failed`.

`dut.shell` reaches the board over SSH when its flash driver gives a network link (the
`recovery` driver does, over the board's USB network), and over the console otherwise. A flash
or console driver can also offer its own transport, such as adb or telnet, and that comes before
both ([writing drivers](writing-drivers.md#optional-methods)).

Images log `root` in without a password (`empty-root-password`).

## Run tests on the board

To run the same tests on the board, give them a `lab` variant on the board's build:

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

`ptest` writes the image, boots it and runs `ptest-runner` on the console, as it does in QEMU.

`oeqa` on a board runs the tests Yocto exported at build time. The build needs
`IMAGE_CLASSES += "testexport"` and the `do_testexport` task; the example's `kas/frdm-imx93.yml`
shows how. The bench host then runs `oe-test` against the board over SSH, on the board's USB
network link. oeqa's ping test is skipped on a board, because SSH goes through a local port
forward.

### Sharing a board between tests

Writing an image takes a while, so `share_lease: true` lets consecutive tests in one run share
the board. After a test passes, the next test that shares and tests the same build boots the
image that is already written. The known-good image goes back only after the last of them. HIL
Lab calls this lease reuse. The [station timeline](history.md#the-station-timeline) shows the
time a board waits for the next test as `held`.

A failure ends the sharing, and so does an untrusted run. The run record counts each job's
`image_writes` and `known_good_writes`.

## Set up the bench host

The bench host is usually a [remote agent](remote-agent.md). It needs `ssh`, plus NXP's `uuu`
if you use the `fastboot` driver. Images are decompressed on the board, not on the host.

Each time the board boots, its USB device port shows up on the host as a network interface. HIL
Lab only needs that interface up with an IPv6 link-local address. On a host managed by
`systemd-networkd`, set the interface up once as the [bench guide](bench-guide.md) describes.
Otherwise networkd may disturb the host's other routes (Tailscale's, for example) every time the
board boots.

## How long it takes

Measured on the reference bench, with an FRDM-IMX93 attached to a Beelink mini PC:

* Writing an image takes about 30 s: 8 s from U-Boot to the recovery Linux, 11 s to decompress a
  1 GiB image on the board, and 1.3 s to check it.
* Booting the written image to a root shell takes about 35 s.
* `ptest` of the three packages takes about 7.5 minutes, and oeqa's five suites about 7 s.
