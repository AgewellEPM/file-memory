import json
import hashlib
import io
import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import uuid
from argparse import Namespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from file_memory_applications import cmd_applications, list_applications, mutate, release_brief


class ApplicationsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.project = self.root / "Product"
        self.project.mkdir()
        self.conn = sqlite3.connect(self.root / "catalog.sqlite")
        self.app = mutate(self.conn, "add", payload={"project_path": str(self.project), "name": "Product"})["application"]

    def tearDown(self):
        self.conn.close()
        self.temp.cleanup()

    def change(self, action, payload=None):
        return mutate(self.conn, action, self.app["id"], payload, self.root / "media", self.root / "evidence")["application"]

    def test_readiness_is_zero_until_reviewed_and_reversible(self):
        self.assertEqual(self.app["progress"], 0)
        self.assertEqual(self.app["stage"], "Not assessed")
        for step in self.app["steps"]:
            result = self.change("step-set", {"step_id": step["id"], "done": True})
        self.assertEqual((result["progress"], result["xp"], result["stage"]), (100, 800, "Checklist complete"))
        result = self.change("step-set", {"step_id": step["id"], "done": False})
        self.assertEqual(result["progress"], 87)
        self.assertEqual(result["xp"], 700)
        self.assertEqual(result["stage"], "In development")

    def test_brief_focus_and_steps_survive_reopen(self):
        self.change("update", {"brief": "Build things", "focus": "Finish playback"})
        result = self.change("step-add", {"title": "Qualify macOS installer"})
        self.conn.close()
        self.conn = sqlite3.connect(self.root / "catalog.sqlite")
        app = list_applications(self.conn)["applications"][0]
        self.assertEqual(app["brief"], "Build things")
        self.assertEqual(app["focus"], "Finish playback")
        self.assertEqual(app["steps"][-1], result["steps"][-1])

    def test_media_is_owned_and_unlink_keeps_original(self):
        source = self.root / "photo.png"
        source.write_bytes(b"fixture")
        app = self.change("media-add", {"kind": "photo", "path": str(source)})
        media = app["media"][0]
        self.assertNotEqual(media["path"], str(source))
        source.unlink()
        self.assertTrue(Path(media["path"]).is_file())
        app = self.change("media-remove", {"media_id": media["id"]})
        self.assertEqual(app["media"], [])
        self.assertTrue(Path(media["path"]).is_file())

    def test_media_collision_and_failed_save_preserve_retained_copies(self):
        source = self.root / 'photo.png'
        source.write_bytes(b'original image')
        app = self.change('media-add', {'kind': 'cover', 'path': str(source)})
        item = app['media'][0]
        target = Path(item['path'])
        before = self.conn.execute('SELECT document FROM applications').fetchone()[0]
        source.write_bytes(b'new image')
        with patch('file_memory_applications.uuid.uuid4', return_value=uuid.UUID(item['id'])):
            with self.assertRaises(FileExistsError):
                self.change('media-add', {'kind': 'cover', 'path': str(source)})
        self.assertEqual(target.read_bytes(), b'original image')
        self.conn.execute("CREATE TRIGGER fail_media BEFORE UPDATE ON applications BEGIN SELECT RAISE(ABORT, 'fixture save failure'); END")
        self.conn.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.change('media-add', {'kind': 'cover', 'path': str(source)})
        self.assertEqual(self.conn.execute('SELECT document FROM applications').fetchone()[0], before)
        self.assertEqual(list(target.parent.iterdir()), [target])
        self.assertEqual(target.read_bytes(), b'original image')
        self.assertEqual(source.read_bytes(), b'new image')

    def test_media_is_private_and_refuses_linked_storage_and_unstable_sources(self):
        source = self.root / 'photo.png'
        source.write_bytes(b'1234')
        folder = self.root / 'media' / self.app['id']
        folder.mkdir(parents=True)
        folder.chmod(0o755)
        app = self.change('media-add', {'kind': 'photo', 'path': str(source)})
        retained = Path(app['media'][0]['path'])
        self.assertEqual(stat.S_IMODE(retained.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(folder.parent.stat().st_mode), 0o700)
        before = self.conn.execute('SELECT document FROM applications').fetchone()[0]
        with patch('file_memory_applications.MAX_MEDIA_BYTES', 3):
            with self.assertRaisesRegex(ValueError, 'regular media'):
                self.change('media-add', {'kind': 'photo', 'path': str(source)})
        with patch('file_memory_applications.MAX_MEDIA_BYTES', 5), \
                patch('file_memory_applications.os.read', side_effect=[b'1234', b'56', b'']):
            with self.assertRaisesRegex(ValueError, 'grew'):
                self.change('media-add', {'kind': 'photo', 'path': str(source)})
        fifo = self.root / 'not-regular.png'
        os.mkfifo(fifo)
        with self.assertRaisesRegex(ValueError, 'regular media'):
            self.change('media-add', {'kind': 'photo', 'path': str(fifo)})
        self.assertEqual(list(folder.iterdir()), [retained])
        linked = self.root / 'linked-media'
        linked.symlink_to(folder, target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'private directories'):
            mutate(self.conn, 'media-add', self.app['id'], {'kind': 'photo', 'path': str(source)}, media_root=linked)
        self.assertEqual(self.conn.execute('SELECT document FROM applications').fetchone()[0], before)
        self.assertEqual(retained.read_bytes(), b'1234')

    def test_invalid_payloads_and_ignored_fields_never_change_records(self):
        before = self.conn.execute('SELECT document FROM applications').fetchone()[0]
        for payload in [[], '', False, 0]:
            with self.subTest(payload=payload), self.assertRaisesRegex(ValueError, 'object'):
                self.change('update', payload)
        invalid = [
            ('media-add', {'kind': [], 'path': '/unused.png'}),
            ('update', {'project_path': str(self.root)}),
            ('update', {'outreach_name': 'Unbound name'}),
            ('update', {'mission': {'packet': '/another-packet'}}),
            ('archive', {'done': False}),
            ('step-remove', {'step_id': self.app['steps'][0]['id'], 'done': False}),
        ]
        for action, payload in invalid:
            with self.subTest(action=action, payload=payload), self.assertRaises(ValueError):
                self.change(action, payload)
        self.assertEqual(self.conn.execute('SELECT document FROM applications').fetchone()[0], before)
        with patch('file_memory_storage.ensure_db', return_value=sqlite3.connect(self.root / 'catalog.sqlite')):
            with self.assertRaisesRegex(ValueError, 'object'):
                cmd_applications(Namespace(action='update', id=self.app['id'], payload='null'))
        self.assertEqual(self.conn.execute('SELECT document FROM applications').fetchone()[0], before)
    def test_invalid_mutations_roll_back_and_other_products_are_isolated(self):
        other = self.root / "Other"
        other.mkdir()
        second = mutate(self.conn, "add", payload={"project_path": str(other)})["application"]
        for payload in [{"step_id": second["steps"][0]["id"], "done": True},
                        {"step_id": self.app["steps"][0]["id"], "done": "false"}]:
            with self.assertRaises(ValueError):
                self.change("step-set", payload)
        self.assertTrue(all(a["progress"] == 0 for a in list_applications(self.conn)["applications"]))
        with self.assertRaises(ValueError):
            self.change("media-add", {"kind": "video", "path": str(self.project)})
        self.assertEqual(len(list_applications(self.conn)["applications"]), 2)

    def test_archive_and_readd_preserve_identity_and_edits(self):
        self.change("update", {"focus": "Ship beta"})
        self.change("archive")
        self.assertEqual(list_applications(self.conn)["applications"], [])
        restored = mutate(self.conn, "add", payload={"project_path": str(self.project / ".")})["application"]
        self.assertEqual(restored["id"], self.app["id"])
        self.assertEqual(restored["focus"], "Ship beta")

    def test_empty_checklist_is_not_ready(self):
        for step in self.app["steps"]:
            app = self.change("step-remove", {"step_id": step["id"]})
        self.assertEqual((app["progress"], app["xp_total"], app["stage"]), (0, 0, "Not assessed"))

    def test_cli_uses_configured_library(self):
        cli = Path(__file__).resolve().parents[1] / "file_memory.py"
        base = self.root / "separate-library"
        result = subprocess.run([sys.executable, str(cli), "--base-dir", str(base),
            "applications", "add", "--payload", json.dumps({"project_path": str(self.project), "name": "CLI Product"})],
            capture_output=True, text=True, check=True)
        self.assertEqual(json.loads(result.stdout)["application"]["name"], "CLI Product")
        self.assertEqual(list_applications(self.conn)["applications"][0]["name"], "Product")

    def test_legacy_steps_present_empty_evidence_defaults_without_inventing_review(self):
        stored = json.loads(self.conn.execute('SELECT document FROM applications').fetchone()[0])
        for step in stored['steps']:
            for field in ['notes', 'blocker', 'reviewed_at', 'evidence']:
                step.pop(field, None)
        stored['steps'][0]['done'] = True
        encoded = json.dumps(stored)
        self.conn.execute('UPDATE applications SET document=?', (encoded,))
        self.conn.commit()
        app = list_applications(self.conn)['applications'][0]
        step = app['steps'][0]
        self.assertEqual((step['notes'], step['blocker'], step['reviewed_at'], step['evidence']), ('', '', '', []))
        self.assertEqual((app['xp'], app['blocked_count'], app['evidence_count']), (100, 0, 0))
        self.assertEqual(self.conn.execute('SELECT document FROM applications').fetchone()[0], encoded)

    def test_notes_blockers_and_review_transitions_survive_reopen(self):
        step_id = self.app['steps'][0]['id']
        evidence = self.change('evidence-add', {'step_id': step_id, 'url': 'https://example.com/test-report'})['steps'][0]['evidence']
        with patch('file_memory_applications._now', return_value='2026-09-10T10:00:00+00:00'):
            app = self.change('step-set', {'step_id': step_id, 'done': True})
        reviewed = app['steps'][0]['reviewed_at']
        app = self.change('step-update', {'step_id': step_id, 'notes': 'Installer smoke passed', 'title': 'Installer verified'})
        self.assertEqual(app['steps'][0]['reviewed_at'], reviewed)
        app = self.change('step-update', {'step_id': step_id, 'blocker': 'Update download still fails'})
        self.assertEqual((app['steps'][0]['done'], app['steps'][0]['reviewed_at'], app['xp'], app['blocked_count']), (False, '', 0, 1))
        with self.assertRaisesRegex(ValueError, 'blocker'):
            self.change('step-set', {'step_id': step_id, 'done': True})
        app = self.change('step-update', {'step_id': step_id, 'blocker': ''})
        self.assertFalse(app['steps'][0]['done'])
        self.assertEqual(app['steps'][0]['evidence'], evidence)
        self.conn.close()
        self.conn = sqlite3.connect(self.root / 'catalog.sqlite')
        step = list_applications(self.conn)['applications'][0]['steps'][0]
        self.assertEqual((step['title'], step['notes'], step['blocker'], step['reviewed_at']),
            ('Installer verified', 'Installer smoke passed', '', ''))
        with patch('file_memory_applications._now', return_value='2026-09-10T11:00:00+00:00'):
            app = self.change('step-set', {'step_id': step_id, 'done': True})
        self.assertEqual(app['steps'][0]['reviewed_at'], '2026-09-10T11:00:00+00:00')
        app = self.change('step-set', {'step_id': step_id, 'done': False})
        self.assertEqual(app['steps'][0]['reviewed_at'], '')

    def test_evidence_and_notes_never_grant_xp_or_refresh_review(self):
        step_id = self.app['steps'][0]['id']
        app = self.change('step-update', {'step_id': step_id, 'notes': 'Observed test output'})
        app = self.change('evidence-add', {'step_id': step_id, 'url': 'http://localhost:9000/results', 'label': 'Saved report'})
        self.assertEqual((app['xp'], app['steps'][0]['reviewed_at'], app['evidence_count']), (0, '', 1))
        with patch('file_memory_applications._now', return_value='2026-09-10T10:00:00+00:00'):
            app = self.change('step-set', {'step_id': step_id, 'done': True})
        reviewed = app['steps'][0]['reviewed_at']
        evidence_id = app['steps'][0]['evidence'][0]['id']
        app = self.change('evidence-remove', {'step_id': step_id, 'evidence_id': evidence_id})
        self.assertEqual((app['xp'], app['steps'][0]['reviewed_at'], app['evidence_count']), (100, reviewed, 0))

    def test_step_limits_and_ambiguous_updates_roll_back(self):
        step_id = self.app['steps'][0]['id']
        self.change('step-update', {'step_id': step_id, 'notes': 'n' * 4000, 'blocker': 'b' * 2000})
        before = self.conn.execute('SELECT document FROM applications').fetchone()[0]
        invalid = [
            ('step-update', {'step_id': step_id, 'notes': 'n' * 4001}),
            ('step-update', {'step_id': step_id, 'blocker': 'b' * 2001}),
            ('step-update', {'step_id': step_id, 'title': ''}),
            ('step-update', {'step_id': step_id, 'done': True}),
            ('step-set', {'step_id': step_id, 'done': True, 'blocker': ''}),
        ]
        for action, payload in invalid:
            with self.subTest(action=action, fields=list(payload)), self.assertRaises(ValueError):
                self.change(action, payload)
        self.assertEqual(self.conn.execute('SELECT document FROM applications').fetchone()[0], before)

    def test_evidence_urls_reject_credentials_custom_schemes_controls_and_bad_hosts(self):
        step_id = self.app['steps'][0]['id']
        invalid = ['file:///tmp/report', 'javascript:alert(1)', 'data:text/plain,report', 'https:///report',
            'https://user:password@example.com/report', 'https://@example.com/report', 'https://example.com:70000/',
            'https://example.com:0/', 'https://exa\nmple.com/', 'https://example.com/a b', 'https://example.com\\evil',
            'https://' + 'a' * 300]
        for url in invalid:
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.change('evidence-add', {'step_id': step_id, 'url': url})
        with self.assertRaises(ValueError):
            self.change('evidence-add', {'step_id': step_id, 'url': 'https://example.com', 'label': 'x' * 301})
        with self.assertRaises(ValueError):
            self.change('evidence-add', {'step_id': step_id, 'url': 'https://example.com', 'path': '/tmp/report'})
        with patch('urllib.request.urlopen', side_effect=AssertionError('Evidence URLs must not be fetched')):
            app = self.change('evidence-add', {'step_id': step_id, 'url': 'https://example.com/a%20b?q=report#result', 'label': 'x' * 300})
        item = app['steps'][0]['evidence'][0]
        self.assertEqual(item['kind'], 'url')
        self.assertTrue(item['available'])
        self.assertEqual(app['evidence_count'], 1)

    def test_file_evidence_is_private_owned_hashed_and_reference_removal_keeps_copy(self):
        source = self.root / 'test-output.log'
        source.write_bytes(b'actual saved test output\n')
        step_id = self.app['steps'][0]['id']
        app = self.change('evidence-add', {'step_id': step_id, 'path': str(source), 'label': 'Installer proof'})
        item = app['steps'][0]['evidence'][0]
        target = Path(item['target'])
        self.assertEqual(target.parent, self.root / 'evidence' / self.app['id'] / step_id)
        self.assertEqual(item['sha256'], hashlib.sha256(source.read_bytes()).hexdigest())
        self.assertTrue(item['available'])
        self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        for directory in [target.parent, target.parent.parent, target.parent.parent.parent]:
            self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        source.unlink()
        self.assertTrue(list_applications(self.conn)['applications'][0]['steps'][0]['evidence'][0]['available'])
        app = self.change('evidence-remove', {'step_id': step_id, 'evidence_id': item['id']})
        self.assertEqual(app['steps'][0]['evidence'], [])
        self.assertTrue(target.is_file())

    def test_evidence_file_limit_regular_type_and_growth_failure(self):
        step_id = self.app['steps'][0]['id']
        source = self.root / 'large-proof.bin'
        with source.open('wb') as file:
            file.truncate(20 * 1024**2)
        app = self.change('evidence-add', {'step_id': step_id, 'path': str(source)})
        original_copy = Path(app['steps'][0]['evidence'][0]['target'])
        self.assertEqual(original_copy.stat().st_size, 20 * 1024**2)
        with source.open('ab') as file:
            file.write(b'x')
        with self.assertRaisesRegex(ValueError, '20 MiB'):
            self.change('evidence-add', {'step_id': step_id, 'path': str(source)})
        with self.assertRaises(ValueError):
            self.change('evidence-add', {'step_id': step_id, 'path': str(self.project)})
        fifo = self.root / 'not-a-regular-file'
        os.mkfifo(fifo)
        with self.assertRaises(ValueError):
            self.change('evidence-add', {'step_id': step_id, 'path': str(fifo)})
        source.write_bytes(b'1234')
        with patch('file_memory_applications.MAX_EVIDENCE_BYTES', 5), patch('file_memory_applications.os.read', side_effect=[b'1234', b'56', b'']):
            with self.assertRaisesRegex(ValueError, 'grew'):
                self.change('evidence-add', {'step_id': step_id, 'path': str(source)})
        self.assertEqual([path for path in (self.root / 'evidence').rglob('*') if path.is_file()], [original_copy])

    def test_failed_evidence_save_cleans_only_new_copy_and_uuid_collision_keeps_existing(self):
        step_id = self.app['steps'][0]['id']
        source = self.root / 'proof.txt'
        source.write_text('Original evidence')
        app = self.change('evidence-add', {'step_id': step_id, 'path': str(source)})
        item = app['steps'][0]['evidence'][0]
        target = Path(item['target'])
        before = self.conn.execute('SELECT document FROM applications').fetchone()[0]
        with patch('file_memory_applications.uuid.uuid4', return_value=uuid.UUID(item['id'])):
            with self.assertRaises(FileExistsError):
                self.change('evidence-add', {'step_id': step_id, 'path': str(source)})
        self.assertEqual(target.read_text(), 'Original evidence')
        self.conn.execute("CREATE TRIGGER fail_evidence BEFORE UPDATE ON applications BEGIN SELECT RAISE(ABORT, 'fixture save failure'); END")
        self.conn.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.change('evidence-add', {'step_id': step_id, 'path': str(source)})
        self.assertEqual(self.conn.execute('SELECT document FROM applications').fetchone()[0], before)
        self.assertEqual([path for path in target.parent.iterdir() if path.is_file()], [target])
        self.assertEqual(source.read_text(), 'Original evidence')

    def test_step_and_evidence_ids_cannot_cross_application_or_step_boundaries(self):
        first_step, second_step = self.app['steps'][:2]
        app = self.change('evidence-add', {'step_id': first_step['id'], 'url': 'https://example.com/result'})
        evidence = app['steps'][0]['evidence'][0]
        other = self.root / 'Other'
        other.mkdir()
        other_app = mutate(self.conn, 'add', payload={'project_path': str(other)})['application']
        before = self.conn.execute('SELECT id,document FROM applications ORDER BY id').fetchall()
        invalid = [
            (self.app['id'], 'evidence-remove', {'step_id': second_step['id'], 'evidence_id': evidence['id']}),
            (other_app['id'], 'evidence-remove', {'step_id': first_step['id'], 'evidence_id': evidence['id']}),
            (self.app['id'], 'step-update', {'step_id': other_app['steps'][0]['id'], 'notes': 'Wrong app'}),
            (other_app['id'], 'evidence-add', {'step_id': first_step['id'], 'url': 'https://example.com/wrong'}),
        ]
        for app_id, action, payload in invalid:
            with self.assertRaises(ValueError):
                mutate(self.conn, action, app_id, payload, evidence_root=self.root / 'evidence')
        self.assertEqual(self.conn.execute('SELECT id,document FROM applications ORDER BY id').fetchall(), before)

    def test_cli_evidence_copy_uses_selected_library(self):
        cli = Path(__file__).resolve().parents[1] / 'file_memory.py'
        base = self.root / 'evidence-library'
        def command(action, payload, app_id=None):
            args = [sys.executable, str(cli), '--base-dir', str(base), 'applications', action, '--payload', json.dumps(payload)]
            if app_id:
                args += ['--id', app_id]
            return json.loads(subprocess.run(args, capture_output=True, text=True, check=True).stdout)['application']
        app = command('add', {'project_path': str(self.project)})
        source = self.root / 'cli-proof.txt'
        source.write_text('CLI evidence')
        app = command('evidence-add', {'step_id': app['steps'][0]['id'], 'path': str(source)}, app['id'])
        item = app['steps'][0]['evidence'][0]
        self.assertTrue(Path(item['target']).is_relative_to(base / 'applications' / 'evidence'))
        self.assertEqual(Path(item['target']).read_text(), 'CLI evidence')
        self.assertEqual(list_applications(self.conn)['applications'][0]['evidence_count'], 0)

    def test_empty_evidence_labels_fall_back_to_hostname_or_file_basename(self):
        step_id = self.app['steps'][0]['id']
        source = self.root / 'installer-results.log'
        source.write_text('Saved test output')
        for label in ['', '   ']:
            app = self.change('evidence-add', {'step_id': step_id, 'url': 'https://docs.example.com/results', 'label': label})
            self.assertEqual(app['steps'][0]['evidence'][-1]['label'], 'docs.example.com')
            app = self.change('evidence-add', {'step_id': step_id, 'path': str(source), 'label': label})
            self.assertEqual(app['steps'][0]['evidence'][-1]['label'], 'installer-results.log')

    def test_attachment_limit_refuses_before_copy_and_preserves_prior_data_and_files(self):
        step_id = self.app['steps'][0]['id']
        source = self.root / 'retained-proof.txt'
        source.write_text('Original retained proof')
        app = self.change('evidence-add', {'step_id': step_id, 'path': str(source)})
        target = Path(app['steps'][0]['evidence'][0]['target'])
        for index in range(23):
            app = self.change('evidence-add', {'step_id': step_id, 'url': f'https://example.com/report/{index}'})
        self.assertEqual(len(app['steps'][0]['evidence']), 24)
        before = self.conn.execute('SELECT document FROM applications').fetchone()[0]
        for payload in [{'step_id': step_id, 'path': str(source)}, {'step_id': step_id, 'url': 'https://example.com/extra'}]:
            with patch('file_memory_applications._copy_evidence', side_effect=AssertionError('Must not copy at the limit')), \
                    patch('file_memory_applications._evidence_root', side_effect=AssertionError('Must not create storage at the limit')), \
                    patch('file_memory_applications.uuid.uuid4', side_effect=AssertionError('Must refuse before creating evidence identity')):
                with self.assertRaisesRegex(ValueError, '24 evidence attachments'):
                    self.change('evidence-add', payload)
        self.assertEqual(self.conn.execute('SELECT document FROM applications').fetchone()[0], before)
        self.assertEqual(list(target.parent.iterdir()), [target])
        self.assertEqual(target.read_text(), 'Original retained proof')
        self.assertEqual(source.read_text(), 'Original retained proof')

    def test_release_brief_contains_full_evidence_blockers_and_actual_progress_without_target_reads(self):
        first, second = self.app['steps'][:2]
        self.change('update', {'brief': 'A useful native product', 'focus': 'Verify installer recovery', 'platform': 'macOS and Windows'})
        notes = 'Full release notes\n' + 'n' * 3970 + '\nNOTES_END'
        blocker = 'BLOCKER_START ' + 'b' * 1970 + ' BLOCKER_END'
        self.change('step-update', {'step_id': second['id'], 'notes': notes, 'blocker': blocker})
        source = self.root / 'release-proof.txt'
        source.write_text('Evidence file contents must not be read by the brief exporter')
        app = self.change('evidence-add', {'step_id': first['id'], 'path': str(source), 'label': 'Installer log'})
        evidence = app['steps'][0]['evidence'][0]
        url = 'https://example.com/release-check'
        self.change('evidence-add', {'step_id': second['id'], 'url': url, 'label': 'External result reference'})
        with patch('file_memory_applications._now', return_value='2026-09-10T12:00:00+00:00'):
            self.change('step-set', {'step_id': first['id'], 'done': True})
        document = json.loads(self.conn.execute('SELECT document FROM applications').fetchone()[0])
        document.update(xp=9999, progress=100, completed=9999,
            mission={'packet': '/saved/current-packet', 'mode': 'build', 'mission_id': 'APP-CURRENT', 'saved_at': '2026-09-10T12:00:00+00:00'},
            mission_history=[{'packet': '/saved/prior-packet', 'mode': 'analyze', 'mission_id': 'APP-PRIOR', 'saved_at': '2026-09-09T12:00:00+00:00'}],
            analysis_packet='/saved/prior-packet')
        self.conn.execute('UPDATE applications SET document=?', (json.dumps(document),))
        self.conn.commit()
        Path(evidence['target']).unlink()
        statements = []
        changes = self.conn.total_changes
        self.conn.set_trace_callback(statements.append)
        try:
            with patch('file_memory_applications._present', side_effect=AssertionError('No attachment availability scan needed')), \
                    patch('pathlib.Path.read_text', side_effect=AssertionError('No attachment or packet reads')), \
                    patch('pathlib.Path.read_bytes', side_effect=AssertionError('No attachment or packet reads')), \
                    patch('urllib.request.urlopen', side_effect=AssertionError('No URL fetches')), \
                    patch('file_memory_application_ai.fortune', side_effect=AssertionError('No worker/model calls')):
                result = release_brief(self.conn, self.app['id'])
        finally:
            self.conn.set_trace_callback(None)
        text = result['brief']
        self.assertEqual(set(result), {'brief'})
        for value in ['Product', str(self.project), 'macOS and Windows', 'A useful native product', 'Verify installer recovery',
                      '1/8', '100/800', '12%', first['id'], second['id'], '2026-09-10T12:00:00+00:00',
                      'NOTES_END', blocker, evidence['target'], evidence['sha256'], evidence['id'], 'Installer log', url,
                      'External result reference', '/saved/current-packet', '/saved/prior-packet']:
            self.assertIn(value, text)
        self.assertNotIn('9999', text)
        self.assertIn('metadata', text.lower())
        self.assertIn('not verified', text.lower())
        self.assertEqual(changes, self.conn.total_changes)
        self.assertTrue(statements and all(statement.lstrip().upper().startswith('SELECT') for statement in statements))

    def test_release_brief_cli_uses_existing_readonly_catalog_and_does_not_initialize_missing_library(self):
        args = Namespace(action='release-brief', id=self.app['id'], payload='not parsed for reads')
        database = self.root / 'catalog.sqlite'
        before = database.read_bytes()
        output = io.StringIO()
        with patch('file_memory_applications._resolve_base_dir', return_value=self.root), \
                patch('file_memory_storage.ensure_db', side_effect=AssertionError('Read must not initialize or migrate')), \
                patch('sys.stdout', output):
            cmd_applications(args)
        self.assertIn('Product', json.loads(output.getvalue())['brief'])
        self.assertEqual(database.read_bytes(), before)
        missing = self.root / 'missing-library'
        with patch('file_memory_applications._resolve_base_dir', return_value=missing):
            with self.assertRaisesRegex(ValueError, 'read the release brief'):
                cmd_applications(args)
        self.assertFalse(missing.exists())
        with self.assertRaisesRegex(ValueError, 'Application not found'):
            release_brief(self.conn, 'another-application')


if __name__ == "__main__":
    unittest.main()
