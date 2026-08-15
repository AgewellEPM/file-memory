#!/usr/bin/env python3
"""
Compatibility entrypoint for File Memory.

The real implementation is split into focused modules:

- file_memory_config.py
- file_memory_storage.py
- file_memory_search.py
- file_memory_ai.py
- file_memory_ops.py
- file_memory_cli.py

This module re-exports the public and CLI surface so existing callers can
continue using ``python3 file_memory.py ...``.
"""

from __future__ import annotations

from file_memory_cli import build_parser, main, run_repl
from file_memory_config import *  # noqa: F401,F403
from file_memory_storage import *  # noqa: F401,F403
from file_memory_ai import *  # noqa: F401,F403
from file_memory_search import *  # noqa: F401,F403
from file_memory_ops import *  # noqa: F401,F403
from file_memory_cli import (
    cmd_ask,
    cmd_capture,
    cmd_index,
    cmd_mcp,
    cmd_organize,
    cmd_relate,
    cmd_relations,
    cmd_research,
    cmd_remember,
    cmd_search,
    cmd_show_db,
    cmd_ui,
    cmd_view,
    cmd_watch,
)


if __name__ == "__main__":
    main()
