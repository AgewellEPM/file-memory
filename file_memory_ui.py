#!/usr/bin/env python3
"""
file_memory_ui.py

Native-feel desktop search UI for File Memory.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from tkinter import messagebox
from tkinter import ttk
import tkinter as tk
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from file_memory_config import SearchFilters
from file_memory_storage import ensure_db, search_entries, search_files


def open_in_finder(path: str) -> None:
    subprocess.run(["open", path], check=False)


class FileMemoryUI:
    def __init__(self) -> None:
        self.conn = ensure_db()
        self._is_busy = False

        self.root = tk.Tk()
        self.root.title("File Memory")
        self.root.geometry("1080x640")
        self.root.minsize(900, 520)

        self.query_var = tk.StringVar()
        self.limit_var = tk.IntVar(value=80)
        self.status_var = tk.StringVar(value="Ready")

        self._palette = self._build_palette()

        self._configure_window()
        self._configure_styles()
        self._build_ui()
        self._bind_shortcuts()

        self._run_search(initial=True)

    @staticmethod
    def _build_palette() -> dict[str, str]:
        return {
            "text": "#111827",
            "muted": "#6b7280",
            "accent": "#2563eb",
            "accent_active": "#1d4ed8",
            "accent_fg": "#ffffff",
            "bg": "#ffffff",
            "subtle": "#f3f4f6",
        }

    def _configure_window(self) -> None:
        self.root.configure(bg=self._palette["bg"])
        self.root.tk.call("tk", "scaling", 1.0)

    def _configure_styles(self) -> None:
        style = ttk.Style(self.root)
        preferred = ["aqua", "clam", "default"]
        for theme in preferred:
            if theme in style.theme_names():
                style.theme_use(theme)
                break

        style.configure(
            "TLabel",
            padding=(2, 2),
            foreground=self._palette["text"],
        )
        style.configure(
            "Title.TLabel",
            font=(self._platform_font(), 22, "bold"),
            foreground=self._palette["text"],
            padding=(0, 0, 0, 8),
        )
        style.configure(
            "Helper.TLabel",
            font=(self._platform_font(), 11),
            foreground=self._palette["muted"],
            padding=(0, 0, 0, 2),
        )
        style.configure(
            "Body.TLabel",
            font=(self._platform_font(), 12),
            foreground=self._palette["text"],
        )
        style.configure(
            "Status.TLabel",
            font=(self._platform_font(), 11),
            foreground=self._palette["muted"],
            background=self._palette["subtle"],
            padding=(12, 8),
        )

        style.configure(
            "Primary.TButton",
            font=(self._platform_font(), 11, "bold"),
            padding=(18, 10),
            relief="flat",
            foreground=self._palette["accent_fg"],
            background=self._palette["accent"],
        )
        style.map(
            "Primary.TButton",
            foreground=[("pressed", self._palette["accent_fg"]), ("active", self._palette["accent_fg"])],
            background=[("pressed", self._palette["accent_active"]), ("active", self._palette["accent_active"])],
        )

        style.configure(
            "Secondary.TButton",
            font=(self._platform_font(), 11),
            padding=(16, 10),
            relief="flat",
        )
        style.map(
            "Secondary.TButton",
            foreground=[("pressed", self._palette["accent"]), ("active", self._palette["accent"])],
            background=[("pressed", self._palette["subtle"]), ("active", self._palette["subtle"])],
        )

        style.configure(
            "TEntry",
            fieldbackground="#ffffff",
            padding=(10, 6),
            borderwidth=1,
        )

        style.configure(
            "Treeview",
            rowheight=28,
            font=(self._platform_font(), 11),
            foreground=self._palette["text"],
            fieldbackground="#ffffff",
            background="#ffffff",
        )
        style.configure(
            "Treeview.Heading",
            font=(self._platform_font(), 11, "bold"),
            foreground=self._palette["text"],
            padding=(7, 6),
        )
        style.map("Treeview", background=[("selected", self._palette["subtle"])])
        style.configure("Vertical.TScrollbar", arrowsize=12)

    @staticmethod
    def _platform_font() -> str:
        return "SF Pro Text" if sys.platform == "darwin" else "Segoe UI"

    def _build_ui(self) -> None:
        main = ttk.Frame(self.root, padding=(14, 14, 14, 10))
        main.pack(fill=tk.BOTH, expand=True)

        self._build_header(main)
        self._build_controls(main)
        self._build_results(main)
        self._build_footer(main)

    def _build_header(self, parent: ttk.Frame) -> None:
        header = ttk.Frame(parent)
        header.pack(fill=tk.X)

        left = ttk.Frame(header)
        left.pack(side=tk.LEFT, fill=tk.X, expand=True)
        ttk.Label(left, text="File Memory", style="Title.TLabel").pack(anchor="w")
        ttk.Label(
            left,
            text="Search your saved memory, indexed files, and metadata quickly.",
            style="Helper.TLabel",
        ).pack(anchor="w")

        status_pill = ttk.Label(header, textvariable=self.status_var, style="Status.TLabel")
        status_pill.pack(side=tk.RIGHT, padx=(8, 0), fill=tk.X)

    def _build_controls(self, parent: ttk.Frame) -> None:
        controls = ttk.Frame(parent)
        controls.pack(fill=tk.X, pady=(14, 10))

        query_group = ttk.Frame(controls)
        query_group.pack(side=tk.LEFT, fill=tk.X, expand=True)

        ttk.Label(query_group, text="Query", style="Body.TLabel").pack(anchor="w")

        entry_row = ttk.Frame(query_group)
        entry_row.pack(fill=tk.X, pady=(4, 8))

        self.search_entry = ttk.Entry(
            entry_row,
            textvariable=self.query_var,
            width=64,
        )
        self.search_entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.search_entry.bind("<Return>", self._on_search_submit)
        self.search_entry.bind("<Escape>", self._on_clear_query)

        clear_btn = ttk.Button(
            entry_row,
            text="Clear",
            style="Secondary.TButton",
            command=self._on_clear_query,
        )
        clear_btn.pack(side=tk.LEFT, padx=(8, 0))
        self.clear_button = clear_btn

        ttk.Label(controls, text="Limit", style="Body.TLabel").pack(anchor="w")
        limit_row = ttk.Frame(controls)
        limit_row.pack(fill=tk.X)

        self.limit_spin = ttk.Spinbox(limit_row, textvariable=self.limit_var, from_=1, to=200, width=6)
        self.limit_spin.pack(side=tk.LEFT)

        actions = ttk.Frame(limit_row)
        actions.pack(side=tk.LEFT, padx=(16, 0))

        self.search_button = ttk.Button(
            actions,
            text="Search",
            style="Primary.TButton",
            command=self._on_search_submit,
        )
        self.search_button.pack(side=tk.LEFT)

        self.search_all_button = ttk.Button(
            actions,
            text="Search Everything",
            style="Secondary.TButton",
            command=lambda: self._run_search(query=""),
        )
        self.search_all_button.pack(side=tk.LEFT, padx=(8, 0))

        self.refresh_button = ttk.Button(
            actions,
            text="Refresh",
            style="Secondary.TButton",
            command=self._on_refresh,
        )
        self.refresh_button.pack(side=tk.LEFT, padx=(8, 0))

        self.open_button = ttk.Button(
            actions,
            text="Open",
            style="Secondary.TButton",
            state="disabled",
            command=self._on_open_selected,
        )
        self.open_button.pack(side=tk.LEFT, padx=(8, 0))

        self.copy_button = ttk.Button(
            actions,
            text="Copy Path",
            style="Secondary.TButton",
            state="disabled",
            command=self._on_copy_path,
        )
        self.copy_button.pack(side=tk.LEFT, padx=(8, 0))

        self.reveal_button = ttk.Button(
            actions,
            text="Reveal",
            style="Secondary.TButton",
            state="disabled",
            command=self._on_reveal_selected,
        )
        self.reveal_button.pack(side=tk.LEFT, padx=(8, 0))

    def _build_results(self, parent: ttk.Frame) -> None:
        panel = ttk.Frame(parent)
        panel.pack(fill=tk.BOTH, expand=True)

        cols = (
            "Type",
            "Saved",
            "Path",
            "Summary",
            "Why",
            "Linked To",
            "Origin",
            "Importance",
            "Tags",
        )
        col_specs = {
            "Type": (76, tk.W),
            "Saved": (165, tk.W),
            "Path": (240, tk.W),
            "Summary": (340, tk.W),
            "Why": (230, tk.W),
            "Linked To": (150, tk.W),
            "Origin": (115, tk.W),
            "Importance": (95, tk.CENTER),
            "Tags": (140, tk.W),
        }

        results_outer = ttk.Frame(panel)
        results_outer.pack(fill=tk.BOTH, expand=True)

        self.results = ttk.Treeview(results_outer, columns=cols, show="headings", selectmode="browse")
        for key in cols:
            width, anchor = col_specs[key]
            self.results.heading(key, text=key)
            self.results.column(key, width=width, minwidth=60, anchor=anchor, stretch=key in {"Path", "Summary", "Why", "Linked To", "Tags"})

        vbar = ttk.Scrollbar(results_outer, orient=tk.VERTICAL, command=self.results.yview)
        hbar = ttk.Scrollbar(results_outer, orient=tk.HORIZONTAL, command=self.results.xview)
        self.results.configure(yscrollcommand=vbar.set, xscrollcommand=hbar.set)

        self.results.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        vbar.pack(side=tk.RIGHT, fill=tk.Y)
        hbar.pack(side=tk.BOTTOM, fill=tk.X)

        self.results.bind("<Double-1>", self._on_open_selected)
        self.results.bind("<<TreeviewSelect>>", self._on_selection_changed)

        self.empty_message = ttk.Label(
            panel,
            text="Search to load recent memory entries and indexed files.",
            style="Helper.TLabel",
        )
        self.empty_message.pack(side=tk.BOTTOM, anchor="w", pady=(6, 0))

    def _build_footer(self, parent: ttk.Frame) -> None:
        ttk.Separator(parent).pack(fill=tk.X, pady=(10, 8))

        footer = ttk.Frame(parent)
        footer.pack(fill=tk.X)

        tip = (
            "Tip: ⌘/Ctrl+A selects all query text, ⌘/Ctrl+K clears the query, "
            "double-click opens the selected row, and action buttons stay disabled "
            "until a row is selected."
        )
        ttk.Label(footer, text=tip, style="Helper.TLabel", wraplength=900).pack(anchor="w")

    def _bind_shortcuts(self) -> None:
        self.root.bind("<Command-a>", lambda _event: self._select_all_text())
        self.root.bind("<Control-a>", lambda _event: self._select_all_text())
        self.root.bind("<Command-k>", lambda _event: self._on_clear_query())
        self.root.bind("<Control-k>", lambda _event: self._on_clear_query())
        self.root.bind("<Command-Return>", lambda _event: self._on_search_submit())
        self.root.bind("<Control-Return>", lambda _event: self._on_search_submit())

    def _collect_rows(self) -> Sequence[Any] | None:
        selected = self.results.selection()
        if not selected:
            return None
        item = self.results.item(selected[0])
        values = item.get("values")
        if not values:
            return None
        return values

    @staticmethod
    def _coalesce(raw: Any, default: str = "") -> str:
        if raw is None:
            return default
        if isinstance(raw, int):
            return str(raw)
        return str(raw)

    def _limit_value(self) -> int:
        try:
            value = int(self.limit_var.get())
        except (TypeError, ValueError):
            return 80
        if value < 1:
            return 1
        if value > 200:
            return 200
        return value

    def _set_busy(self, busy: bool) -> None:
        self._is_busy = busy
        self.search_button.configure(state=("disabled" if busy else "normal"))
        self.search_all_button.configure(state=("disabled" if busy else "normal"))
        self.refresh_button.configure(state=("disabled" if busy else "normal"))
        self.clear_button.configure(state=("disabled" if busy else "normal"))
        self.limit_spin.configure(state=("disabled" if busy else "normal"))
        self.search_entry.configure(state=("disabled" if busy else "normal"))
        selected = bool(self.results.selection()) if hasattr(self, "results") else False
        self.open_button.configure(state=("disabled" if busy or not selected else "normal"))
        self.copy_button.configure(state=("disabled" if busy or not selected else "normal"))
        self.reveal_button.configure(state=("disabled" if busy or not selected else "normal"))

        if busy:
            self.root.config(cursor="watch")
        else:
            self.root.config(cursor="")

        self.root.update_idletasks()

    def _set_status(self, text: str, *, error: bool = False) -> None:
        self.status_var.set(text)
        color = "#b91c1c" if error else self._palette["muted"]
        style = ttk.Style(self.root)
        style.configure("Status.TLabel", foreground=color)

    def _on_selection_changed(self, _event: Any | None = None) -> None:
        has_selection = bool(self.results.selection()) and not self._is_busy
        new_state = "normal" if has_selection else "disabled"
        self.open_button.configure(state=new_state)
        self.copy_button.configure(state=new_state)
        self.reveal_button.configure(state=new_state)

    def _run_search(self, query: str | None = None, *, initial: bool = False) -> None:
        if self._is_busy and not initial:
            return
        self._set_busy(True)
        try:
            clean_query = (query if query is not None else self.query_var.get()).strip()
            self.query_var.set(clean_query)

            filters = SearchFilters(query=clean_query or None, limit=self._limit_value())

            entry_rows = search_entries(self.conn, filters)
            file_rows = search_files(self.conn, filters)

            self.results.delete(*self.results.get_children())
            entry_count = 0
            entry_paths = set()
            for row in entry_rows:
                path = row["file_path"]
                entry_paths.add(path)
                self.results.insert(
                    "",
                    tk.END,
                    values=(
                        "entry",
                        self._coalesce(row["saved_at"]),
                        self._coalesce(path),
                        self._coalesce(row["summary"]),
                        self._coalesce(row["why"]),
                        self._coalesce(row["linked_to"]),
                        self._coalesce(row["origin"]),
                        self._coalesce(row["importance"]),
                        self._coalesce(row["tags"]),
                    ),
                )
                entry_count += 1

            file_count = 0
            for row in file_rows:
                path = row["file_path"]
                if path in entry_paths:
                    continue
                self.results.insert(
                    "",
                    tk.END,
                    values=(
                        "file",
                        self._coalesce(row["last_seen_at"] or row["indexed_at"]),
                        self._coalesce(path),
                        "(not remembered)",
                        "",
                        "",
                        "",
                        "",
                        "",
                    ),
                )
                file_count += 1

            mode = '"' + clean_query + '" ' if clean_query else "all"
            if clean_query:
                message = f'Query {mode}→ {entry_count} memories, {file_count} indexed files'
            else:
                message = f'Showing all: {entry_count} memories, {file_count} indexed files'

            self._set_status(message)

            if entry_count + file_count:
                self.empty_message.pack_forget()
            else:
                self.empty_message.config(
                    text="No matches found. Try a broader query or Search Everything.",
                )
                self.empty_message.pack(side=tk.BOTTOM, anchor="w", pady=(6, 0))

            # Ensure the current selection state is reflected in button states.
            self._on_selection_changed()
        except Exception as exc:
            self._set_status(f"Search failed: {exc}", error=True)
            self.empty_message.config(text="Search failed. Check status and try again.")
            self.empty_message.pack(side=tk.BOTTOM, anchor="w", pady=(6, 0))
        finally:
            self._set_busy(False)

    def _on_search_submit(self, _event: Any | None = None) -> None:
        self._run_search()

    def _on_refresh(self) -> None:
        self._run_search()

    def _on_clear_query(self, _event: Any | None = None) -> None:
        self.query_var.set("")
        self.search_entry.focus_set()
        self._run_search(query="", initial=True)

    def _on_open_selected(self, _event: Any | None = None) -> None:
        rows = self._collect_rows()
        if not rows:
            return
        path = self._coalesce(rows[2])
        if not path:
            self._set_status("No file path in selected row.")
            return

        if os.path.exists(path):
            open_in_finder(path)
            self._set_status(f"Opened {path}")
        else:
            messagebox.showerror("Path not found", f"The file path is no longer present:\n{path}")
            self._set_status("Unable to open: path no longer exists.", error=True)

    def _on_reveal_selected(self) -> None:
        rows = self._collect_rows()
        if not rows:
            return
        path = self._coalesce(rows[2])
        if not path:
            return
        directory = Path(path).parent
        if not directory.exists():
            self._set_status("Cannot reveal path: folder missing", error=True)
            return
        subprocess.run(["open", "-R", path], check=False)

    def _on_copy_path(self) -> None:
        rows = self._collect_rows()
        if not rows:
            return
        path = self._coalesce(rows[2])
        if not path:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(path)
        self.root.update()
        self._set_status(f"Copied: {path}")

    def _select_all_text(self, _event: Any | None = None) -> str:
        self.search_entry.selection_range(0, tk.END)
        return "break"

    def run(self) -> None:
        self.root.mainloop()


def main() -> None:
    FileMemoryUI().run()


if __name__ == "__main__":
    main()
