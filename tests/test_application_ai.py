import json
import argparse
import io
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from file_memory_application_ai import businesses, run
import file_memory_application_ai as application_ai
from file_memory_applications import mutate
from list_outreach_mcp import scoped_request


class OutreachScopeTests(unittest.TestCase):
    def setUp(self):
        self.project = "01234567-1234-1234-1234-123456789012"
        self.requests = []
    def relay(self, request):
        self.requests.append(request)
        return {"jsonrpc": "2.0", "id": 1, "result": {"tools": [{"name": name} for name in ["business.read", "outreach.draft", "email.send", "tasks.create"]]}}
    def test_tool_catalog_excludes_sends_and_analysis_writes(self):
        request = {"method": "tools/list", "id": 1}
        result = scoped_request(request, self.project, "analyze", self.relay)
        self.assertEqual([t['name'] for t in result['result']['tools']], ['business.read'])
        result = scoped_request(request, self.project, "build", self.relay)
        self.assertEqual([t['name'] for t in result['result']['tools']], ['business.read', 'outreach.draft'])
    def test_scope_is_injected_and_cross_business_calls_fail_before_dispatch(self):
        request = {'method': 'tools/call', 'params': {'name': 'business.read', 'arguments': {}}}
        scoped_request(request, self.project, 'analyze', self.relay)
        self.assertEqual(self.requests[0]['params']['arguments']['projectID'], self.project)
        request['params']['arguments']['projectID'] = 'another-business'
        with self.assertRaises(ValueError):
            scoped_request(request, self.project, 'analyze', self.relay)
        self.assertEqual(len(self.requests), 1)
    def test_sending_is_always_rejected(self):
        with self.assertRaises(ValueError):
            scoped_request({'method': 'tools/call', 'params': {'name': 'email.send'}}, self.project, 'build', self.relay)
        self.assertEqual(self.requests, [])

    def test_global_scout_progress_is_not_exposed_as_business_scoped(self):
        with self.assertRaises(ValueError):
            scoped_request({'method': 'tools/call', 'params': {'name': 'scout.status'}}, self.project, 'analyze', self.relay)
        self.assertEqual(self.requests, [])

    def test_catalog_pins_business_without_mutating_upstream_schema(self):
        source = {'result': {'tools': [{'name': 'business.read', 'inputSchema': {
            'type': 'object', 'properties': {'projectID': {'type': 'string'}}}}]}}
        result = scoped_request({'method': 'tools/list'}, self.project, 'analyze', lambda _: source)
        field = result['result']['tools'][0]['inputSchema']['properties']['projectID']
        self.assertEqual(field['enum'], [self.project])
        self.assertEqual(field['default'], self.project)
        self.assertNotIn('enum', source['result']['tools'][0]['inputSchema']['properties']['projectID'])

    def test_malformed_arguments_are_rejected_before_dispatch(self):
        for arguments in (None, [], [['projectID', self.project]], 'invalid'):
            with self.subTest(arguments=arguments), self.assertRaisesRegex(ValueError, 'arguments must be an object'):
                scoped_request({'method': 'tools/call', 'params': {
                    'name': 'business.read', 'arguments': arguments}}, self.project, 'analyze', self.relay)
        self.assertEqual(self.requests, [])


class OutreachConnectionTests(unittest.TestCase):
    def reply(self, value, is_error=False):
        return {'result': {'content': [{'type': 'text', 'text': value}], 'isError': is_error}}

    def test_business_picker_preserves_same_named_workspaces_by_exact_id(self):
        rows = [dict(id='ABCDEFAB-1234-1234-1234-123456789012', name='Product', goal='Launch'),
                dict(id='ABCDEFAB-1234-1234-1234-123456789013', name='Product', goal='Pilot')]
        with patch('list_outreach_mcp.adapter') as adapter:
            adapter.return_value.call.return_value = self.reply(json.dumps(rows))
            found = businesses()['businesses']
            self.assertEqual([row['id'] for row in found], [row['id'].lower() for row in rows])
            adapter.return_value.call.assert_called_once_with({
                'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                'params': {'name': 'business.list', 'arguments': {}}})

    def test_disconnected_and_invalid_endpoints_have_actionable_errors(self):
        for problem in (ConnectionRefusedError(), RuntimeError('Owner-private endpoint required'), KeyError('port')):
            with self.subTest(problem=type(problem).__name__), patch('list_outreach_mcp.adapter') as adapter:
                adapter.return_value.call.side_effect = problem
                with self.assertRaisesRegex(ValueError, 'Open Outreach'):
                    businesses()

    def test_malformed_or_duplicate_businesses_never_reach_picker(self):
        valid = dict(id='abcdefab-1234-1234-1234-123456789012', name='Product', goal='Launch')
        for rows in (None, {}, ['invalid'], [dict(valid, id='invalid')], [dict(valid, goal=None)], [valid, valid]):
            with self.subTest(rows=rows), patch('list_outreach_mcp.adapter') as adapter:
                adapter.return_value.call.return_value = self.reply(json.dumps(rows))
                with self.assertRaisesRegex(ValueError, 'invalid business list'):
                    businesses()

    def test_tool_failure_and_empty_business_list_are_distinct(self):
        with patch('list_outreach_mcp.adapter') as adapter:
            adapter.return_value.call.return_value = self.reply('Outreach repository unavailable', True)
            with self.assertRaisesRegex(ValueError, 'repository unavailable'):
                businesses()
            adapter.return_value.call.return_value = self.reply('[]')
            self.assertEqual(businesses(), {'businesses': []})


class MissionDispatchTests(unittest.TestCase):
    def test_failed_start_preserves_packet_for_resume(self):
        with tempfile.TemporaryDirectory() as root:
            conn = sqlite3.connect(':memory:')
            app = mutate(conn, 'add', payload={'project_path': root})['application']
            def fake(action, payload):
                if action == 'prepare':
                    return {'packet': '/test/mission', 'status': 'prepared', 'mission_id': 'APP-test'}
                raise ValueError('Worker offline')
            with patch('file_memory_application_ai.fortune', side_effect=fake):
                with self.assertRaisesRegex(ValueError, 'Worker offline'):
                    run(conn, 'analyze', app['id'])
            saved = json.loads(conn.execute('SELECT document FROM applications').fetchone()[0])
            self.assertEqual(saved['mission']['packet'], '/test/mission')
            self.assertEqual(saved['analysis_packet'], '/test/mission')
            with patch('file_memory_application_ai.fortune', return_value={'status': 'queued'}) as call:
                run(conn, 'resume', app['id'])
                call.assert_called_once_with('start', {'id': app['id'], 'packet': '/test/mission'})
            conn.close()

    def test_pending_run_is_not_duplicated(self):
        with tempfile.TemporaryDirectory() as root:
            conn = sqlite3.connect(':memory:')
            app = mutate(conn, 'add', payload={'project_path': root})['application']
            with patch('file_memory_application_ai.fortune', return_value={'packet': '/test/mission', 'status': 'prepared'}):
                run(conn, 'analyze', app['id'], prepare_only=True)
            with patch('file_memory_application_ai.fortune', return_value={'status': 'running'}) as call:
                with self.assertRaisesRegex(ValueError, 'pending run'):
                    run(conn, 'analyze', app['id'])
                self.assertEqual(call.call_count, 1)
            conn.close()


class MissionHistoryTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.root = Path(self.folder.name)
        self.database = self.root / 'library.sqlite3'
        self.conn = sqlite3.connect(self.database)
        self.app = mutate(self.conn, 'add', payload={'project_path': str(self.root)})['application']

    def tearDown(self):
        self.conn.close()
        self.folder.cleanup()

    def document(self):
        return json.loads(self.conn.execute('SELECT document FROM applications WHERE id=?', (self.app['id'],)).fetchone()[0])

    def save_document(self, document):
        self.conn.execute('UPDATE applications SET document=? WHERE id=?', (json.dumps(document), self.app['id']))
        self.conn.commit()

    def prepare(self, mode, name, saved_at):
        packet = str(self.root / name)
        Path(packet).mkdir(exist_ok=True)
        (Path(packet) / 'HANDOFF.md').write_text('Immutable prior professional handoff')
        def fake(action, payload):
            if action == 'status':
                return {'status': 'completed', 'can_archive': True}
            self.assertEqual(action, 'prepare')
            self.assertNotIn('mission_history', payload)
            self.assertNotIn('mission', payload)
            return {'status': 'prepared', 'packet': packet, 'mission_id': 'APP-' + name}
        with patch('file_memory_application_ai.fortune', side_effect=fake), patch('file_memory_application_ai._now', return_value=saved_at):
            run(self.conn, mode, self.app['id'], prepare_only=True)
        return packet

    def archive(self):
        with patch('file_memory_application_ai.fortune', return_value={'status': 'paused', 'can_archive': True}) as fortune:
            result = run(self.conn, 'new-plan', self.app['id'])
            self.assertEqual([call.args[0] for call in fortune.call_args_list], ['status'])
        return result

    def test_replacement_and_new_plan_keep_history_analysis_and_packet_files(self):
        analysis = self.prepare('analyze', 'A', '2026-09-09T10:00:00+00:00')
        build = self.prepare('build', 'B', '2026-09-10T10:00:00+00:00')
        with patch('file_memory_application_ai.fortune') as fortune:
            missions = run(self.conn, 'history', self.app['id'])['missions']
            fortune.assert_not_called()
        self.assertEqual([m['packet'] for m in missions], [build, analysis])
        self.assertEqual([m['current'] for m in missions], [True, False])
        self.assertEqual(set(missions[0]), {'mission_id', 'packet', 'mode', 'saved_at', 'current'})
        self.assertEqual(missions[1]['saved_at'], '2026-09-09T10:00:00+00:00')
        result = self.archive()
        self.assertIs(result['can_start'], False)
        saved = self.document()
        self.assertNotIn('mission', saved)
        self.assertEqual(saved['analysis_packet'], analysis)
        self.assertEqual({m['packet'] for m in saved['mission_history']}, {analysis, build})
        self.assertTrue(all(not m['current'] for m in run(self.conn, 'history', self.app['id'])['missions']))
        for packet in [analysis, build]:
            self.assertEqual((Path(packet) / 'HANDOFF.md').read_text(), 'Immutable prior professional handoff')

    def test_history_deduplicates_current_and_sorts_timestamps_with_offsets(self):
        packet = self.prepare('analyze', 'A', '2026-09-10T10:00:00-04:00')
        document = self.document()
        duplicate = dict(document['mission'], mission_id='older-copy')
        document['mission_history'] = [duplicate, dict(duplicate),
            dict(duplicate, packet='/saved/earlier', saved_at='2026-09-10T13:30:00+00:00')]
        self.save_document(document)
        before = self.document()
        with patch('file_memory_application_ai.fortune') as fortune:
            missions = run(self.conn, 'history', self.app['id'])['missions']
            fortune.assert_not_called()
        self.assertEqual([m['packet'] for m in missions], [packet, '/saved/earlier'])
        self.assertEqual(sum(m['current'] for m in missions), 1)
        self.assertEqual(missions[0]['mission_id'], 'APP-A')
        self.assertEqual(self.document(), before)

    def test_historical_handoff_requires_exact_application_membership(self):
        first = self.prepare('analyze', 'A', '2026-09-09T10:00:00+00:00')
        second = self.prepare('build', 'B', '2026-09-10T10:00:00+00:00')
        for packet in [first, second]:
            with patch('file_memory_application_ai.fortune', return_value={'status': 'completed', 'handoff': 'Saved evidence'}) as fortune:
                result = run(self.conn, 'handoff', self.app['id'], packet=packet)
                fortune.assert_called_once_with('status', {'id': self.app['id'], 'packet': packet})
                self.assertEqual(result['handoff'], 'Saved evidence')
        other = self.root / 'other-app'
        other.mkdir()
        other_app = mutate(self.conn, 'add', payload={'project_path': str(other)})['application']
        for packet in [None, '/arbitrary/packet', first + '/.', str(Path(first) / '..' / 'A')]:
            with self.subTest(packet=packet), patch('file_memory_application_ai.fortune') as fortune:
                with self.assertRaisesRegex(ValueError, 'saved mission'):
                    run(self.conn, 'handoff', self.app['id'], packet=packet)
                fortune.assert_not_called()
        with patch('file_memory_application_ai.fortune') as fortune:
            with self.assertRaisesRegex(ValueError, 'saved mission'):
                run(self.conn, 'handoff', other_app['id'], packet=first)
            fortune.assert_not_called()

    def test_new_plan_requires_literal_archive_permission_and_preserves_failure_state(self):
        self.prepare('analyze', 'A', '2026-09-09T10:00:00+00:00')
        before = self.document()
        for flag in [False, None, 1, 'true', 'false']:
            with self.subTest(flag=flag), patch('file_memory_application_ai.fortune', return_value={'status': 'paused', 'can_archive': flag}):
                with self.assertRaisesRegex(ValueError, 'pending run'):
                    run(self.conn, 'new-plan', self.app['id'])
                self.assertEqual(self.document(), before)
        for state in [{'status': 'paused'}, {'status': 'queued', 'can_archive': True}]:
            with patch('file_memory_application_ai.fortune', return_value=state):
                with self.assertRaises(ValueError):
                    run(self.conn, 'new-plan', self.app['id'])
        with patch('file_memory_application_ai.fortune', side_effect=ValueError('Worker status unavailable')):
            with self.assertRaisesRegex(ValueError, 'status unavailable'):
                run(self.conn, 'new-plan', self.app['id'])
        self.assertEqual(self.document(), before)
        with patch('file_memory_application_ai.fortune', return_value={'status': 'needs_review', 'can_archive': True}) as fortune:
            run(self.conn, 'new-plan', self.app['id'])
            self.assertEqual([call.args[0] for call in fortune.call_args_list], ['status'])
        after = self.document()
        with patch('file_memory_application_ai.fortune') as fortune:
            run(self.conn, 'new-plan', self.app['id'])
            fortune.assert_not_called()
        self.assertEqual(self.document(), after)

    def test_restore_is_reversible_keeps_both_plans_and_never_dispatches(self):
        analysis = self.prepare('analyze', 'A', '2026-09-09T10:00:00+00:00')
        build = self.prepare('build', 'B', '2026-09-10T10:00:00+00:00')
        self.archive()
        with patch('file_memory_application_ai.fortune', return_value={'status': 'paused', 'can_archive': True}) as fortune:
            run(self.conn, 'restore-plan', self.app['id'], packet=analysis)
            fortune.assert_called_once_with('status', {'id': self.app['id'], 'packet': analysis})
        self.assertEqual(self.document()['analysis_packet'], analysis)
        with patch('file_memory_application_ai.fortune', return_value={'status': 'completed', 'can_archive': True}) as fortune:
            result = run(self.conn, 'restore-plan', self.app['id'], packet=build)
            self.assertEqual([call.args[0] for call in fortune.call_args_list], ['status', 'status'])
            self.assertEqual([call.args[1]['packet'] for call in fortune.call_args_list], [analysis, build])
            self.assertEqual(result['status'], 'completed')
        saved = self.document()
        self.assertEqual(saved['mission']['packet'], build)
        self.assertEqual(saved['analysis_packet'], analysis)
        self.assertEqual({m['packet'] for m in saved['mission_history']}, {analysis, build})
        with patch('file_memory_application_ai.fortune', return_value={'status': 'running', 'can_archive': False}) as fortune:
            run(self.conn, 'restore-plan', self.app['id'], packet=build)
            self.assertEqual(fortune.call_count, 1)
        self.assertEqual(self.document(), saved)

    def test_restore_rejects_pending_current_unowned_paths_and_ownership_failure(self):
        first = self.prepare('analyze', 'A', '2026-09-09T10:00:00+00:00')
        self.prepare('build', 'B', '2026-09-10T10:00:00+00:00')
        before = self.document()
        for status in ['running', 'needs_review']:
            with patch('file_memory_application_ai.fortune', return_value={'status': status, 'can_archive': False}) as fortune:
                with self.assertRaisesRegex(ValueError, 'pending run'):
                    run(self.conn, 'restore-plan', self.app['id'], packet=first)
                self.assertEqual(fortune.call_count, 1)
        with patch('file_memory_application_ai.fortune') as fortune:
            with self.assertRaisesRegex(ValueError, 'saved mission'):
                run(self.conn, 'restore-plan', self.app['id'], packet='/other-app/packet')
            fortune.assert_not_called()
        with patch('file_memory_application_ai.fortune', side_effect=[{'status': 'paused', 'can_archive': True}, ValueError('Mission belongs to another application')]):
            with self.assertRaisesRegex(ValueError, 'another application'):
                run(self.conn, 'restore-plan', self.app['id'], packet=first)
        self.assertEqual(self.document(), before)

    def test_restoring_old_build_restores_its_original_analysis_reference(self):
        analysis = self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        build = self.prepare('build', 'B', '2026-09-09T10:00:00+00:00')
        newer = self.prepare('analyze', 'C-unfinished', '2026-09-10T10:00:00+00:00')
        self.assertEqual(self.document()['analysis_packet'], newer)
        with patch('file_memory_application_ai.fortune', return_value={
                'status': 'completed', 'can_archive': True, 'analysis_packet': analysis}) as fortune:
            run(self.conn, 'restore-plan', self.app['id'], packet=build)
            self.assertEqual([call.args[0] for call in fortune.call_args_list], ['status', 'status'])
        saved = self.document()
        self.assertEqual(saved['mission']['packet'], build)
        self.assertEqual(saved['mission']['analysis_packet'], analysis)
        self.assertEqual(saved['analysis_packet'], analysis)
        self.assertIn(newer, {item['packet'] for item in saved['mission_history']})

    def test_legacy_build_uses_verified_prior_analysis_and_never_guesses(self):
        analysis = self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        build = self.prepare('build', 'B', '2026-09-09T10:00:00+00:00')
        document = self.document()
        del document['mission']['analysis_packet']
        self.save_document(document)
        self.archive()
        before = self.document()
        with patch('file_memory_application_ai.fortune', return_value={'status': 'completed', 'can_archive': True}):
            with self.assertRaisesRegex(ValueError, 'original analysis'):
                run(self.conn, 'restore-plan', self.app['id'], packet=build)
        self.assertEqual(self.document(), before)
        with patch('file_memory_application_ai.fortune', return_value={
                'status': 'completed', 'can_archive': True, 'analysis_packet': analysis}):
            run(self.conn, 'restore-plan', self.app['id'], packet=build)
        self.assertEqual(self.document()['mission']['analysis_packet'], analysis)
        self.assertEqual(self.document()['analysis_packet'], analysis)

    def test_restore_rejects_conflicting_immutable_analysis_reference(self):
        self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        build = self.prepare('build', 'B', '2026-09-09T10:00:00+00:00')
        self.archive()
        before = self.document()
        with patch('file_memory_application_ai.fortune', return_value={
                'status': 'completed', 'can_archive': True, 'analysis_packet': '/different/analysis'}):
            with self.assertRaisesRegex(ValueError, 'immutable mission'):
                run(self.conn, 'restore-plan', self.app['id'], packet=build)
        self.assertEqual(self.document(), before)

    def test_restore_repairs_missing_legacy_mode_and_identity_from_immutable_status(self):
        analysis = self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        self.archive()
        document = self.document()
        del document['mission_history'][0]['mode']
        del document['mission_history'][0]['mission_id']
        document['analysis_packet'] = '/newer/unrelated-analysis'
        self.save_document(document)
        state = dict(status='completed', packet=analysis, mode='analyze', mission_id='APP-A')
        with patch('file_memory_application_ai.fortune', return_value=state) as fortune:
            run(self.conn, 'restore-plan', self.app['id'], packet=analysis)
            fortune.assert_called_once_with('status', {'id': self.app['id'], 'packet': analysis})
        saved = self.document()
        self.assertEqual(saved['mission']['mode'], 'analyze')
        self.assertEqual(saved['mission']['mission_id'], 'APP-A')
        self.assertEqual(saved['analysis_packet'], analysis)

    def test_restore_never_guesses_missing_mode_or_identity(self):
        analysis = self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        self.archive()
        original = self.document()
        for field in ['mode', 'mission_id']:
            document = json.loads(json.dumps(original))
            del document['mission_history'][0][field]
            self.save_document(document)
            with self.subTest(field=field), patch('file_memory_application_ai.fortune', return_value={'status': 'completed'}):
                with self.assertRaisesRegex(ValueError, field):
                    run(self.conn, 'restore-plan', self.app['id'], packet=analysis)
            self.assertEqual(self.document(), document)

    def test_restore_rejects_immutable_mode_identity_and_packet_contradictions(self):
        analysis = self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        self.archive()
        before = self.document()
        valid = dict(status='completed', packet=analysis, mode='analyze', mission_id='APP-A')
        for field, value in [('mode', 'build'), ('mode', ''), ('mode', None),
                             ('mode', 'unknown'), ('mission_id', 'APP-different'),
                             ('mission_id', None), ('packet', '/another/packet')]:
            with self.subTest(field=field, value=value), patch('file_memory_application_ai.fortune', return_value=dict(valid, **{field: value})):
                with self.assertRaises(ValueError):
                    run(self.conn, 'restore-plan', self.app['id'], packet=analysis)
            self.assertEqual(self.document(), before)

    def test_typed_build_status_must_supply_its_immutable_prior_analysis(self):
        self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        build = self.prepare('build', 'B', '2026-09-09T10:00:00+00:00')
        self.archive()
        before = self.document()
        with patch('file_memory_application_ai.fortune', return_value={
                'status': 'completed', 'mode': 'build', 'mission_id': 'APP-B', 'packet': build}):
            with self.assertRaisesRegex(ValueError, 'original analysis'):
                run(self.conn, 'restore-plan', self.app['id'], packet=build)
        self.assertEqual(self.document(), before)

    def test_restore_uses_saved_outreach_binding_and_preserves_edited_product_fields(self):
        first = self.prepare('analyze', 'A', '2026-09-09T10:00:00+00:00')
        self.archive()
        business_a = 'abcdefab-1234-1234-1234-123456789012'
        business_b = 'abcdefab-1234-1234-1234-123456789013'
        for linked in [True, False]:
            mutate(self.conn, 'update', self.app['id'], {'outreach_project_id': business_b,
                'outreach_name': 'Newer business B', 'brief': 'Keep this edited product brief', 'focus': 'Keep this current work'})
            product = self.document()
            state = {'status': 'completed', 'can_archive': True}
            if linked:
                state.update(outreach_project_id=business_a.upper(), outreach_name='Original business A')
            with patch('file_memory_application_ai.fortune', return_value=state) as fortune:
                run(self.conn, 'restore-plan', self.app['id'], packet=first)
                self.assertTrue(all(call.args[0] == 'status' for call in fortune.call_args_list))
            saved = self.document()
            self.assertEqual(saved['outreach_project_id'], business_a if linked else '')
            self.assertEqual(saved['outreach_name'], 'Original business A' if linked else '')
            for field in ['name', 'brief', 'focus', 'platform', 'steps', 'media']:
                self.assertEqual(saved[field], product[field])

    def test_resume_serializes_other_application_pointer_writes(self):
        packet = self.prepare('analyze', 'A', '2026-09-09T10:00:00+00:00')
        other = sqlite3.connect(self.database, timeout=0)
        try:
            def fake(action, payload):
                self.assertEqual(action, 'start')
                self.assertTrue(self.conn.in_transaction)
                self.assertEqual(payload['packet'], packet)
                with self.assertRaises(sqlite3.OperationalError):
                    run(other, 'new-plan', self.app['id'])
                return {'status': 'queued'}
            with patch('file_memory_application_ai.fortune', side_effect=fake):
                run(self.conn, 'resume', self.app['id'])
        finally:
            other.close()
        self.assertEqual(self.document()['mission']['packet'], packet)

    def test_displayed_packet_guards_resume_stop_and_new_plan_after_replacement(self):
        old = self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        self.prepare('analyze', 'B', '2026-09-09T10:00:00+00:00')
        before = self.document()
        for action in ['analyze', 'build', 'resume', 'stop', 'new-plan']:
            with self.subTest(action=action), patch('file_memory_application_ai.fortune') as fortune:
                with self.assertRaisesRegex(ValueError, 'changed before dispatch'):
                    run(self.conn, action, self.app['id'], packet=old)
                fortune.assert_not_called()
            self.assertEqual(self.document(), before)
            self.assertFalse(self.conn.in_transaction)

    def test_displayed_packet_guards_commands_after_current_plan_is_archived(self):
        packet = self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        self.archive()
        before = self.document()
        for action in ['analyze', 'build', 'resume', 'stop', 'new-plan']:
            with self.subTest(action=action), patch('file_memory_application_ai.fortune') as fortune:
                with self.assertRaisesRegex(ValueError, 'changed before dispatch'):
                    run(self.conn, action, self.app['id'], packet=packet)
                fortune.assert_not_called()
            self.assertEqual(self.document(), before)

    def test_empty_displayed_plan_refuses_a_newly_prepared_current_plan(self):
        self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        before = self.document()
        for action in ['analyze', 'build', 'resume', 'stop', 'new-plan']:
            with self.subTest(action=action), patch('file_memory_application_ai.fortune') as fortune:
                with self.assertRaisesRegex(ValueError, 'changed before dispatch'):
                    run(self.conn, action, self.app['id'], expect_no_packet=True)
                fortune.assert_not_called()
            self.assertEqual(self.document(), before)
            self.assertFalse(self.conn.in_transaction)

    def test_matching_expectations_prepare_once_under_lock_and_keep_prior_analysis(self):
        analysis = self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        initial = self.document()
        other = sqlite3.connect(self.database, timeout=0)
        try:
            for mode in ['analyze', 'build']:
                for no_current in [False, True]:
                    document = dict(initial)
                    if no_current:
                        document.pop('mission')
                    self.save_document(document)
                    prepared = str(self.root / f'{mode}-{no_current}')
                    def fake(action, payload):
                        self.assertTrue(self.conn.in_transaction)
                        with self.assertRaises(sqlite3.OperationalError):
                            run(other, 'new-plan', self.app['id'])
                        if action == 'status':
                            self.assertFalse(no_current)
                            self.assertEqual(payload['packet'], analysis)
                            return {'status': 'completed', 'can_archive': True}
                        self.assertEqual(action, 'prepare')
                        self.assertEqual(payload['previous_packet'], analysis)
                        return {'status': 'prepared', 'packet': prepared, 'mission_id': 'APP-NEXT', 'mode': mode}
                    with self.subTest(mode=mode, no_current=no_current), patch('file_memory_application_ai.fortune', side_effect=fake) as fortune:
                        result = run(self.conn, mode, self.app['id'], prepare_only=True,
                                     packet=None if no_current else analysis, expect_no_packet=no_current)
                        self.assertEqual(result['packet'], prepared)
                        self.assertEqual([call.args[0] for call in fortune.call_args_list],
                                         ['prepare'] if no_current else ['status', 'prepare'])
                    saved = self.document()
                    self.assertEqual(saved['mission']['packet'], prepared)
                    self.assertEqual(saved['analysis_packet'], prepared if mode == 'analyze' else analysis)
        finally:
            other.close()

    def test_no_packet_expectation_and_packet_are_mutually_exclusive(self):
        before = self.document()
        invalid = [
            ('analyze', {'packet': '/saved/packet', 'expect_no_packet': True}),
            ('analyze', {'expect_no_packet': 'true'}),
            ('history', {'expect_no_packet': True}),
            ('handoff', {'expect_no_packet': True}),
        ]
        for action, options in invalid:
            with self.subTest(action=action, options=options), patch('file_memory_application_ai.fortune') as fortune:
                with self.assertRaises(ValueError):
                    run(self.conn, action, self.app['id'], **options)
                fortune.assert_not_called()
            self.assertEqual(self.document(), before)

    def test_empty_plan_expectation_never_discards_malformed_saved_descriptors(self):
        initial = self.document()
        for mission in [{}, [], '', False]:
            self.save_document(dict(initial, mission=mission))
            before = self.document()
            with self.subTest(mission=mission), patch('file_memory_application_ai.fortune') as fortune:
                with self.assertRaisesRegex(ValueError, 'changed before dispatch'):
                    run(self.conn, 'analyze', self.app['id'], expect_no_packet=True)
                fortune.assert_not_called()
            self.assertEqual(self.document(), before)

    def test_empty_plan_prepare_then_start_checks_newly_saved_packet(self):
        packet = str(self.root / 'first-prepared')
        calls = []
        def fake(action, payload):
            self.assertTrue(self.conn.in_transaction)
            calls.append(action)
            if action == 'prepare':
                self.assertNotIn('mission', payload)
                return {'status': 'prepared', 'packet': packet, 'mission_id': 'APP-FIRST'}
            self.assertEqual((action, payload), ('start', {'id': self.app['id'], 'packet': packet}))
            self.assertEqual(self.document()['mission']['packet'], packet)
            return {'status': 'queued'}
        with patch('file_memory_application_ai.fortune', side_effect=fake):
            result = run(self.conn, 'analyze', self.app['id'], expect_no_packet=True)
        self.assertEqual(calls, ['prepare', 'start'])
        self.assertEqual(result, {'status': 'queued'})

    def test_cli_expected_plan_flags_parse_and_invalid_business_flags_never_connect(self):
        parser = argparse.ArgumentParser()
        application_ai.register_parser(parser.add_subparsers())
        args = parser.parse_args(['application-ai', 'analyze', '--id', self.app['id'], '--expect-no-packet'])
        self.assertTrue(args.expect_no_packet)
        self.assertIsNone(args.packet)
        with patch('sys.stderr', io.StringIO()), self.assertRaises(SystemExit):
            parser.parse_args(['application-ai', 'analyze', '--packet', '/saved/packet', '--expect-no-packet'])
        for flag in [['--packet', '/saved/packet'], ['--expect-no-packet']]:
            args = parser.parse_args(['application-ai', 'businesses'] + flag)
            with patch('file_memory_application_ai.businesses') as businesses, \
                    patch('file_memory_application_ai.fortune') as fortune, \
                    patch('file_memory_storage.ensure_db', side_effect=AssertionError('No database initialization for invalid guard')):
                with self.assertRaises(ValueError):
                    application_ai.cmd_application_ai(args)
                businesses.assert_not_called()
                fortune.assert_not_called()

    def test_matching_displayed_packet_dispatches_under_lock_and_can_be_archived(self):
        packet = self.prepare('analyze', 'A', '2026-09-08T10:00:00+00:00')
        for action, command in [('resume', 'start'), ('stop', 'stop')]:
            def fake(actual, payload):
                self.assertTrue(self.conn.in_transaction)
                self.assertEqual((actual, payload), (command, {'id': self.app['id'], 'packet': packet}))
                return {'status': 'queued' if actual == 'start' else 'stop_requested'}
            with self.subTest(action=action), patch('file_memory_application_ai.fortune', side_effect=fake) as fortune:
                run(self.conn, action, self.app['id'], packet=packet)
                self.assertEqual(fortune.call_count, 1)
        with patch('file_memory_application_ai.fortune', return_value={'status': 'paused', 'can_archive': True}) as fortune:
            run(self.conn, 'new-plan', self.app['id'], packet=packet)
            fortune.assert_called_once_with('status', {'id': self.app['id'], 'packet': packet})
        self.assertNotIn('mission', self.document())

    def test_replacement_between_prepare_commit_and_start_never_dispatches_stale_packet(self):
        original_dispatch = application_ai._dispatch_current
        prepared = []
        def fake(action, payload):
            if action == 'status':
                return {'status': 'prepared', 'can_archive': True}
            self.assertEqual(action, 'prepare')
            packet = str(self.root / ('packet-' + str(len(prepared))))
            prepared.append(packet)
            return {'status': 'prepared', 'packet': packet, 'mission_id': 'APP-' + str(len(prepared))}
        def race(conn, app_id, action, expected_packet=None):
            self.assertFalse(conn.in_transaction)
            mutate(conn, 'update', app_id, {'focus': 'Updated while the prepared plan waited'})
            run(conn, 'analyze', app_id, prepare_only=True)
            return original_dispatch(conn, app_id, action, expected_packet)
        with patch('file_memory_application_ai.fortune', side_effect=fake) as fortune, patch('file_memory_application_ai._dispatch_current', side_effect=race):
            with self.assertRaisesRegex(ValueError, 'changed before dispatch'):
                run(self.conn, 'analyze', self.app['id'])
            self.assertNotIn('start', [call.args[0] for call in fortune.call_args_list])
        saved = self.document()
        self.assertEqual(saved['mission']['packet'], prepared[1])
        self.assertEqual(saved['mission_history'][0]['packet'], prepared[0])
        self.assertEqual(saved['focus'], 'Updated while the prepared plan waited')


if __name__ == '__main__':
    unittest.main()
