"""Packet reception between two boards, per channel and direction.

On each channel, both boards scan for energy, each sends 100 numbered frames while the other
counts what it hears, and both scan again. The limit is on reception. If every direction that
missed it had enough interference to explain the frames it lost, ``noisy_room`` blames the room:
the attempt is ``broken`` (the lab), not ``failed`` (the code).
"""

from hillab import Diagnosis, Measurement, diagnoses, measures, phase, test, units

FRAMES = 100
SCAN_SAMPLES = 300  # 1 ms each, before and after a channel's frames
BIN_DB = 5  # the width of the firmware's energy bins
# Energy this far below the frames' own can still cost some of them.
MARGIN_DB = 10
# With nothing heard there's no signal to compare with: count any energy well above the
# receiver's own noise, which reads about -95 dBm.
FAINTEST_DBM = -75
# A frame is on the air for about 1.4 ms, so it overlaps at most three 1 ms samples.
SAMPLES_PER_FRAME = 3
PROMPT = r"link:~\$ "


def command(node, line, reply, timeout="5s"):
    """Send one shell command; the match of its reply. The firmware ends a reply with ``;``."""
    node.console.send(f"{line}\n".encode())
    m = node.console.expect(rf"{reply};|error: [^\r\n]*[\r\n]", timeout=timeout)
    assert not m.group(0).startswith("error:"), f"{line!r}: {m.group(0).strip()}"
    return m


def scan(node, channel):
    """The channel's energy, 1 ms at a time: [(a bin's lower edge in dBm, its samples), ...]."""
    m = command(
        node,
        f"link scan {channel} {SCAN_SAMPLES}",
        rf"scanned channel={channel} samples=\d+ failed=(\d+) energy=([-\d:,]*)",
    )
    bins = [tuple(map(int, b.split(":"))) for b in m.group(2).split(",") if b]
    taken = sum(n for _, n in bins)
    assert taken >= SCAN_SAMPLES / 2, f"channel {channel}: {m.group(1)} of the samples failed"
    return bins


def interference(bins, rssi):
    """The percentage of samples with enough energy to cost a frame heard at ``rssi``."""
    threshold = FAINTEST_DBM if rssi is None else rssi - MARGIN_DB
    strong = sum(n for floor, n in bins if floor + BIN_DB > threshold)
    return 100 * strong / sum(n for _, n in bins)


def send(sender, receiver, channel, run, dbm):
    """Send a run's frames one way: which were heard ("1101..."), and their median RSSI
    (``None`` if none were)."""
    command(receiver, f"link listen {channel} {run}", rf"listening channel={channel} run={run}")
    sent = command(
        sender,
        f"link send {channel} {run} {FRAMES} {dbm}",
        rf"sent channel={channel} run={run} count={FRAMES} failed=(\d+)",
        timeout="10s",
    )
    assert sent.group(1) == "0", f"the radio didn't send {sent.group(1)} of {FRAMES} frames"
    m = command(
        receiver,
        "link report",
        rf"heard channel={channel} run={run} count=(\d+) rssi=(-?\d+) frames=([0-9a-f]+)",
    )
    # Bit n of byte n/8 is frame n.
    heard = "".join(f"{byte:08b}"[::-1] for byte in bytes.fromhex(m.group(3)))[:FRAMES]
    assert heard.count("1") == int(m.group(1)), "the report's count and its frames disagree"
    return heard, int(m.group(2)) if "1" in heard else None


def noisy_room(t, phase, error):
    """The room's fault, if interference can explain every direction that missed the limit."""
    if error is not None:
        return None
    if any(m.outcome == "fail" for m in phase.measurements if m.name != "reception"):
        return None  # such as a limit on rssi: noise doesn't weaken the signal
    points = {m.name: m.points for m in phase.measurements}
    noise = {(p.at["channel"], p.at["direction"]): p.value for p in points["interference"]}
    why = []
    for p in points["reception"]:
        if p.outcome != "fail":
            continue
        channel, direction = p.at["channel"], p.at["direction"]
        lost, busy = 100 - p.value, noise[channel, direction]
        if lost > SAMPLES_PER_FRAME * busy:
            return None  # more than the room can explain: the missed limit stands
        why.append(f"channel {channel}, {direction}: lost {lost:.0f}%, interference {busy:.0f}%")
    if not why:
        return None
    return Diagnosis("rf_environment_noisy", "station", "the room is too noisy: " + "; ".join(why))


@phase(kind="setup")
def flash_both(t):
    for role in ("a", "b"):
        node = t.node(role)
        node.power.on()
        node.flash(node.image)
        node.console.expect(PROMPT, timeout="10s")  # the shell drops input sent before its prompt


@phase
@diagnoses(noisy_room)
@measures(
    Measurement("reception").with_unit(units.PERCENT).with_dimensions("channel", "direction"),
    Measurement("interference").with_unit(units.PERCENT).with_dimensions("channel", "direction"),
    Measurement("rssi").with_unit(units.DBM).with_dimensions("channel", "direction"),
)
def link(t):
    nodes = {role: t.node(role) for role in ("a", "b")}
    frames = ["channel,direction,heard"]
    run = 0
    for channel in t.params["channels"]:
        before = {role: scan(n, channel) for role, n in nodes.items()}
        sent = []
        for tx, rx in (("a", "b"), ("b", "a")):
            run += 1
            sent.append((tx, rx, *send(nodes[tx], nodes[rx], channel, run, t.params["tx_dbm"])))
        after = {role: scan(n, channel) for role, n in nodes.items()}
        for tx, rx, heard, rssi in sent:
            at = {"channel": channel, "direction": f"{tx} to {rx}"}
            t.measure("reception", 100 * heard.count("1") / FRAMES, **at)
            # At the receiver, where it does the harm; the worse of the two scans.
            noise = max(interference(before[rx], rssi), interference(after[rx], rssi))
            t.measure("interference", round(noise, 1), **at)
            if rssi is not None:
                t.measure("rssi", rssi, **at)
            frames.append(f"{channel},{tx} to {rx},{heard}")
    t.attach("frames.csv", "\n".join(frames) + "\n", mime="text/csv")


@phase(kind="teardown")
def power_off(t):
    for role in ("a", "b"):
        t.node(role).power.off()


test = test("link", phases=[flash_both, link, power_off])
