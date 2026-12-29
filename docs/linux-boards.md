---
description: Build Yocto images with kas and test them with HIL Lab, in QEMU and on real embedded Linux boards, including ptest and oeqa.
title: Hardware-in-the-loop testing for Yocto and embedded Linux
---

# Yocto and embedded Linux

HIL Lab builds Yocto images with [kas](https://kas.readthedocs.io) and tests them in QEMU and on
real boards. It runs Yocto's own `ptest` and `oeqa` runtime tests, with the same plan, records,
diagnoses and gates you use for an MCU.

A Linux board is a lab station like any other, with two differences. Writing it means writing a
whole disk image, which takes longer than flashing an MCU. Booting it goes through U-Boot, a
kernel and a login. The [plan format](plan-format.md) lists every key mentioned here.

The example is
[examples/yocto-qemu](https://github.com/hillab-dev/hillab/tree/main/examples/yocto-qemu). It
builds `core-image-minimal` for QEMU's arm64 machine and for NXP's FRDM-IMX93, with the ptests of
zlib, lzo and bzip2 and an SSH server.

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

A Yocto build runs `kas build` in the kas container image (`ghcr.io/siemens/kas/kas`, pinned by
digest). It needs a Linux machine with Docker or Podman, and nothing else: you don't install
kas. Only a build that sets `runtime: host` runs the `kas` on `PATH`, and that machine needs it
(`pip install kas`). A Mac or a Windows PC can't build Yocto images, with or without a container
engine: the build requires a Linux host.

The first build takes hours and tens of gigabytes of disk, and it needs a lot of CPU and memory.
[Prebuilt parts](#sstate-mirror) can shorten it.
Later builds are much shorter, because each build keeps a work directory per machine, and every
build on the machine shares the downloads and sstate. Cap a shared machine with
`builds: {cpus, memory}` (below).

If you can, give Yocto builds a machine of their own: a [worker](remote-agent.md) with CPU and
memory limits (`builds: {cpus, memory}` in its `config.yaml`). That way a build doesn't starve
the coordinator or anyone else using the machine.

NXP's BSP (meta-imx) is covered by NXP's EULA. A machine builds it only if the machine's owner
has accepted the EULA. Add this to the `config.yaml` in that machine's home directory
(`<home>/config.yaml`, see the [config format](config-format.md#builds)):

```yaml
builds:
  accept_licenses: [fsl-eula]
```

A plan can't accept it on the owner's behalf. `hil check` (`hil` is an alias for `hillab`) warns
about kas files that need it (`needs_license`).

The record keeps the kas lock and each layer's commit, so you can repeat a build.

### Prebuilt parts for the first build {#sstate-mirror}

The Yocto Project publishes the sstate of its own builds. A build that uses it downloads the
parts that match its configuration and builds only the rest. The example has a kas file that
turns this on, `kas/sstate-mirror.yml`. Add it to a build's kas file with a `:`:

```yaml
builds:
  - id: image
    system: yocto
    kas: kas/qemuarm64.yml:kas/sstate-mirror.yml
    machine: qemuarm64
```

For your own project, copy the file next to your kas file. It enables
`core/yocto/sstate-mirror-cdn`, a configuration fragment in openembedded-core, so your
openembedded-core must have that fragment.

* It helps most with an image close to the Yocto Project's own: one of its releases, `poky` and a
  QEMU machine. A vendor's BSP, such as NXP's, or your own changes to the toolchain or the distro
  leave more to build here.
* The build needs the internet while it runs. An untrusted build runs
  [with no network](security.md#yocto-builds), so it can't use the mirror.
* The parts are binaries from the Yocto Project's servers. Leave the file out if everything in
  your image must be built from source on your own machines.

What it downloads goes into the machine's sstate, which every Yocto build there shares.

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

* `fastboot` uses U-Boot's fastboot over USB. Use it for boards whose U-Boot supports USB. The
  driver is [experimental](platform-support.md#drivers). It writes with NXP's `uuu`, which the bench host
  needs, and `uuu`'s udev rule, which `uuu -udev` prints. Install the rule as `uuu`'s documentation
  describes, and check that `uuu -lsusb` shows the board.
* `recovery` is for boards whose U-Boot can't use USB, such as the FRDM-IMX93 as shipped. A small
  recovery Linux lives in the last blocks of the board's eMMC. U-Boot starts it, and it writes
  the image over a USB network link, then reads back the ranges in the image's `.bmap` and
  checks them. The example builds the recovery image (`hillab-recovery`). You write it to the
  board once, by hand.

#### Writing the recovery Linux the first time

The driver needs the recovery Linux to write anything, so you put it on the board yourself, once, from a
Linux that already runs there. The result must look like this:

* The example's kas file builds `hillab-recovery`, and bitbake deploys it as
  `hillab-recovery-<machine>.itb`, a FIT image holding the kernel, device tree and the recovery
  initramfs.
* The FIT sits raw on the eMMC, starting at block `recovery_block` (512-byte blocks), the value
  in the station's `flash:` settings. The driver has U-Boot read `recovery_blocks` blocks from
  there (default `0x30000`, 96 MiB) and `bootm` them.
* Images are written from the start of the eMMC, and the driver refuses one that would reach
  `recovery_block`. Choose a block past the end of any image you'll write. The size comes from
  the `.bmap`, or from the image itself if there is none. A `.wic.zst` that doesn't record its
  size is decompressed once on the board to count it, before anything is written.

To write it:

1. Boot the board into any Linux with a root shell: the one it came with, or an image you write with
   the vendor's tool (for NXP boards, `uuu` in serial download mode).
2. On the board, find the eMMC and its size. The eMMC is the disk that also has a `boot0`, usually
   `mmcblk0`:

    ```sh
    ls -d /sys/block/mmcblk*
    cat /sys/block/mmcblk0/size       # in 512-byte blocks
    cat /sys/block/mmcblk0/mmcblk0p*/start /sys/block/mmcblk0/mmcblk0p*/size
    ```

3. Choose `recovery_block`. The eMMC's size minus 524288 leaves the last 256 MiB for the recovery
   Linux. It must be past the end (start plus size) of every partition.
4. Copy the `.itb` to the board's `/tmp`, for example with `scp`. Then write it and read it back, with
   your own file name, block number and disk:

    ```sh
    F=/tmp/hillab-recovery-imx93-11x11-lpddr4x-frdm.itb
    BLOCK=60547072
    dd if=$F of=/dev/mmcblk0 bs=512 seek=$BLOCK conv=fsync
    echo 3 > /proc/sys/vm/drop_caches
    N=$(stat -c %s $F)
    dd if=/dev/mmcblk0 bs=512 skip=$BLOCK count=$(( (N + 511) / 512 )) | head -c $N | sha256sum
    sha256sum $F
    ```

    The two checksums must match.

!!! warning
    `dd` writes wherever you tell it to. A wrong disk or block number can overwrite the bootloader
    or the system the board is running.

Set the same number as `recovery_block` in the station's `flash:` settings. Afterwards, `hil lab check`
and a first `hil lab flash` of a canary image should reach `HL-RECOVERY-READY` on the console.

### Power

The power driver must cut power to the board itself, not to its console. In the example that is
a hub port feeding the board's power input. The console stays up through a power cycle.

### The canary

A Linux station's `canary:` names its known-good image, a disk image with the suffix `.wic.zst`,
`.wic.gz` or `.wic`, and the `.bmap` beside it (`name.wic.bmap`) to check the write. The canary
check writes that image, boots it to a root shell, and looks for the `expect` text, such as `login:`, in what it printed. HIL Lab also
writes the known-good image back after every job, so the next job starts from known software.

### How a board boots

Every Linux target, board or QEMU, boots through the same sequence from power-on. Each step
has its own timeout and its own diagnosis if it doesn't happen:

| Diagnosis | What went wrong |
| --- | --- |
| `bootloader_timeout` | The bootloader didn't come up, or it ran but started no kernel |
| `kernel_timeout` | No kernel started, on a target with no bootloader step (QEMU starts the kernel itself) |
| `kernel_panic` | The kernel panicked, at any point |
| `unexpected_reset` | The board restarted partway through booting |
| `login_timeout` | The kernel started, but no login prompt appeared |
| `shell_timeout` | There was a login prompt, but `root` got no shell |
| `ssh_unreachable` | There was a shell on the console, but SSH didn't answer |
| `network_setup_failed` | The board's USB network link didn't appear |

<figure class="diagram">
--8<-- "docs/diagrams/linux-boot.html"
<figcaption>QEMU starts the kernel itself, so it has no bootloader step.</figcaption>
</figure>

HIL Lab recognises each step by its text on the console, and expects U-Boot's. For a board with
another prompt, stop key or login text, a slower boot, or barebox, add
[boot settings](inventory-format.md#boot-settings) to the device.

All of these are the lab's fault, whether they happen in ptest, oeqa or a pytest test's
`dut.boot_to_shell()`. The job is `broken` and retried on another station, unless it's a
[fork PR's](troubleshooting.md#the-console). It never counts as `failed`.

Once the board is up, problems belong to the test. A `dut.shell` command that doesn't finish
(`shell_timeout`), or that fails under `run_ok` (`command_failed`), makes the job `failed`.

`dut.shell` reaches the board over SSH when its flash driver gives a network link (the
`recovery` driver does, over the board's USB network), and over the console otherwise. A flash
or console driver can also offer its own transport, such as adb or telnet, and that comes before
both ([writing drivers](writing-drivers.md#optional-methods)).

Images log `root` in without a password (`empty-root-password`).

### Making the canary image

The example's kas file adds `EXTRA_IMAGE_FEATURES` for an SSH server and an empty root password,
so a `core-image-minimal` built from it boots to a root shell. Put that image's disk image
(`*.rootfs.wic.zst`) and its `.bmap` in `canaries/` beside the plan, and name it in `canary:`.

The build should leave both files in `tmp/deploy/images/<machine>/`. If one is missing,
check the image's `IMAGE_FSTYPES`. Then run `hil lab check`: the canary must reach `login:`.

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

A bench host for a Linux board is a Linux host. The `recovery` driver finds the board's network
interface in Linux's sysfs, and the Yocto builds need Linux. A Mac or a Windows PC can lease
such a station from a coordinator, but it can't be the bench host that writes the board.

### The USB network link

Each time the board boots, its USB device port shows up on the host as a network interface. For
the example's images that is `enx024a57000001`, with the host-side MAC `02:4a:57:00:00:01`. The
board's end is at the fixed address `fe80::4a:57ff:fe00:2`. HIL Lab needs only that interface up
with an IPv6 link-local address on the host. It finds the interface through the station's `usb`
setting, so the interface's name doesn't matter. It sets nothing up itself: it waits for the
address to appear, and a flash fails with `recovery_timeout` if the interface never appears or
never gets one.

How you keep the host's network manager from interfering depends on the host:

* **systemd-networkd** (Ubuntu Server). Add the two files the
  [bench guide](bench-guide.md#a-linux-boards-usb-network-link) gives. Otherwise networkd may
  disturb the host's other routes (Tailscale's, for example) every time the board boots.
* **NetworkManager** (Ubuntu Desktop, Fedora). It will try DHCP on the new interface. Give that
  interface a profile that uses IPv6 link-local only and no IPv4, for example
  `nmcli connection add type ethernet ifname enx024a57000001 con-name hillab-board ipv4.method disabled ipv6.method link-local`.
* **ifupdown** (Debian without a network manager). Give the interface an `inet6` stanza that
  brings it up with a link-local address, for example in `/etc/network/interfaces.d/hillab-board`:
  `allow-hotplug enx024a57000001` and `iface enx024a57000001 inet6 manual` with
  `up ip link set dev enx024a57000001 up`.

The NetworkManager and ifupdown settings are untested, so check them. Boot the board once with
`hil lab requalify <station> --cycles 1`. `ip -6 addr show dev enx024a57000001` must then list an
`fe80::` address, and `journalctl` must show no DHCP on that interface.

## What the lab can't do

HIL Lab can't switch a board's boot mode or move its SD card between the host and the board (an SD
mux). Nothing in the inventory models either.

This matters when a board stops booting from its eMMC, for example because its recovery Linux
is overwritten or its U-Boot is damaged. HIL Lab can't recover it. The station goes
`quarantined` when its canary fails, and a person has to fix the board: set the boot switch (SW1
on the FRDM-IMX93) to serial download by hand, and write the eMMC again with NXP's `uuu`,
for example `uuu -b emmc_all <imx-boot> <image>`. Switch positions and `uuu` arguments depend on the
board revision: check NXP's guide. If the recovery Linux is gone too,
[write it again](#writing-the-recovery-linux-the-first-time).
