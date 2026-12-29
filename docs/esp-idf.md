---
description: Build, flash and test ESP-IDF projects with HIL Lab, on real boards and in QEMU, including Unity test apps.
title: Hardware-in-the-loop testing for ESP-IDF
---

# ESP-IDF

HIL Lab builds, flashes and tests ESP-IDF projects with the same plan, stations, records,
diagnoses and gates as the [other platforms](platforms.md). This page covers what's specific
to ESP-IDF.

For a complete working project, see
[examples/esp-idf-demo](https://github.com/hillab-dev/hillab/tree/main/examples/esp-idf-demo).
It has a smoke test and a Unity test app. The same example is also a standalone repo you can
clone: [hillab-demo-esp-idf](https://github.com/hillab-dev/hillab-demo-esp-idf).

HIL Lab supports ESP-IDF v6.1. Only the machine that builds needs ESP-IDF.
Bench hosts receive the built images and flash them with esptool. A bench host that only
flashes ESP32 boards needs just the `esptool` extra:

=== "uv"

    ```sh
    uv tool install "hillab[esptool]"
    ```

=== "pip"

    ```sh
    pipx install "hillab[esptool]"
    ```

## Set up a project

1. Install ESP-IDF by following its own guide, for example into `~/esp/esp-idf` with
    `./install.sh esp32c3`, or with Espressif's installer, `eim`. HIL Lab finds it through
    `$IDF_PATH`, at `~/esp/esp-idf`, or as the one selected in `eim`. It sets up the ESP-IDF
    environment itself, so you don't need to activate it first.
2. In your project, run `hil init --chip esp32c3` (`hil` is an alias for `hillab`). HIL Lab
    recognizes an ESP-IDF project by its `CMakeLists.txt` including `project.cmake`. It pins the
    installed ESP-IDF release and writes a smoke test. If the project has a Unity test app in
    `test/`, it also adds a build and a test for that app. Without `--chip`, it uses
    `CONFIG_IDF_TARGET` from `sdkconfig.defaults`, and falls back to `esp32c3`.
3. Run `hil check`, `hil lab check` and `hil run`. [Try it, no hardware](quickstart.md) covers
    a first run in QEMU with no board, and
    [Add your first board](first-board.md) covers `hil lab check` and running on a board.

## Write the plan

```yaml
defaults:
  toolchain: "esp-idf@v6.1"     # a release; "esp-idf@v6.1.1" pins the patch

builds:
  - id: app
    system: esp-idf
    targets: [esp32c3, esp32s3]  # chips, not boards: one build job each
    extra_args: ["-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.ci"]

tests:
  - id: smoke
    build: app
    runner: pytest
    entry: tests/hil/test_smoke.py
    variants:
      hw: { provider: lab }        # a station whose chip is the build's target
```

How ESP-IDF builds work:

* `targets` are ESP-IDF targets, the names `idf.py --list-targets` prints. `hil check` warns
  about a target it doesn't know, such as a board name.
* `extra_args` are passed to `idf.py` before `build`. `snippets` only apply to Zephyr.
* Each build runs `idf.py -B <build dir> -DIDF_TARGET=<chip> -DSDKCONFIG=<build dir>/sdkconfig
  build`. Because `sdkconfig` lives in the build directory, your checkout stays clean and builds
  for different chips don't interfere with each other.

## Match builds to stations

An ESP-IDF job runs on a device whose `chip` label matches the build's target. The label
defaults to the `chip` setting of the esptool flash driver. One station can serve both
ecosystems: Zephyr builds match its `target`, and ESP-IDF builds match its chip.

```yaml
  - id: esp32c3-a
    labels: { board: esp32c3_devkitc }
    devices:
      - role: dut
        target: esp32c3_devkitc/esp32c3     # used by Zephyr builds
        flash: { driver: esptool, port: /dev/serial/by-id/usb-Silicon_Labs_CP2102N-...-port0, chip: esp32c3 }
        console: { driver: serial, port: /dev/serial/by-id/usb-Silicon_Labs_CP2102N-...-port0, baud: 115200, dtr: false, rts: false }
```

If the flash driver uses `chip: auto`, add the label yourself: `labels: { chip: esp32c3 }`.

In a test, `dut.flash(hillab.artifact)` writes every image at its offset, using the build's
flash mode, size and frequency. esptool resets the chip afterwards, so the test can expect the
boot output next.

## Run without a board

Give a test a `qemu` variant and it runs in Espressif's QEMU, on the ESP32, ESP32-C3 or ESP32-S3:

```yaml
    variants:
      emu: { provider: qemu }      # each of the build's targets QEMU has
      hw: { provider: lab }
```

`hil init --emulated` writes a plan with only the `emu` variant. The same test files run in both:
`dut.flash()` puts every image from `flasher_args.json` in the emulated flash and boots it, and
the console is the chip's UART0.

The machine that runs the test needs Espressif's QEMU
([how to install it](quickstart.md#2-install-the-toolchain-and-an-emulator)). HIL Lab looks at
`HILLAB_QEMU_BIN`, then `PATH`, then ESP-IDF's tools directory (`$IDF_TOOLS_PATH`,
`~/.espressif`, or where `eim` put the tools), and uses the first QEMU that has the chip. It passes the same options as
`idf.py qemu`.

What to know about it:

* There is no Wi-Fi or Bluetooth. Ethernet works through QEMU's `open_eth` device.
* Timing isn't the chip's. Don't measure performance there.
* The flash size must be 2, 4, 8 or 16 MB.
* The console must be on UART0, ESP-IDF's default, not on the chip's USB.
* On the ESP32-S3, some apps hang before `app_main`. An app that uses the UART driver, such as the
  [demo project](https://github.com/hillab-dev/hillab/tree/main/examples/esp-idf-demo)'s, can wait
  for a clock calibration that QEMU never finishes. Run those as an ESP32 or ESP32-C3.

## Run Unity test apps

ESP-IDF's unit test apps (`unity_run_menu()`) wait on the console for you to pick which tests
to run. `hillab.testkit.unity` makes that selection for you. It records each Unity test as a
case under the test that ran it, and fails that test if any Unity test fails:

```python
from hillab.testkit import unity


def test_checksum(dut, hillab):
    dut.flash(hillab.artifact)
    unity.run(hillab, "[checksum]", timeout="30s")  # "*" for all, '"name"' for one
```

From a phase in the test kit, the call is the same: `unity.run(t, "[checksum]")`.

* `timeout` applies to each Unity test. It is the longest HIL Lab waits for the next result.
* A crash (Guru Meditation, abort, stack overflow) fails the test that was running, and the crash
  line becomes its message.
* A selection that runs no tests fails unless you pass `allow_empty=True`. The usual cause is a
  misspelled tag, or test cases the linker dropped. To keep them, the component that holds the
  `TEST_CASE`s needs `WHOLE_ARCHIVE` in its `idf_component_register`.
* Tests that reset the chip (`[leaks]` and multi-stage tests) and `[multi_device]` tests aren't
  supported. Leave them out of your selection with a tag.

## Port tests from pytest-embedded

HIL Lab doesn't load pytest-embedded. Its `dut` fixture collides with HIL Lab's own, and HIL Lab
already handles the flashing, console and lab work that pytest-embedded would do. To port a
`pytest_*.py` test, translate the calls:

| pytest-embedded | HIL Lab |
| --- | --- |
| `dut.expect("...")` | `dut.console.expect("...")` |
| `dut.write("...")` | `dut.console.send("...\r")` |
| `dut.run_all_single_board_cases()` | `unity.run(hillab, "*")` |
| `@pytest.mark.esp32c3`, `--target` | the build's `targets` and the variant's `requires` |
| `@idf_parametrize`, `sdkconfig.ci.*` | one build per configuration, with `extra_args: ["-DSDKCONFIG_DEFAULTS=..."]` |

## What a build records

* The images: everything `flasher_args.json` names (bootloader, partition table, app, OTA
  data), `flasher_args.json` itself, and the ELF for decoding backtraces.
* Provenance: the ESP-IDF version, the resolved `sdkconfig`, and the component manager's
  `dependencies.lock` if the project has one.
* Sizes, from ESP-IDF's `esp_idf_size`, so a gate can stop ROM growth.
  `rom_bytes` is the image's size in flash. `ram_bytes` is the chip's RAM in use: DRAM, IRAM
  and RTC memory, not counting flash-mapped regions.

When a build fails, its message is the first compiler, linker or CMake error in the log.
