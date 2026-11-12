#!/usr/bin/env python3
"""Hermetic tests for the project-scoped Kanban task backend."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path


PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

import file_memory_tasks as tasks  # noqa: E402


class ProjectTasksTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(prefix="fm_tasks_")
        root = Path(self.tempdir.name)
        self.alpha = root / "alpha"
        self.beta = root / "beta"
        self.alpha.mkdir()
        self.beta.mkdir()
        self.conn = sqlite3.connect(":memory:")
        tasks.ensure_tasks_schema(self.conn)

    def tearDown(self) -> None:
        self.conn.close()
        self.tempdir.cleanup()

    def create(self, title: str, **kwargs):
        return tasks.create_task(self.conn, self.alpha, title, **kwargs)

    def test_create_uses_canonical_project_path_and_validates_inputs(self) -> None:
        spelling = self.alpha / "nested" / ".."
        card = tasks.create_task(
            self.conn,
            spelling,
            "  Ship task board  ",
            labels=["client", " client ", "", "urgent"],
            due_at="2026-09-07",
            occurred_at="2026-09-01T09:00:00",
        )
        self.assertEqual(card["project_path"], str(self.alpha.resolve()))
        self.assertEqual(card["title"], "Ship task board")
        self.assertEqual(card["labels"], ["client", "urgent"])
        self.assertEqual(card["due_at"], "2026-09-07")
        self.assertEqual(card["lane"], "backlog")
        self.assertEqual(card["position"], 0)
        self.assertFalse(card["archived"])

        with self.assertRaises(ValueError):
            tasks.create_task(self.conn, " ", "No project")
        with self.assertRaises(ValueError):
            self.create("   ")
        with self.assertRaises(tasks.InvalidLaneError):
            self.create("Bad lane", lane="review")
        with self.assertRaises(ValueError):
            self.create("Bad labels", labels="client")

    def test_insert_and_reorder_have_stable_contiguous_positions(self) -> None:
        first = self.create("First")
        third = self.create("Third")
        second = self.create("Second", position=1)
        listed = tasks.list_tasks(self.conn, self.alpha, lane="backlog")
        self.assertEqual(
            [(item["id"], item["position"]) for item in listed],
            [(first["id"], 0), (second["id"], 1), (third["id"], 2)],
        )

        tasks.move_task(
            self.conn,
            self.alpha,
            third["id"],
            "backlog",
            position=0,
            occurred_at="2026-09-01T10:00:00",
        )
        listed = tasks.list_tasks(self.conn, self.alpha, lane="backlog")
        self.assertEqual(
            [(item["title"], item["position"]) for item in listed],
            [("Third", 0), ("First", 1), ("Second", 2)],
        )

    def test_move_compacts_source_and_orders_destination(self) -> None:
        a = self.create("A", lane="todo", occurred_at="2026-09-01T10:00:00")
        b = self.create("B", lane="todo", occurred_at="2026-09-01T10:00:00")
        c = self.create("C", lane="in_progress", occurred_at="2026-09-01T10:00:00")

        moved = tasks.move_task(
            self.conn,
            self.alpha,
            a["id"],
            "in_progress",
            position=0,
            occurred_at="2026-09-02T11:00:00",
        )
        self.assertEqual((moved["lane"], moved["position"]), ("in_progress", 0))
        self.assertEqual(
            [(item["title"], item["position"]) for item in tasks.list_tasks(
                self.conn, self.alpha, lane="todo"
            )],
            [("B", 0)],
        )
        self.assertEqual(
            [(item["title"], item["position"]) for item in tasks.list_tasks(
                self.conn, self.alpha, lane="in_progress"
            )],
            [("A", 0), ("C", 1)],
        )

        events = tasks.list_task_events(self.conn, self.alpha, task_id=a["id"])
        self.assertEqual([event["event_type"] for event in events], ["created", "moved"])
        self.assertEqual(events[-1]["from_lane"], "todo")
        self.assertEqual(events[-1]["to_lane"], "in_progress")

        # Omitting a position while already in the destination lane is a no-op.
        unchanged = tasks.move_task(self.conn, self.alpha, a["id"], "in_progress")
        self.assertEqual(unchanged["position"], 0)
        self.assertEqual(len(tasks.list_task_events(self.conn, self.alpha, task_id=a["id"])), 2)

    def test_update_records_changes_and_noop_does_not_add_an_event(self) -> None:
        card = self.create(
            "Draft",
            labels=["client"],
            occurred_at="2026-09-03T08:00:00",
        )
        updated = tasks.update_task(
            self.conn,
            self.alpha,
            card["id"],
            title="Ready",
            description="Send for approval",
            labels=["client", "billable"],
            due_at="2026-09-10T17:00:00",
            occurred_at="2026-09-03T09:00:00",
        )
        self.assertEqual(updated["title"], "Ready")
        self.assertEqual(updated["labels"], ["client", "billable"])
        self.assertEqual(updated["due_at"], "2026-09-10T17:00:00")

        events = tasks.list_task_events(self.conn, self.alpha, task_id=card["id"])
        self.assertEqual([event["event_type"] for event in events], ["created", "updated"])
        self.assertEqual(
            events[-1]["payload"]["changes"]["title"],
            {"before": "Draft", "after": "Ready"},
        )

        tasks.update_task(
            self.conn,
            self.alpha,
            card["id"],
            title="Ready",
            occurred_at="2026-09-03T10:00:00",
        )
        self.assertEqual(len(tasks.list_task_events(self.conn, self.alpha, task_id=card["id"])), 2)
        with self.assertRaises(ValueError):
            tasks.update_task(self.conn, self.alpha, card["id"], title=" ")

    def test_archive_and_delete_are_non_destructive_and_idempotent(self) -> None:
        first = self.create("First", lane="todo")
        second = self.create("Second", lane="todo")
        archived = tasks.archive_task(
            self.conn,
            self.alpha,
            first["id"],
            occurred_at="2026-09-04T12:00:00",
        )
        self.assertTrue(archived["archived"])
        self.assertEqual(archived["position"], -1)
        self.assertEqual([item["id"] for item in tasks.list_tasks(self.conn, self.alpha)], [second["id"]])
        self.assertEqual(tasks.get_task(self.conn, self.alpha, second["id"])["position"], 0)
        self.assertEqual(
            {item["id"] for item in tasks.list_tasks(
                self.conn, self.alpha, include_archived=True
            )},
            {first["id"], second["id"]},
        )
        with self.assertRaises(tasks.TaskNotFoundError):
            tasks.get_task(self.conn, self.alpha, first["id"], include_archived=False)

        count = len(tasks.list_task_events(self.conn, self.alpha, task_id=first["id"]))
        tasks.archive_task(self.conn, self.alpha, first["id"])
        self.assertEqual(len(tasks.list_task_events(self.conn, self.alpha, task_id=first["id"])), count)

        soft_deleted = tasks.delete_task(
            self.conn,
            self.alpha,
            second["id"],
            occurred_at="2026-09-04T13:00:00",
        )
        self.assertTrue(soft_deleted["archived"])
        rows = self.conn.execute("SELECT COUNT(*) FROM project_tasks").fetchone()[0]
        self.assertEqual(rows, 2, "delete_task must retain task rows")

    def test_selected_day_membership_comes_from_events(self) -> None:
        touched = self.create("Touched", occurred_at="2026-08-25T08:00:00")
        other_day = self.create("Other day", occurred_at="2026-08-27T08:00:00")
        tasks.update_task(
            self.conn,
            self.alpha,
            touched["id"],
            description="Work continued",
            occurred_at="2026-08-26T14:00:00",
        )
        beta = tasks.create_task(
            self.conn,
            self.beta,
            "Other project",
            occurred_at="2026-08-26T15:00:00",
        )

        on_25 = tasks.list_tasks(self.conn, self.alpha, day="2026-08-25")
        on_26 = tasks.list_tasks(self.conn, self.alpha, day="2026-08-26")
        self.assertEqual([item["id"] for item in on_25], [touched["id"]])
        self.assertEqual([item["id"] for item in on_26], [touched["id"]])
        self.assertNotIn(other_day["id"], [item["id"] for item in on_26])
        self.assertNotIn(beta["id"], [item["id"] for item in on_26])

        events = tasks.list_task_events(self.conn, self.alpha, day="2026-08-26")
        self.assertEqual([(event["task_id"], event["event_type"]) for event in events], [(touched["id"], "updated")])

        tasks.archive_task(
            self.conn,
            self.alpha,
            touched["id"],
            occurred_at="2026-08-28T09:00:00",
        )
        self.assertEqual(tasks.list_tasks(self.conn, self.alpha, day="2026-08-25"), [])
        archived_day = tasks.list_tasks(
            self.conn, self.alpha, day="2026-08-25", include_archived=True
        )
        self.assertEqual([item["id"] for item in archived_day], [touched["id"]])

    def test_project_isolation_applies_to_lookup_lists_moves_and_events(self) -> None:
        alpha = self.create("Alpha", occurred_at="2026-09-05T08:00:00")
        beta = tasks.create_task(
            self.conn,
            self.beta,
            "Beta",
            occurred_at="2026-09-05T09:00:00",
        )
        self.assertEqual([item["id"] for item in tasks.list_tasks(self.conn, self.alpha)], [alpha["id"]])
        self.assertEqual([item["id"] for item in tasks.list_tasks(self.conn, self.beta)], [beta["id"]])
        with self.assertRaises(tasks.TaskNotFoundError):
            tasks.get_task(self.conn, self.beta, alpha["id"])
        with self.assertRaises(tasks.TaskNotFoundError):
            tasks.move_task(self.conn, self.beta, alpha["id"], "done")
        self.assertEqual(tasks.list_task_events(self.conn, self.beta, task_id=alpha["id"]), [])

    def test_event_rows_reject_update_delete_and_replace(self) -> None:
        card = self.create("Immutable", occurred_at="2026-09-06T08:00:00")
        event = tasks.list_task_events(self.conn, self.alpha, task_id=card["id"])[0]

        with self.assertRaises(sqlite3.IntegrityError):
            with self.conn:
                self.conn.execute(
                    "UPDATE project_task_events SET event_type='updated' WHERE id=?",
                    (event["id"],),
                )
        with self.assertRaises(sqlite3.IntegrityError):
            with self.conn:
                self.conn.execute(
                    "DELETE FROM project_task_events WHERE id=?", (event["id"],)
                )
        with self.assertRaises(sqlite3.IntegrityError):
            with self.conn:
                self.conn.execute(
                    """
                    INSERT OR REPLACE INTO project_task_events(
                        event_uuid, task_id, project_path, event_type,
                        occurred_at, payload
                    ) VALUES(?,?,?,?,?,?)
                    """,
                    (
                        event["event_uuid"],
                        card["id"],
                        card["project_path"],
                        "created",
                        "2026-09-06T10:00:00",
                        "{}",
                    ),
                )
        self.assertEqual(len(tasks.list_task_events(self.conn, self.alpha)), 1)


if __name__ == "__main__":
    unittest.main()
