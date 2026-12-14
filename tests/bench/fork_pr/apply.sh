#!/bin/sh
# Apply the fork-PR kit to a checkout of the demo repo: see README.md.
exec python3 "$(dirname "$0")/apply.py" "$@"
