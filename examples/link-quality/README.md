# Link quality: is it the radio, or the room?

Two boards count the 802.15.4 frames they hear from each other, on several channels and in both
directions. The test also measures the interference on each channel, so a noisy room isn't
reported as a firmware bug.

The measure is packet reception, not signal strength. RSSI only covers frames that arrived, says
nothing about the ones that didn't, and isn't comparable between radios. It's recorded here, but
has no limit.

## What it does

Both boards run the same Zephyr app (`app/`), which drives the 802.15.4 radio with no network
stack above it and takes commands on its shell. On each channel, the test (`tests/link.py`):

1. Scans for energy on both boards, 300 samples of 1 ms each.
2. Has `a` send 100 numbered frames while `b` counts what it hears, then the other way round.
   Frames go out without checking for a clear channel first and are never repeated, so a loss
   shows up as a loss.
3. Scans again.

It records three measurements, each per channel and direction:

| Measurement | Meaning | Limit |
| --- | --- | --- |
| `reception` | Frames heard, of the 100 sent | at least 90%, in `hillab.yaml` |
| `interference` | Share of the receiver's energy samples strong enough to cost a frame at this link's signal strength | none |
| `rssi` | Median signal strength of the frames heard | none |

The attachment `frames.csv` has one digit per frame, in order: 1 for heard, 0 for lost. A run of
zeros is a burst; scattered ones are something else.

## Who gets the blame

A direction that misses the limit makes the attempt `failed`, the code's fault, unless
interference can explain it. A frame overlaps up to three of the 1 ms samples, so with
interference in 10% of them the room can account for up to 30% of frames lost. If that covers every
direction that missed the limit, the test's diagnoser adds `rf_environment_noisy`, and the attempt
is `broken`, the lab's fault. A noisy channel on which enough frames arrive still passes.

Three things to know:

- The scans run before and after the frames, not during them. A burst that hits only the frames
  is reported as `failed`. `retries: 1` on the test covers a one-off.
- Interference is judged against the signal that arrived, so a firmware change that weakens the
  transmitter makes faint interference count, and can come out `broken`. If your boards don't move,
  add a limit on `rssi` to the plan to catch that.
- `rf_environment_noisy` is a station diagnosis, like a failed flash: the stations become `suspect`
  until their canary passes, and it counts against their health. If your bench is noisy all day,
  choose quieter channels. When the tests run in a worker's sandbox, the coordinator can't check
  the claim, so it records the diagnosis as the test's instead. The attempt is still `broken`, but
  the stations aren't affected.

## Run it

It needs two nRF52840 DKs, one station each; their consoles can be serial or RTT. There is no
simulated variant, since the point is to measure real air.

```sh
hil check
hil run
```

(`hil` is an alias for `hillab`.) To survey the whole band, set `channels` in `hillab.yaml` to
11 to 26. Wi-Fi shares it: channels 15, 20, 25 and 26 fall between or beside Wi-Fi's channels 1, 6
and 11.

At 0 dBm, boards on one bench have a lot of signal to spare, so a radio that lost 20 dB would still
pass. Lower `tx_dbm` (down to -40 on this board) to test closer to the edge.

## Measured

Two DKs on one bench in a room with Wi-Fi (Dec 2026, Zephyr 4.5.0):

| Setup | `reception` | `rssi` | `interference` | Result |
| --- | --- | --- | --- | --- |
| As in the plan: 0 dBm, channels 11, 15, 20, 26 | 100% on every channel, both ways | -31 to -35 dBm | 0% | `passed` |
| -40 dBm, channels 11, 12, 13, 18, 22, 26, limit raised to 99% | 91 to 100% | -70 to -76 dBm | 4 to 13% | `broken`: interference could explain every loss |

The four-channel test takes about a minute on the boards, flashing included.
