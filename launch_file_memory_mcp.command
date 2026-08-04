#!/usr/bin/env bash
# Runs in place from any checkout; falls back to the canonical install dir
# when copied elsewhere (README's copy-to-Desktop flow loses the origin dir).
here="$(cd "$(dirname "$0")" && pwd)"
if [ ! -f "$here/file_memory_mcp.py" ]; then
  here="/Users/lukekist/file_memory"
fi
cd "$here"
exec /usr/bin/python3 file_memory_mcp.py "$@"
