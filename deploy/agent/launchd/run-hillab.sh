#!/bin/sh
# Runs `hillab $HILLAB_ARGS` with the settings in the environment file given as $1 (see
# deploy/agent/hillab.env.example), for launchd: it doesn't read your shell profile.
set -eu
env_file="${1:?usage: run-hillab.sh <environment file>}"
export PATH="$HOME/.local/bin:/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin"
while IFS= read -r line || [ -n "$line" ]; do
  case "$line" in '' | '#'*) continue ;; esac
  export "${line%%=*}=${line#*=}"
done <"$env_file"
# HILLAB_ARGS is split into words on purpose
# shellcheck disable=SC2086
exec hillab $HILLAB_ARGS
