# BLE link: two topologies, simulated and on the bench

Two two-node topologies over a `ble` medium, from Zephyr's Bluetooth samples (Apache-2.0):

* `hr`: the heart-rate central and peripheral (`hr-central/`, `hr-peripheral/`, unchanged).
* `write`: the GATT write central and peripheral (`write-central/`, `write-peripheral/`). Four
  changes: the peripheral's build finds the shared `gatt_write_common.c` in `write-central/`,
  and the central connects to devices heard at -70 dBm or louder instead of -50 dBm, since
  BabbleSim's default channel puts two devices at -59 dBm (on the bench, the DKs side by side
  heard each other at -50 dBm, right at the original cutoff); and it connects only to a device
  advertising the peripheral's name (`Zephyr GATT Write`), which the peripheral now puts in
  its advertisement as well as its scan response. It took the first such device
  before, and on the bench once took a neighbour's BLE device instead of its peripheral.

Each test runs on

* **`sim`**: BabbleSim (`nrf52_bsim`), both nodes on one simulated radio. Ten simulated seconds
  take about 0.1 s; the radio's seed is the record's `seed`, and `hillab repro` replays the
  run console for console. The host needs BabbleSim
  ([operating.md](../../docs/operating.md#babblesim)).
* **`hw`**: two nRF52840 DKs, one station each, leased together; the medium is the air between
  them. The DK builds print to RTT as well as the UART (`boards/nrf52840dk_nrf52840.conf` in each
  app), so each station's console can be either.

`hr-link` (`tests/test_hr.py`) flashes both nodes, waits for the connection and the subscription,
and measures the notification rate: from BabbleSim's simulated-time stamps on `sim`, from when
the lines arrived on `hw`. On the boards, the lines reach the host in pairs, 3 ms apart every 2 s.
That is Zephyr's deferred logging, not the radio: with `CONFIG_LOG=y`, `printk` output waits until
10 messages are buffered or a second has passed (`CONFIG_LOG_PROCESS_TRIGGER_THRESHOLD`,
`CONFIG_LOG_PROCESS_THREAD_SLEEP_MS`). So the period is a median over 17 notifications.

`throughput` (`tests/test_throughput.py`) has both sides write without response as fast as they can
and takes the median of five one-second rates on each side, after the first.

```sh
hillab check
hillab run
```

Measured (Dec 2026, Zephyr 4.2.0): `hr-link` 1.000 s per notification on `sim` (~0.1 s of wall
time), 0.99 s on `hw` (~40 s, flashing included); `throughput` 312 kbit/s each way on `sim`, 289 and 282 kbit/s (central, peripheral) on `hw`.
