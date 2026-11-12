"""Isolated suggestion reader fixtures; no installed application is started."""
import copy
from datetime import datetime, timedelta, timezone
import fcntl
import hashlib
import json
import os
from pathlib import Path
import plistlib
import pwd
import subprocess
import tempfile
import unittest
from unittest.mock import patch, Mock

from file_memory_config import set_base_dir
from file_memory_suggestion_inbox import (suggestion_inbox_status, validate_inbox, add_project_suggestions,
                                          unavailable_inbox, _run_status)


class SuggestionInboxTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name).resolve()
        set_base_dir(self.home / 'metadata')
        self.now = datetime(2026, 9, 10, 6, tzinfo=timezone.utc)
        self.project = self.home / 'project'
        self.project.mkdir()
        self.item = {'id': 'list-proposal:' + 'a' * 64, 'record_sha256': 'b' * 64,
                     'title': 'Inspect a repeated step', 'summary': 'Review one observed workflow.',
                     'source': 'list://activity/event-1', 'created_at': self.now.isoformat(),
                     'updated_at': self.now.isoformat(), 'review_state': 'pending', 'changed': False}
        self.snapshot = {'schema_version': 1, 'kind': 'build-roulette-suggestion-inbox', 'authority': 'advisory',
                         'executable': False, 'accepted': False, 'generated_at': self.now.isoformat(),
                         'projects': [{'id': 'c' * 64, 'path': str(self.project), 'state': 'available',
                                       'detail': 'Suggestions require review.', 'items': [self.item]}],
                         'counts': {'pending': 1, 'reviewed': 0, 'dismissed': 0},
                         'unavailable_projects': 0, 'retained_decisions': 0}
        self.dist = self.home / 'FortuneWheel/dist'
        self.binary = self.dist / 'FortuneWheel.app/Contents/MacOS/FortuneWheel'
        self.binary.parent.mkdir(parents=True)
        self.binary.write_bytes(b'fixture executable bytes never executed')
        self.binary.chmod(0o700)
        self.info = self.binary.parent.parent / 'Info.plist'
        self.info.write_bytes(plistlib.dumps({'BuildRouletteSuggestionInboxProtocol': 1}))
        self.marker = self.dist / 'FortuneWheel.suggestion-inbox-v1.json'
        self.marker.write_text(json.dumps({'schema_version': 1, 'executable_sha256': hashlib.sha256(self.binary.read_bytes()).hexdigest()}))
        self.marker.chmod(0o600)
        self.lock = self.dist / '.suggestion-inbox-deployment.lock'
        self.lock.touch(mode=0o600)
        self.runner = Mock(return_value=json.dumps(self.snapshot).encode())

    def read(self):
        return suggestion_inbox_status(home=self.home, now=self.now, command_runner=self.runner)

    def refused(self, value):
        result = validate_inbox(value, now=self.now)
        self.assertEqual(result['state'], 'unavailable')
        self.assertIsNone(result['counts'])
        self.assertEqual(result['projects'], [])
        self.assertFalse(result['executable'])
        self.assertFalse(result['accepted'])

    def test_exact_version_bound_command_reads_once_without_modifying_files(self):
        before = {p: p.read_bytes() for p in self.home.rglob('*') if p.is_file()}
        result = self.read()
        self.assertEqual(result['state'], 'available')
        self.assertEqual(result['counts']['pending'], 1)
        self.runner.assert_called_once_with(self.binary)
        self.assertEqual(before, {p: p.read_bytes() for p in self.home.rglob('*') if p.is_file()})

    def test_missing_capability_marker_lock_and_old_or_changed_binary_never_launch(self):
        for path in (self.info, self.marker, self.lock):
            data, mode = path.read_bytes(), path.stat().st_mode & 0o777
            path.unlink()
            self.assertEqual(self.read()['state'], 'unavailable')
            self.runner.assert_not_called()
            path.write_bytes(data)
            path.chmod(mode)
        original = self.info.read_bytes()
        for version in (None, True, 0, 2, '1'):
            value = {} if version is None else {'BuildRouletteSuggestionInboxProtocol': version}
            self.info.write_bytes(plistlib.dumps(value))
            self.assertEqual(self.read()['state'], 'unavailable')
            self.runner.assert_not_called()
        self.info.write_bytes(original)
        self.binary.write_bytes(b'older GUI fallback binary')
        self.assertEqual(self.read()['state'], 'unavailable')
        self.runner.assert_not_called()

    def test_malformed_plist_is_unavailable_without_hiding_other_status(self):
        self.info.write_bytes(b'<?xml version="1.0"?><plist><dict><key>broken')
        self.assertEqual(self.read()['state'], 'unavailable')
        self.runner.assert_not_called()

    def test_symlink_private_permissions_and_exclusive_deployment_fail_without_spawn(self):
        for path in (self.marker, self.lock):
            path.chmod(0o644)
            self.assertEqual(self.read()['state'], 'unavailable')
            self.runner.assert_not_called()
            path.chmod(0o600)
        original = self.marker.read_bytes()
        self.marker.unlink()
        target = self.home / 'marker-copy'
        target.write_bytes(original)
        target.chmod(0o600)
        self.marker.symlink_to(target)
        self.assertEqual(self.read()['state'], 'unavailable')
        self.runner.assert_not_called()
        self.marker.unlink()
        self.marker.write_bytes(original)
        self.marker.chmod(0o600)
        with self.lock.open('rb') as exclusive:
            fcntl.flock(exclusive, fcntl.LOCK_EX | fcntl.LOCK_NB)
            self.assertEqual(self.read()['state'], 'unavailable')
            self.runner.assert_not_called()

    def test_shared_lock_is_held_during_command_and_release_is_verified(self):
        def run(_binary):
            with self.lock.open('rb') as other:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return json.dumps(self.snapshot).encode()
        self.runner.side_effect = run
        self.assertEqual(self.read()['state'], 'available')
        with self.lock.open('rb') as other:
            fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def test_changed_binary_during_response_is_not_accepted(self):
        def run(_binary):
            self.binary.write_bytes(b'changed')
            return json.dumps(self.snapshot).encode()
        self.runner.side_effect = run
        self.assertEqual(self.read()['state'], 'unavailable')

    def test_response_clock_is_checked_at_receipt_without_changing_source_times(self):
        response = dict(self.snapshot, generated_at=(self.now + timedelta(seconds=1)).isoformat())
        self.runner.return_value = json.dumps(response).encode()
        with patch('file_memory_suggestion_inbox.time.monotonic', side_effect=[100.0, 102.0]):
            result = self.read()
        self.assertEqual(result['state'], 'available')
        self.assertEqual(result['generated_at'], response['generated_at'])
        self.assertEqual(result['projects'][0]['items'][0]['created_at'], self.item['created_at'])

    def test_strict_types_counts_keys_and_time_reject_whole_response(self):
        for key, invalid in [('schema_version', True), ('accepted', 0), ('executable', 0),
                             ('retained_decisions', 1537), ('unavailable_projects', False),
                             ('generated_at', self.now.timestamp()),
                             ('generated_at', (self.now + timedelta(seconds=1)).isoformat()),
                             ('generated_at', (self.now - timedelta(seconds=31)).isoformat()),
                             ('counts', {'pending': True, 'reviewed': 0, 'dismissed': 0}),
                             ('counts', {'pending': 0, 'reviewed': 0, 'dismissed': 0})]:
            with self.subTest(key=key, invalid=invalid):
                self.refused(dict(self.snapshot, **{key: invalid}))
        self.refused(dict(self.snapshot, execute=True))
        for key in self.snapshot:
            changed = dict(self.snapshot)
            del changed[key]
            self.refused(changed)

    def test_malformed_item_claims_and_duplicate_projects_fail_whole_response(self):
        for key, values in {'id': ['list-proposal:x', 'list-proposal:' + 'A' * 64],
                            'record_sha256': ['b' * 63, None], 'source': ['file:///secret', 'list://entries/../x'],
                            'title': ['x' * 513], 'summary': ['x' * 2049], 'changed': [1],
                            'review_state': ['accepted', 'execute', []], 'reviewed_at': [None, self.now.isoformat()]}.items():
            for invalid in values:
                changed = copy.deepcopy(self.snapshot)
                changed['projects'][0]['items'][0][key] = invalid
                self.refused(changed)
        self.refused(dict(self.snapshot, projects=self.snapshot['projects'] * 2))
        changed = copy.deepcopy(self.snapshot)
        changed['projects'][0]['items'] *= 2
        self.refused(changed)

    def test_supported_source_clock_skew_and_original_decision_time_are_preserved(self):
        changed = copy.deepcopy(self.snapshot)
        item = changed['projects'][0]['items'][0]
        item.update(created_at=(self.now + timedelta(seconds=300)).isoformat(),
                    updated_at=(self.now + timedelta(seconds=300)).isoformat(),
                    review_state='reviewed', reviewed_at=self.now.isoformat())
        changed.update(counts={'pending': 0, 'reviewed': 1, 'dismissed': 0}, retained_decisions=1)
        self.assertEqual(validate_inbox(changed, now=self.now)['state'], 'available')
        self.refused(dict(changed, retained_decisions=0))
        item['updated_at'] = (self.now + timedelta(seconds=301)).isoformat()
        self.refused(changed)

    def test_unavailable_project_is_not_interpreted_as_no_suggestions(self):
        changed = copy.deepcopy(self.snapshot)
        changed['projects'][0].update(state='unavailable', items=[])
        changed.update(counts={'pending': 0, 'reviewed': 0, 'dismissed': 0}, unavailable_projects=1)
        result = validate_inbox(changed, now=self.now)
        self.assertEqual(result['state'], 'available')
        self.assertEqual(result['unavailable_projects'], 1)
        changed['projects'][0]['items'] = [self.item]
        self.refused(changed)

    def test_project_pending_only_changed_revision_and_decision_counts(self):
        changed = copy.deepcopy(self.snapshot)
        pending = changed['projects'][0]['items'][0]
        pending.update(changed=True, title='password: private-title', summary='password: private-summary')
        changed['projects'][0]['items'] += [dict(self.item, id='list-proposal:' + letter * 64,
            review_state=state, reviewed_at=self.now.isoformat()) for letter, state in [('d', 'reviewed'), ('e', 'dismissed')]]
        changed.update(counts={'pending': 1, 'reviewed': 1, 'dismissed': 1}, retained_decisions=3)
        inbox = validate_inbox(changed, now=self.now)
        result = {'sources': [], 'next_actions': []}
        with patch('file_memory_suggestion_inbox.suggestion_inbox_status', return_value=inbox) as reader:
            add_project_suggestions(self.project, self.now, result, home=self.home)
        reader.assert_called_once_with(home=self.home)
        self.assertEqual(len(result['next_actions']), 1)
        self.assertIn('Changed since its last review', result['next_actions'][0]['detail'])
        self.assertIn('1 pending; 1 reviewed; 1 dismissed', result['sources'][0]['detail'])
        self.assertNotIn('private-title', json.dumps(result))
        self.assertNotIn('private-summary', json.dumps(result))

    def test_project_delay_uses_inbox_reception_clock_and_retains_source_timestamp(self):
        prior_project_time = self.now - timedelta(minutes=2)
        inbox = validate_inbox(self.snapshot, now=self.now)
        result = {'sources': [], 'next_actions': []}
        def receive(*, home):
            self.assertEqual(home, self.home)
            return inbox
        with patch('file_memory_suggestion_inbox.suggestion_inbox_status', side_effect=receive) as reader:
            add_project_suggestions(self.project, prior_project_time, result, home=self.home)
        reader.assert_called_once_with(home=self.home)
        self.assertEqual(result['sources'][0]['state'], 'available')
        self.assertEqual(result['next_actions'][0]['updated_at'], self.item['updated_at'])

    def test_foreign_unenrolled_and_unavailable_do_not_restore_raw_proposals(self):
        for inbox in (unavailable_inbox(), validate_inbox(self.snapshot, now=self.now)):
            result = {'sources': [], 'next_actions': []}
            with patch('file_memory_suggestion_inbox.suggestion_inbox_status', return_value=inbox):
                add_project_suggestions(self.home / 'foreign', self.now, result, home=self.home)
            self.assertEqual(result['next_actions'], [])
            self.assertEqual(result['sources'][0]['state'], 'unavailable')

    def test_duplicate_json_and_nonutf8_process_output_are_unavailable(self):
        for raw in (b'{"schema_version":1,"schema_version":1}', b'\xff', b'not json'):
            self.runner.return_value = raw
            self.assertEqual(self.read()['state'], 'unavailable')

    def test_owned_command_normal_exit_timeout_and_output_bound_reap_child(self):
        script = self.home / 'fixture-status'
        original_popen = subprocess.Popen
        for body, expected in [('print("{}")', b'{}\n'), ('import time; time.sleep(30)', None),
                               ('import os; os.write(1, b"x" * 1000000)', None)]:
            script.write_text('#!/usr/bin/python3\n' + body + '\n')
            script.chmod(0o700)
            children = []
            def start(*args, **kwargs):
                child = original_popen(*args, **kwargs)
                children.append(child)
                self.assertEqual(args[0], [str(script), '--suggestion-inbox', 'status'])
                self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
                self.assertEqual(kwargs['env']['HOME'], pwd.getpwuid(os.getuid()).pw_dir)
                self.assertNotEqual(kwargs['env']['HOME'], str(self.home))
                return child
            with patch('file_memory_suggestion_inbox.subprocess.Popen', side_effect=start), \
                    patch('file_memory_suggestion_inbox.COMMAND_SECONDS', 0.3), \
                    patch('file_memory_suggestion_inbox.MAX_REPLY', 4096):
                if expected is None:
                    with self.assertRaises(ValueError):
                        _run_status(script)
                else:
                    self.assertEqual(_run_status(script), expected)
            self.assertEqual(len(children), 1)
            self.assertIsNotNone(children[0].returncode)
            with self.assertRaises(ChildProcessError):
                os.waitpid(children[0].pid, os.WNOHANG)


if __name__ == '__main__':
    unittest.main()
