#!/bin/sh
set -eu
case "${OCEAN_AGENT:-}" in
  codex|claude|opencode) ;;
  *) echo 'Unknown agent image' >&2; exit 64 ;;
esac
mkdir -p "$HOME" "$XDG_CONFIG_HOME" "$XDG_DATA_HOME" "$XDG_CACHE_HOME" "$XDG_STATE_HOME"
exec "/usr/local/bin/$OCEAN_AGENT" "$@"
