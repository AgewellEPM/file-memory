#!/usr/bin/env python3
from __future__ import annotations

import json
import plistlib
import sys
from pathlib import Path
from unittest import mock

PROJECT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_DIR))

from _helpers import BaseDirTestCase  # noqa: E402
import file_memory_video as video  # noqa: E402
# mock.patch targets must name the module whose globals resolve the patched
# name at call time.  The facade only re-exports, so patching it would never
# reach a caller that lives in one of the split modules.
import file_memory_video_discovery as video_discovery  # noqa: E402
import file_memory_video_processor as video_processor  # noqa: E402
import file_memory_video_synthesis as video_synthesis  # noqa: E402
import file_memory_video_vision as video_vision  # noqa: E402
from file_memory_activity import record_event  # noqa: E402
from file_memory_storage import ensure_db  # noqa: E402


class TestVideoArchive(BaseDirTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.root = self.tmp / "PRO-G40" / "TinkyStream Archive"
        self.day = self.root / "2026-09-03"
        self.day.mkdir(parents=True)
        self.video_id = "2026-09-03_02-20-45_to_2026-09-03_02-25-45_full_deadbeef"
        self.mp4 = self.day / f"{self.video_id}.mp4"
        self.mp4.write_bytes(b"synthetic mp4 fixture")
        self.manifest = self.day / f"{self.video_id}.json"
        self.manifest.write_text(json.dumps({
            "schemaVersion": 1,
            "kind": "tinkystream-five-minute-archive",
            "stream": "full",
            "videoFile": self.mp4.name,
            "startedAt": "2026-09-03T06:20:45Z",
            "finalizedAt": "2026-09-03T06:25:47Z",
            "nominalDurationSeconds": 300,
            "frameCount": 300,
            "fps": 1,
            "codec": "h264",
        }))
        self.conn = ensure_db()
        video.ensure_video_schema(self.conn)

    def tearDown(self) -> None:
        self.conn.close()
        super().tearDown()

    def test_scan_is_finalized_only_and_idempotent(self) -> None:
        backup = self.root / "Internal Migration Backup 2026-09-03 02-41" / "2026-09-03"
        backup.mkdir(parents=True)
        (backup / "duplicate.json").write_text(self.manifest.read_text())
        (self.day / ".still-recording.inprogress.mp4").write_bytes(b"partial")
        (self.day / f"{self.video_id}.analysis.json").write_text("not a recorder manifest")

        first = video.discover_archives(self.conn, self.root)
        second = video.discover_archives(self.conn, self.root)

        self.assertEqual(first["discovered"], 1)
        self.assertEqual(second["discovered"], 0)
        self.assertEqual(second["known"], 1)
        self.assertEqual(second["errors"], [])
        rows = video.list_archives(self.conn)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["frame_count"], 300)
        self.assertEqual(rows[0]["status"], "discovered")

    def test_scan_retries_interrupted_external_volume_enumeration(self) -> None:
        real_candidates = video._manifest_candidates
        attempts = 0

        def interrupted_once(root: Path):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise InterruptedError(4, "Interrupted system call")
            return real_candidates(root)

        with mock.patch.object(
            video_discovery, "_manifest_candidates", side_effect=interrupted_once
        ):
            result = video.discover_archives(self.conn, self.root)

        self.assertTrue(result["ok"])
        self.assertEqual(result["discovered"], 1)
        self.assertEqual(attempts, 2)

    def test_manifest_rejects_path_escape_and_non_full_stream(self) -> None:
        payload = json.loads(self.manifest.read_text())
        payload["videoFile"] = "../outside.mp4"
        self.manifest.write_text(json.dumps(payload))
        result = video.discover_archives(self.conn, self.root)
        self.assertEqual(result["discovered"], 0)
        self.assertIn("unsafe archive video filename", result["errors"][0])

        payload["videoFile"] = self.mp4.name
        payload["stream"] = "see-through"
        self.manifest.write_text(json.dumps(payload))
        result = video.discover_archives(self.conn, self.root)
        self.assertEqual(result["discovered"], 0)
        self.assertIn("only the finalized full stream", result["errors"][0])

    def test_behavior_profile_reports_material_capture_gaps(self) -> None:
        video.discover_archives(self.conn, self.root)
        second_id = "2026-09-03_02-35-00_to_2026-09-03_02-40-00_full_gaptest"
        second_mp4 = self.day / f"{second_id}.mp4"
        second_mp4.write_bytes(b"second synthetic mp4 fixture")
        payload = json.loads(self.manifest.read_text())
        payload.update({
            "videoFile": second_mp4.name,
            "startedAt": "2026-09-03T06:35:00Z",
            "finalizedAt": "2026-09-03T06:40:00Z",
            "sourceFrameFirst": 301,
            "sourceFrameLast": 600,
        })
        (self.day / f"{second_id}.json").write_text(json.dumps(payload))
        third_id = "2026-09-03_02-39-55_to_2026-09-03_02-44-55_full_overlap"
        third_mp4 = self.day / f"{third_id}.mp4"
        third_mp4.write_bytes(b"third synthetic mp4 fixture")
        overlap_payload = dict(payload)
        overlap_payload.update({
            "videoFile": third_mp4.name,
            "startedAt": "2026-09-03T06:39:55Z",
            "finalizedAt": "2026-09-03T06:44:55Z",
            "sourceFrameFirst": 601,
            "sourceFrameLast": 900,
        })
        (self.day / f"{third_id}.json").write_text(json.dumps(overlap_payload))
        video.discover_archives(self.conn, self.root)

        profile = video.build_behavior_profile(self.conn)

        coverage = profile["capture_coverage"]
        self.assertEqual(coverage["finalized_videos"], 3)
        self.assertEqual(profile["capture_coverage"]["gap_count"], 1)
        self.assertGreater(profile["capture_coverage"]["gap_minutes"], 9.0)
        self.assertAlmostEqual(
            coverage["coverage_ratio"],
            895.0 / 1450.0,
            places=4,
        )
        self.assertLess(coverage["covered_minutes"], coverage["archived_minutes"])
        self.assertEqual(profile["evidence"]["capture_gap_count"], 1)
        self.assertIn(
            "No finalized full-stream archive",
            profile["capture_coverage"]["gaps"][0]["reason"],
        )
        knowledge_map = video.render_behavior_profile(profile)
        self.assertIn("## Observed application transitions", knowledge_map)
        self.assertIn("## Reviewable workflow candidates", knowledge_map)
        self.assertIn("## Recent connected evidence", knowledge_map)
        self.assertIn("## Execution boundary", knowledge_map)

    def test_secret_redaction_is_recursive(self) -> None:
        value = {
            "caption": "access code: ZBVJ-AXS5-B7WM",
            "nested": [
                "API_KEY=sk-test_abcdefghijklmnop",
                "recovery phrase: alpha bravo charlie delta echo foxtrot golf hotel india juliet kilo lima",
                "-----BEGIN PRIVATE KEY-----\nnot-real-key-material\n-----END PRIVATE KEY-----",
                "ordinary filename.txt",
            ],
            "observation": {
                "factual_description": "A short access code is visible beside the Programs window.",
                "visible_text": ["7-Zip", "938e", "Accessories"],
                "apps": ["MS-DOS Prompt"],
            },
        }
        redacted = video.redact_secrets(value)
        encoded = json.dumps(redacted)
        self.assertNotIn("ZBVJ", encoded)
        self.assertNotIn("abcdefghijklmnop", encoded)
        self.assertNotIn("alpha bravo charlie", encoded)
        self.assertNotIn("not-real-key-material", encoded)
        self.assertNotIn("938e", encoded)
        self.assertIn("[REDACTED SECRET]", encoded)
        self.assertIn("ordinary filename.txt", encoded)
        self.assertIn("7-Zip", encoded)

    def test_app_ocr_aliases_do_not_create_false_graph_labels(self) -> None:
        self.assertEqual(video._normalize_app_label("Lisket"), "List")
        self.assertEqual(video._normalize_app_list(["Lisket", "List.app"]), ["List"])
        self.assertEqual(
            video._normalize_app_mentions("Terminal and Lisket activity"),
            "Terminal and List activity",
        )
        self.assertEqual(
            video._neutralize_actor_claim("The user navigates to Finder."),
            "An unconfirmed actor navigates to Finder.",
        )
        self.assertEqual(
            video._neutralize_actor_claim("The user navigates through Lisket."),
            "An unconfirmed actor navigates through List.",
        )
        self.assertEqual(
            video._neutralize_actor_claim(
                "A dialog is acknowledged by user interaction. "
                "No user actions are otherwise visible. The user's intent is unclear."
            ),
            "A dialog is acknowledged by unattributed interaction. "
            "No attributable actions are otherwise visible. "
            "An unconfirmed actor's intent is unclear.",
        )
        self.assertEqual(
            video._neutralize_actor_claim("The user interface remains visible."),
            "The user interface remains visible.",
        )

    def test_activity_join_compresses_snapshots_and_ignores_recorder_files(self) -> None:
        video.discover_archives(self.conn, self.root)
        for index in range(2):
            record_event(
                self.conn, "snapshot", event_uuid=f"snap-{index}",
                occurred_at=f"2026-09-03T02:21:{index * 5:02d}", app="Terminal",
                window_title="Project shell", commit=False,
            )
        record_event(
            self.conn, "file_changed", event_uuid="archive-self-write",
            occurred_at="2026-09-03T02:21:12", doc_path=str(self.mp4), commit=False,
        )
        source = self.tmp / "work" / "draft.py"
        source.parent.mkdir()
        source.write_text("draft")
        record_event(
            self.conn, "file_changed", event_uuid="real-file-write",
            occurred_at="2026-09-03T02:21:15", doc_path=str(source), commit=True,
        )
        archive = self.conn.execute(
            "SELECT * FROM video_archives WHERE id=?", (self.video_id,)
        ).fetchone()

        evidence = video.activity_evidence(self.conn, archive)

        self.assertEqual([row["event_type"] for row in evidence], ["snapshot", "file_changed"])
        self.assertIn("Terminal", evidence[0]["factual_description"])
        self.assertIn("draft.py", evidence[1]["factual_description"])
        self.assertNotIn(str(self.mp4), json.dumps(evidence))

    def test_deterministic_synthesis_is_complete_and_legacy_partial_is_repaired(self) -> None:
        video.discover_archives(self.conn, self.root)

        def fake_minute(_path, _work, minute, _model):
            return {
                "minute": minute + 1,
                "observations": [{
                    "offset_seconds": float(minute * 60 + sample * 10),
                    "factual_description": "A local test workspace is visible.",
                    "visible_text": [], "apps": ["Terminal"], "confidence": 0.8,
                } for sample in range(6)],
                "transitions": [], "minute_summary": "A test workspace remained visible.",
                "possible_intent": None, "uncertainties": [], "contact_sheet": None,
            }

        def fallback(minutes, activity, archive, _model):
            return video._fallback_analysis(minutes, activity, archive), False

        with mock.patch.object(video_processor, "analyze_minute", side_effect=fake_minute), \
                mock.patch.object(video_processor, "synthesize_analysis", side_effect=fallback), \
                mock.patch.object(video_processor, "ingest_spool", return_value={}):
            result = video.process_archive(
                self.conn, self.video_id, model="test-local-vision"
            )

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "complete")
        self.assertEqual(result["errors"], [])
        self.assertIn("deterministic transcript fallback", result["warnings"][0])
        row = self.conn.execute(
            "SELECT status, error FROM video_archives WHERE id=?", (self.video_id,)
        ).fetchone()
        self.assertEqual((row["status"], row["error"]), ("complete", None))

        warning = (
            "final local synthesis returned invalid JSON; deterministic transcript fallback used"
        )
        self.conn.execute(
            "UPDATE video_archives SET status='partial', error=? WHERE id=?",
            (warning, self.video_id),
        )
        self.conn.commit()
        repaired = video.finalize_durable_synthesis_fallbacks(self.conn)
        self.assertEqual(repaired["finalized"], [self.video_id])
        row = self.conn.execute(
            "SELECT status, error FROM video_archives WHERE id=?", (self.video_id,)
        ).fetchone()
        self.assertEqual((row["status"], row["error"]), ("complete", None))

    def test_process_writes_sidecars_search_entry_timeline_and_graph(self) -> None:
        video.discover_archives(self.conn, self.root)

        def fake_minute(_path, _work, minute, _model):
            return {
                "minute": minute + 1,
                "observations": [{
                    "offset_seconds": float(minute * 60 + sample * 10),
                    "factual_description": "Terminal and a test window remained visible.",
                    "visible_text": ["test output"], "apps": ["Terminal"],
                    "confidence": 0.9,
                } for sample in range(6)],
                "transitions": [],
                "minute_summary": "The screen remained on the test workspace.",
                "possible_intent": None, "uncertainties": [], "contact_sheet": None,
            }

        analysis = {
            "title": "Testing a local workspace",
            "summary": "Terminal remained visible during the archived interval.",
            "detailed_description": "Across five sampled minutes, the same test workspace remained visible.",
            "overall_goal": {"value": "Verify local behavior", "inferred": True,
                             "evidence": ["visual samples"], "confidence": 0.6},
            "action_chain": [{
                "start_offset_seconds": 0, "end_offset_seconds": 300,
                "action": "Kept the test workspace visible", "intent": None, "outcome": None,
                "evidence": ["visual samples +0s through +240s"],
                "confidence": 0.9, "inferred": False,
            }],
            "apps": ["Terminal"], "projects": ["LIST"], "files": ["README.md"],
            "topics": ["local testing"],
            "recurring_patterns": [{
                "label": "Keeps a terminal visible while testing",
                "description": "Terminal persists across the segment.",
                "evidence": ["five visual samples"], "confidence": 0.7,
            }],
            "open_loops": ["Confirm the next run"], "uncertainties": [],
        }
        with mock.patch.object(video_processor, "analyze_minute", side_effect=fake_minute), \
             mock.patch.object(
                 video_processor, "synthesize_analysis", return_value=(analysis, True)
             ), \
             mock.patch.object(video_processor, "ingest_spool", return_value={}):
            result = video.process_archive(self.conn, self.video_id, model="test-local-vision")

        self.assertTrue(result["ok"])
        self.assertEqual(result["status"], "complete")
        transcript = self.mp4.with_suffix(".transcript.md")
        analysis_path = self.mp4.with_suffix(".analysis.json")
        self.assertTrue(transcript.is_file())
        self.assertTrue(analysis_path.is_file())
        self.assertIn("Connected action chain", transcript.read_text())
        self.assertEqual(json.loads(analysis_path.read_text())["provider"], "local")

        detail = video.show_archive(self.conn, self.video_id)
        self.assertEqual(len(detail["observations"]), 30)
        self.assertEqual(len(detail["action_chain"]), 1)
        self.assertEqual(len(detail["patterns"]), 1)
        self.assertTrue(detail["transcript"])
        self.assertIsNotNone(detail["action_chain"][0]["graph_node_id"])
        self.assertIsNotNone(detail["patterns"][0]["graph_node_id"])
        entry = self.conn.execute(
            "SELECT * FROM entries WHERE file_path=? AND tags LIKE '%tinkystream-video%'",
            (str(self.mp4.resolve()),),
        ).fetchone()
        self.assertIsNotNone(entry)
        self.assertIn("Connected action chain", entry["notes"])
        self.assertIn("Behavioral patterns", entry["notes"])
        relations = {
            row["relation"] for row in self.conn.execute(
                "SELECT relation FROM memory_relations WHERE status='active'"
            ).fetchall()
        }
        self.assertTrue({"opened_with", "belongs_to", "has_topic", "evidence_for", "supports"}
                        .issubset(relations))
        node_types = {
            row["node_type"] for row in self.conn.execute(
                "SELECT node_type FROM memory_nodes WHERE status='active'"
            ).fetchall()
        }
        self.assertTrue({"file_reference", "goal", "open_loop", "behavior_pattern"}
                        .issubset(node_types))

        # A retry/re-enrichment reuses all five already-valid visual minutes;
        # it must not spend another five vision calls on unchanged evidence.
        replacement_analysis = dict(analysis, apps=["Finder"])
        with mock.patch.object(video_processor, "analyze_minute") as analyze_again, \
             mock.patch.object(
                 video_processor, "synthesize_analysis",
                 return_value=(replacement_analysis, True),
             ), \
             mock.patch.object(video_processor, "ingest_spool", return_value={}):
            retried = video.process_archive(self.conn, self.video_id, model="test-local-vision")
        self.assertTrue(retried["ok"])
        analyze_again.assert_not_called()
        active_app_labels = [
            row["label"] for row in self.conn.execute(
                """
                SELECT n.label
                FROM video_archives v
                JOIN memory_relations r ON r.from_node=v.claim_node_id
                JOIN memory_nodes n ON n.id=r.to_node
                WHERE v.id=? AND r.status='active' AND r.relation='opened_with'
                ORDER BY n.label
                """,
                (self.video_id,),
            ).fetchall()
        ]
        self.assertEqual(active_app_labels, ["Finder"])

        # A legacy sidecar/index containing a short context-labelled code is
        # scrubbed in place without touching or re-decoding the archived MP4.
        payload = json.loads(analysis_path.read_text())
        payload["schema_version"] = 1
        payload["visual_minutes"][0]["observations"][0].update({
            "factual_description": "A short access code is visible.",
            "visible_text": ["7-Zip", "938e"],
            "apps": ["Lisket"],
        })
        payload["analysis"]["title"] = "Terminal and Lisket activity"
        payload["analysis"]["apps"] = ["Terminal", "Lisket"]
        payload["analysis"]["summary"] = "The user navigates between Lisket windows."
        payload["visual_minutes"][0]["minute_summary"] = (
            "The user reviews the active window."
        )
        payload["visual_minutes"][0]["observations"][1]["factual_description"] = (
            "User clicks the List tab."
        )
        payload["visual_minutes"][0]["observations"][2]["factual_description"] = (
            "An unconfirmed actor selects the Videos view."
        )
        payload["visual_minutes"][0]["transitions"] = [{
            "from_offset_seconds": 0,
            "to_offset_seconds": 10,
            "visible_change": "The user changes tabs.",
            "inferred_action": "User navigation",
            "evidence": "User click inferred from two frames",
            "confidence": 0.4,
        }]
        analysis_path.write_text(json.dumps(payload))
        transcript.write_text("A short access code is visible: 938e\n")
        original_video = self.mp4.read_bytes()
        self.conn.execute(
            """
            UPDATE video_archives SET privacy_version=0 WHERE id=?
            """, (self.video_id,),
        )
        self.conn.execute(
            """
            UPDATE video_observations
            SET factual_description='A short access code is visible.',
                visible_text='[\"7-Zip\", \"938e\"]'
            WHERE video_id=? AND source='vision' AND sequence=0
            """, (self.video_id,),
        )
        self.conn.commit()

        repaired = video.repair_privacy_artifacts(self.conn)

        self.assertEqual(repaired["repaired"], [self.video_id])
        self.assertNotIn("938e", transcript.read_text())
        repaired_payload = json.loads(analysis_path.read_text())
        self.assertEqual(repaired_payload["schema_version"], video.VIDEO_SCHEMA_VERSION)
        self.assertNotIn("938e", json.dumps(repaired_payload))
        self.assertEqual(repaired_payload["analysis"]["apps"], ["Terminal", "List"])
        self.assertEqual(repaired_payload["analysis"]["title"], "Terminal and List activity")
        self.assertEqual(
            repaired_payload["analysis"]["summary"],
            "An unconfirmed actor navigates between List windows.",
        )
        self.assertFalse(
            repaired_payload["analysis"]["actor_attribution"]["user_action_supported"]
        )
        first_minute = repaired_payload["visual_minutes"][0]
        self.assertEqual(
            first_minute["minute_summary"],
            "An unconfirmed actor reviews the active window.",
        )
        self.assertEqual(
            first_minute["observations"][1]["factual_description"],
            "An unconfirmed actor clicks the List tab.",
        )
        self.assertTrue(first_minute["observations"][1]["inferred"])
        self.assertTrue(first_minute["observations"][2]["inferred"])
        self.assertEqual(
            first_minute["transitions"][0]["inferred_action"],
            "Unattributed navigation",
        )
        self.assertEqual(
            repaired_payload["visual_minutes"][0]["observations"][0]["apps"], ["List"]
        )
        visible_text = self.conn.execute(
            """
            SELECT visible_text FROM video_observations
            WHERE video_id=? AND source='vision' AND sequence=0
            """, (self.video_id,),
        ).fetchone()["visible_text"]
        self.assertNotIn("938e", visible_text)
        inferred = self.conn.execute(
            """
            SELECT inferred FROM video_observations
            WHERE video_id=? AND source='vision' AND sequence=1
            """, (self.video_id,),
        ).fetchone()["inferred"]
        self.assertEqual(inferred, 1)
        self.assertEqual(self.mp4.read_bytes(), original_video)
        privacy_version = self.conn.execute(
            "SELECT privacy_version FROM video_archives WHERE id=?", (self.video_id,)
        ).fetchone()["privacy_version"]
        self.assertEqual(privacy_version, video.VIDEO_SCHEMA_VERSION)

        # The next segment's first action continues the preceding segment's
        # final action, yielding one connected action chain across MP4 files.
        second_id = "2026-09-03_02-25-48_to_2026-09-03_02-30-48_full_feedface"
        second_mp4 = self.day / f"{second_id}.mp4"
        second_mp4.write_bytes(b"second synthetic mp4 fixture")
        second_manifest = self.day / f"{second_id}.json"
        second_payload = json.loads(self.manifest.read_text())
        second_payload.update({
            "videoFile": second_mp4.name,
            "startedAt": "2026-09-03T06:25:48Z",
            "finalizedAt": "2026-09-03T06:30:48Z",
        })
        second_manifest.write_text(json.dumps(second_payload))
        video.discover_archives(self.conn, self.root)
        with mock.patch.object(video_processor, "analyze_minute", side_effect=fake_minute), \
             mock.patch.object(
                 video_processor, "synthesize_analysis", return_value=(analysis, True)
             ), \
             mock.patch.object(video_processor, "ingest_spool", return_value={}):
            second_result = video.process_archive(
                self.conn, second_id, model="test-local-vision"
            )
        self.assertTrue(second_result["ok"])
        first_action = self.conn.execute(
            """
            SELECT graph_node_id FROM video_action_chains
            WHERE video_id=? ORDER BY sequence DESC LIMIT 1
            """, (self.video_id,),
        ).fetchone()["graph_node_id"]
        second_action = self.conn.execute(
            """
            SELECT graph_node_id FROM video_action_chains
            WHERE video_id=? ORDER BY sequence LIMIT 1
            """, (second_id,),
        ).fetchone()["graph_node_id"]
        bridge = self.conn.execute(
            """
            SELECT id FROM memory_relations
            WHERE from_node=? AND to_node=? AND relation='depends_on' AND status='active'
            """, (second_action, first_action),
        ).fetchone()
        self.assertIsNotNone(bridge)

        for archive_id, occurred_at in (
            (self.video_id, "2026-09-03T02:21:00-04:00"),
            (second_id, "2026-09-03T02:26:00-04:00"),
        ):
            for sequence, (offset, app) in enumerate(
                ((10.0, "Terminal.app"), (20.0, "Finder")), start=100
            ):
                self.conn.execute(
                    """
                    INSERT INTO video_observations(
                        video_id, sequence, offset_seconds, occurred_at, source,
                        event_type, factual_description, apps, confidence, inferred
                    ) VALUES(?,?,?,?,?,'app_activated',?,?,0.9,0)
                    """,
                    (
                        archive_id, sequence, offset, occurred_at, "activity",
                        f"{app} became frontmost", json.dumps([app]),
                    ),
                )
        self.conn.commit()

        # Independent segments roll up into an evidence-counted work profile.
        # A repeated active step may become a routine candidate; merely seeing
        # a screen once never becomes control permission.
        profile = video.build_behavior_profile(self.conn)
        self.assertEqual(profile["evidence"]["completed_videos"], 2)
        self.assertEqual(profile["evidence"]["observed_minutes"], 10.0)
        self.assertEqual(profile["evidence"]["visual_samples"], 60)
        terminal = next(
            item for item in profile["common_apps"] if item["label"] == "Terminal"
        )
        self.assertEqual(terminal["video_count"], 2)
        transition = next(
            item for item in profile["observed_transitions"]
            if item["label"] == "Terminal → Finder"
        )
        self.assertEqual(transition["video_count"], 2)
        self.assertEqual(len(transition["transition_evidence"]), 2)
        self.assertEqual(transition["transition_evidence"][0]["from_offset_seconds"], 10.0)
        self.assertEqual(transition["transition_evidence"][0]["to_offset_seconds"], 20.0)
        self.assertEqual(profile["readiness"]["recurring_transition_count"], 1)
        self.assertEqual(profile["readiness"]["workflow_candidate_count"], 1)
        self.assertFalse(profile["readiness"]["identity_model_ready"])
        candidate = profile["workflow_candidates"][0]
        self.assertEqual(candidate["label"], "Switch from Terminal to Finder")
        self.assertEqual(candidate["independent_video_count"], 2)
        self.assertEqual(len(candidate["transition_evidence"]), 2)
        self.assertEqual(candidate["related_projects"][0]["label"], "LIST")
        self.assertEqual(candidate["related_projects"][0]["video_count"], 2)
        self.assertFalse(candidate["executable"])
        self.assertEqual(candidate["actor_attribution"]["value"], "unknown")
        self.assertFalse(candidate["actor_attribution"]["user_intent_supported"])
        self.assertIn("explicit approval", candidate["missing_for_execution"][-1])
        routine_labels = {item["label"] for item in profile["stable_routines"]}
        self.assertIn("Kept the test workspace visible", routine_labels)
        self.assertFalse(profile["readiness"]["control_ready"])
        self.assertTrue(profile["readiness"]["approval_required"])

        refreshed = video.refresh_behavior_profile(self.conn, self.root)
        profile_json = self.root / "List Memory" / "behavior-profile.json"
        profile_markdown = self.root / "List Memory" / "behavior-profile.md"
        self.assertEqual(Path(refreshed["json_path"]), profile_json.resolve())
        self.assertTrue(profile_json.is_file())
        self.assertTrue(profile_markdown.is_file())
        self.assertEqual(profile_json.stat().st_mode & 0o777, 0o600)
        self.assertEqual(profile_markdown.stat().st_mode & 0o777, 0o600)
        candidate_json_path = (
            self.root / "List Memory" / "Workflow Candidates" / f"{candidate['id']}.json"
        )
        candidate_markdown_path = candidate_json_path.with_suffix(".md")
        self.assertTrue(candidate_json_path.is_file())
        self.assertTrue(candidate_markdown_path.is_file())
        self.assertEqual(candidate_json_path.stat().st_mode & 0o777, 0o600)
        self.assertEqual(candidate_markdown_path.stat().st_mode & 0o777, 0o600)
        candidate_packet = json.loads(candidate_json_path.read_text())
        self.assertEqual(candidate_packet["kind"], "list-video-workflow-candidate")
        self.assertFalse(candidate_packet["candidate"]["executable"])
        self.assertIn("Exact transition evidence", candidate_markdown_path.read_text())
        persisted = json.loads(profile_json.read_text())
        self.assertEqual(
            persisted["schema_version"], video.BEHAVIOR_PROFILE_SCHEMA_VERSION
        )
        self.assertFalse(persisted["readiness"]["control_ready"])
        self.assertFalse(persisted["workflow_candidates"][0]["executable"])
        profile_row = self.conn.execute(
            "SELECT * FROM video_behavior_profiles WHERE scope='all'"
        ).fetchone()
        self.assertEqual(profile_row["source_video_count"], 2)
        candidate_row = self.conn.execute(
            """
            SELECT * FROM video_workflow_candidates
            WHERE status='evidence_candidate'
            """
        ).fetchone()
        self.assertEqual(candidate_row["id"], candidate["id"])
        self.assertEqual(candidate_row["source_video_count"], 2)
        self.assertFalse(json.loads(candidate_row["candidate_json"])["executable"])
        profile_node = self.conn.execute(
            """
            SELECT id FROM memory_nodes
            WHERE node_type='behavior_profile' AND status='active'
            """
        ).fetchone()
        self.assertIsNotNone(profile_node)
        candidate_node = self.conn.execute(
            """
            SELECT id FROM memory_nodes
            WHERE node_type='workflow_candidate' AND status='active'
            """
        ).fetchone()
        self.assertEqual(candidate_row["graph_node_id"], candidate_node["id"])
        candidate_relations = {
            (row["relation"], row["direction"]): int(row["count"])
            for row in self.conn.execute(
                """
                SELECT relation, 'out' AS direction, COUNT(*) AS count
                FROM memory_relations
                WHERE from_node=? AND status='active'
                GROUP BY relation
                UNION ALL
                SELECT relation, 'in' AS direction, COUNT(*) AS count
                FROM memory_relations
                WHERE to_node=? AND status='active'
                GROUP BY relation
                """,
                (candidate_node["id"], candidate_node["id"]),
            ).fetchall()
        }
        self.assertEqual(candidate_relations[("supports", "in")], 3)
        self.assertEqual(candidate_relations[("involves", "out")], 2)
        self.assertEqual(candidate_relations[("derived_from", "out")], 1)
        self.assertEqual(candidate_relations[("belongs_to", "out")], 1)
        supporting_claims = self.conn.execute(
            """
            SELECT COUNT(*) AS count FROM memory_relations
            WHERE to_node=? AND relation='supports' AND status='active'
            """,
            (profile_node["id"],),
        ).fetchone()["count"]
        self.assertEqual(supporting_claims, 2)

    def test_launch_agent_is_local_periodic_and_external_root_bound(self) -> None:
        payload = video._service_plist(self.root, 30)
        self.assertEqual(payload["StartInterval"], 60)
        self.assertNotIn("KeepAlive", payload)
        self.assertEqual(payload["EnvironmentVariables"][video.ARCHIVE_ENV], str(self.root))
        self.assertEqual(payload["EnvironmentVariables"][video.VISION_MODEL_ENV],
                         video.DEFAULT_VISION_MODEL)
        self.assertIn("videos", payload["ProgramArguments"])
        self.assertIn("run", payload["ProgramArguments"])
        self.assertNotIn("GEMINI_API_KEY", payload["EnvironmentVariables"])
        encoded = plistlib.dumps(payload)
        self.assertIn(video.SERVICE_LABEL.encode(), encoded)

    def test_disconnected_drive_pauses_without_consuming_retries(self) -> None:
        video.discover_archives(self.conn, self.root)
        unavailable = {
            "ok": False, "available": False, "archive_root": str(self.root),
            "discovered": 0, "known": 0, "errors": ["drive unavailable"],
        }
        with mock.patch.object(video_processor, "discover_archives", return_value=unavailable), \
             mock.patch.object(video_processor, "process_archive") as process:
            result = video.run_processor(
                self.conn, self.root, supervisor="app_timer",
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["processed"], [])
        process.assert_not_called()
        row = self.conn.execute(
            "SELECT status, attempt_count FROM video_archives WHERE id=?", (self.video_id,)
        ).fetchone()
        self.assertEqual((row["status"], row["attempt_count"]), ("discovered", 0))

    def test_local_model_outage_pauses_without_consuming_retries(self) -> None:
        video.discover_archives(self.conn, self.root)
        with mock.patch.object(
            video_processor, "_vision_model",
            side_effect=video.LocalVisionUnavailable("local model is restarting"),
        ):
            result = video.run_processor(
                self.conn, self.root, supervisor="app_timer",
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["processed"][0]["status"], "paused")
        row = self.conn.execute(
            "SELECT status, attempt_count FROM video_archives WHERE id=?", (self.video_id,)
        ).fetchone()
        self.assertEqual((row["status"], row["attempt_count"]), ("discovered", 0))
        self.assertFalse((Path(self.tmp) / "video_work" / self.video_id).exists())

    def test_mid_analysis_model_outage_pauses_without_consuming_retries(self) -> None:
        video.discover_archives(self.conn, self.root)
        # process_archive resolves _vision_model; analyze_minute resolves the
        # sheet/Ollama helpers.  The monolith patch also covered the synthesis
        # caller of _call_ollama_generate, so keep that reach explicit.
        with mock.patch.object(video_processor, "_vision_model", return_value="local-vision"), \
             mock.patch.object(video_vision, "_extract_minute_sheet") as extract, \
             mock.patch.object(video_vision, "_call_ollama_generate", return_value=None), \
             mock.patch.object(video_synthesis, "_call_ollama_generate", return_value=None), \
             mock.patch.object(video_vision, "_ollama_list_models", return_value=[]):
            sheet = self.tmp / "minute.png"
            sheet.write_bytes(b"image")
            extract.return_value = sheet
            result = video.run_processor(
                self.conn, self.root, supervisor="app_timer",
            )
        self.assertFalse(result["ok"])
        self.assertEqual(result["processed"][0]["status"], "paused")
        row = self.conn.execute(
            "SELECT status, attempt_count FROM video_archives WHERE id=?", (self.video_id,)
        ).fetchone()
        self.assertEqual((row["status"], row["attempt_count"]), ("discovered", 0))
        self.assertFalse((Path(self.tmp) / "video_work" / self.video_id).exists())


if __name__ == "__main__":
    import unittest
    unittest.main()
