"""Response: how fast the board answers a button press, timed from the bench host.

The bench host presses button 1 through a gpio line and waits for LED 1 on another. Both times
are on the bench host's clock (``set`` before the line moves, ``wait_edge`` the kernel's edge
timestamp), so this measures the board even when the station is behind an agent. The firmware
echoes the button to the LED from its interrupt once ``button_echo on`` is sent. The limits are
in jigworks.yaml.
"""

import statistics

PRESSES = 20


def test_button_to_led(booted, jigworks, measure, attach):
    gpio = booted.gpio
    gpio.set("button", 0)
    booted.console.send(b"button_echo on\r\n")
    booted.console.expect("button_echo on", timeout="2s")
    samples = []
    for _ in range(PRESSES):
        for level in (1, 0):  # press, then release: the LED follows both
            pressed = gpio.set("button", level)
            samples.append(gpio.wait_edge("led", timeout="100ms") - pressed)
        jigworks.sleep(0.005)
    attach("button_to_led.csv", "seconds\n" + "".join(f"{s:.6f}\n" for s in samples))
    measure("button_to_led_p50", statistics.median(samples), "us")
    measure("button_to_led_max", max(samples), "us")
