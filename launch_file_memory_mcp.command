#!/usr/bin/env bash
# Runs in place from any checkout. For a double-click copy on the Desktop,
# generate one with the project path baked in:
#   python3 file_memory.py launcher --dest ~/Desktop
cd "$(dirname "$0")"
exec /usr/bin/python3 file_memory_mcp.py "$@"
