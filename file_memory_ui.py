#!/usr/bin/env python3
"""
file_memory_ui.py

Simple header-based GUI for file_memory search.

This is intentionally lightweight:
- one header with a "Search Everything" button
- one text query field
- tabular results for saved memory entries and indexed files
"""

from __future__ import annotations

import os
import sys
import subprocess
import tkinter as tk
from tkinter import ttk
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from file_memory_config import SearchFilters
from file_memory_storage import ensure_db, search_entries, search_files


def open_in_finder(path: str) -> None:
    subprocess.run(["open", path], check=False)


class FileMemoryUI:
    NEON_BG = "#0a0a12"
    NEON_PANEL = "#101020"
    NEON_CYAN = "#00c8ff"
    NEON_PINK = "#ff2da0"
    NEON_TEXT = "#e6e8f5"

    def __init__(self) -> None:
        self.conn = ensure_db()
        self.root = tk.Tk()
        self.root.title("File Memory Search")
        self.root.geometry("980x560")
        self.root.configure(bg=self.NEON_BG)

        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(
            "Treeview",
            background=self.NEON_PANEL,
            fieldbackground=self.NEON_PANEL,
            foreground=self.NEON_TEXT,
            bordercolor=self.NEON_BG,
        )
        style.configure(
            "Treeview.Heading",
            background="#170a2e",
            foreground=self.NEON_CYAN,
            bordercolor=self.NEON_BG,
        )
        style.map("Treeview", background=[("selected", self.NEON_PINK)])

        self.query_var = tk.StringVar()
        self.limit_var = tk.IntVar(value=40)
        self.status_var = tk.StringVar(value="Ready.")

        self._build_ui()
        self.do_search("")

    def _build_ui(self) -> None:
        header = tk.Frame(self.root, bg=self.NEON_BG, pady=8, padx=10)
        header.pack(fill=tk.X)

        tk.Label(
            header, text="File Memory", font=("SF Pro Text", 16, "bold"),
            bg=self.NEON_BG, fg=self.NEON_CYAN,
        ).pack(side=tk.LEFT, padx=(0, 10))

        tk.Label(header, text="Search", bg=self.NEON_BG, fg=self.NEON_TEXT).pack(side=tk.LEFT, padx=(10, 4))
        search_entry = tk.Entry(
            header, textvariable=self.query_var, width=52,
            bg=self.NEON_PANEL, fg=self.NEON_TEXT,
            insertbackground=self.NEON_PINK, highlightthickness=1,
            highlightbackground=self.NEON_CYAN, highlightcolor=self.NEON_PINK, relief=tk.FLAT,
        )
        search_entry.pack(side=tk.LEFT)
        search_entry.bind("<Return>", lambda _event: self.do_search(self.query_var.get().strip()))

        tk.Button(
            header, text="Search", highlightbackground=self.NEON_BG,
            command=lambda: self.do_search(self.query_var.get().strip()),
        ).pack(side=tk.LEFT, padx=6)
        tk.Button(
            header,
            text="Search Everything",
            bg=self.NEON_PINK,
            fg="white",
            highlightbackground=self.NEON_BG,
            command=lambda: self.do_search(""),
        ).pack(side=tk.LEFT, padx=(0, 6))

        tk.Label(header, text="Limit", bg=self.NEON_BG, fg=self.NEON_TEXT).pack(side=tk.LEFT, padx=(8, 4))
        tk.Spinbox(
            header, textvariable=self.limit_var, from_=1, to=200, width=5,
            bg=self.NEON_PANEL, fg=self.NEON_TEXT, highlightthickness=0, relief=tk.FLAT,
        ).pack(side=tk.LEFT)

        self.status = tk.Label(
            self.root, textvariable=self.status_var, anchor=tk.W, padx=8, pady=4,
            bg=self.NEON_BG, fg=self.NEON_CYAN,
        )
        self.status.pack(fill=tk.X)

        container = tk.Frame(self.root, bg=self.NEON_BG)
        container.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))

        cols = ("Type", "Saved", "Path", "Summary", "Why", "Linked To", "Origin", "Importance", "Tags")
        self.results = ttk.Treeview(container, columns=cols, show="headings", selectmode="browse")
        for col in cols:
            width = 72 if col == "Type" else 95 if col in {"Saved", "Importance"} else 200
            self.results.heading(col, text=col)
            self.results.column(col, width=width, stretch=True)

        vsb = tk.Scrollbar(container, orient=tk.VERTICAL, command=self.results.yview)
        self.results.configure(yscrollcommand=vsb.set)
        self.results.bind("<Double-1>", self.on_open_selected)
        self.results.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vsb.pack(side=tk.RIGHT, fill=tk.Y)

        hint = tk.Label(
            self.root,
            text="Tip: double-click a row to open the file in Finder.",
            anchor=tk.W,
            padx=10,
            pady=4,
            bg=self.NEON_BG,
            fg="#9aa3bd",
        )
        hint.pack(fill=tk.X)

    def do_search(self, query: str) -> None:
        limit = max(1, min(200, int(self.limit_var.get() or 40)))
        filters = SearchFilters(query=query, limit=limit)

        entry_rows = search_entries(self.conn, filters)
        file_rows = search_files(self.conn, filters)

        self.results.delete(*self.results.get_children())

        entry_count = 0
        for row in entry_rows:
            entry_count += 1
            self.results.insert(
                "",
                tk.END,
                values=(
                    "entry",
                    row["saved_at"],
                    row["file_path"],
                    row["summary"] or "",
                    row["why"] or "",
                    row["linked_to"] or "",
                    row["origin"] or "",
                    row["importance"] or "",
                    row["tags"] or "",
                ),
            )

        file_count = 0
        entry_paths = {row["file_path"] for row in entry_rows}
        for row in file_rows:
            if row["file_path"] in entry_paths:
                continue
            file_count += 1
            self.results.insert(
                "",
                tk.END,
                values=(
                    "file",
                    row["last_seen_at"] or row["indexed_at"],
                    row["file_path"],
                    "(not remembered)",
                    "",
                    "",
                    "",
                    "",
                    "",
                ),
            )

        label = f"Found {entry_count} memory entries and {file_count} indexed files"
        if query:
            label = f'Query "{query}" -> ' + label
        self.status_var.set(label)

    def on_open_selected(self, event: Any) -> None:
        selected = self.results.selection()
        if not selected:
            return
        item = self.results.item(selected[0])
        values = item.get("values") or []
        if not values or len(values) < 3:
            return
        path = values[2]
        if os.path.exists(path):
            open_in_finder(path)

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    FileMemoryUI().run()


if __name__ == "__main__":
    main()
