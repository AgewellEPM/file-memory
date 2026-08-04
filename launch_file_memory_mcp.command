#!/usr/bin/env bash
# Absolute path: README instructs copying this launcher to ~/Desktop, so it
# must not depend on its own location.
cd /Users/lukekist/file_memory
exec /usr/bin/python3 file_memory_mcp.py "$@"
