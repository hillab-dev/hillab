"""A toy simulator: its "firmware" is a text file of ``command=answer`` lines. It prints what a
board's UART would, and reads commands from standard input."""

import sys
from pathlib import Path

firmware = dict(
    line.split("=", 1) for line in Path(sys.argv[1]).read_text(encoding="utf-8").splitlines()
)
print(firmware["boot"], flush=True)
for line in sys.stdin:
    command = line.strip()
    if command == "crash":
        sys.exit(1)
    print(firmware.get(command, f"unknown command: {command}"), flush=True)
