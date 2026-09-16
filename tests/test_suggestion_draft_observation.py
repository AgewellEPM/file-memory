"""Plan/progress projection fixtures; no real inbox, packet or process access."""
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from file_memory_config import set_base_dir
from file_memory_suggestion_inbox import validate_inbox, add_project_suggestions, unavailable_inbox


class SuggestionDraftObservationTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.home = Path(temporary.name).resolve()
        set_base_dir(self.home / 'metadata')
        self.project = self.home / 'project'
        self.missions = self.home / 'Library/Application Support/BuildRoulette/Missions'
        self.now = datetime(2026, 9, 10, 8, 0, 0, 500000, tzinfo=timezone.utc)
        self.mission = 'APP-BCA4BB7C-CFC6-4AFE-86CA-43ECF7A82465'
        draft = {'state': 'prepared', 'profile': 'list-investigation-v1', 'detail': 'Prepared investigation.',
                 'source_project_id': 'a' * 64, 'source_proposal_id': 'list-proposal:' + 'b' * 64,
                 'source_record_sha256': 'c' * 64, 'accepted': False, 'executable': False,
                 'mission_id': self.mission, 'packet': str(self.missions / self.mission),
                 'goal_digest': 'd' * 64, 'prepared_at': self.now.isoformat()}
        self.observation = {'schema_version': 1, 'mission_id': self.mission, 'goal_digest': 'd' * 64,
                            'packet': draft['packet'], 'observed_at': self.now.isoformat(),
                            'stages': [dict(id=index, title=shape[0], role=shape[1],
                                            objective='Inspect source and publish a report.', required_reports=shape[2])
                                       for index, shape in enumerate([
                                           ('Inspect the suggested work', 'Planner', ['PLAN.md', 'HANDOFF.md']),
                                           ('Assess the evidence', 'Architect', ['REVIEW.md', 'HANDOFF.md']),
                                           ('Propose the next action', 'Planner', ['ACTION_PLAN.md', 'HANDOFF.md'])])],
                            'state_verified': True, 'saved_status': 'idle', 'current_stage': 0,
                            'completed_stage_ids': [], 'start_status': 'awaiting_start',
                            'start_detail': 'Awaiting an explicit Start request.', 'execution_preflight': 'not_checked',
                            'accepted': False, 'executable': False}
        self.item = {'id': draft['source_proposal_id'], 'record_sha256': 'c' * 64,
                     'title': 'Investigate a repeated workflow', 'summary': 'Review one improvement.',
                     'source': 'list://activity/event-1', 'created_at': self.now.isoformat(),
                     'updated_at': self.now.isoformat(), 'review_state': 'pending', 'changed': False,
                     'draft': draft, 'draft_observation': self.observation}
        self.snapshot = {'schema_version': 1, 'kind': 'build-roulette-suggestion-inbox', 'authority': 'advisory',
                         'executable': False, 'accepted': False, 'generated_at': self.now.isoformat(),
                         'counts': {'pending': 1, 'reviewed': 0, 'dismissed': 0},
                         'unavailable_projects': 0, 'retained_decisions': 0,
                         'projects': [{'id': 'a' * 64, 'path': str(self.project), 'state': 'available',
                                       'detail': 'Advisory inbox.', 'items': [self.item]}]}

    def read(self, value=None, *, now=None):
        return validate_inbox(self.snapshot if value is None else value,
                              now=now or self.now, mission_root=self.missions)

    def changed_observation(self, observation):
        value = copy.deepcopy(self.snapshot)
        value['projects'][0]['items'][0]['draft_observation'] = observation
        return value

    def invalid(self, observation):
        result = self.read(self.changed_observation(observation))
        self.assertEqual(result['state'], 'available')
        self.assertEqual(result['counts']['pending'], 1)
        row = result['projects'][0]['items'][0]
        self.assertEqual(row['draft']['state'], 'prepared')
        self.assertEqual(row['review_state'], 'pending')
        self.assertEqual(row['draft_observation']['state'], 'unavailable')
        for key in ('current_stage', 'saved_status', 'stages', 'start_status'):
            self.assertNotIn(key, row['draft_observation'])

    def project_status(self, inbox):
        result = {'sources': [], 'next_actions': [], 'current_work': [], 'blockers': ['Existing worker recovery blocker']}
        with patch('file_memory_suggestion_inbox.suggestion_inbox_status', return_value=inbox) as reader, \
                patch('subprocess.Popen', side_effect=AssertionError('No extra process')):
            add_project_suggestions(self.project, self.now, result, home=self.home)
        reader.assert_called_once_with(home=self.home)
        self.assertEqual(result['current_work'], [])
        self.assertEqual(result['blockers'], ['Existing worker recovery blocker'])
        return result

    def test_valid_plan_keeps_original_fractional_times_without_any_packet_read_or_mutation(self):
        before = copy.deepcopy(self.snapshot)
        with patch('builtins.open', side_effect=AssertionError('No packet reads')), \
                patch('pathlib.Path.resolve', side_effect=AssertionError('No path resolution')), \
                patch('subprocess.Popen', side_effect=AssertionError('No process')):
            result = self.read()
        row = result['projects'][0]['items'][0]
        self.assertEqual(row['draft_observation'], dict(self.observation, state='reported'))
        self.assertEqual(result['generated_at'], self.now.isoformat())
        self.assertEqual(before, self.snapshot)
        projected = self.project_status(result)
        self.assertEqual(projected['suggestion_drafts']['observed_at'], self.now.isoformat())
        self.assertIn('Plan: Inspect → Assess → Propose', projected['next_actions'][0]['detail'])
        self.assertIn('preflight has not been checked', projected['next_actions'][0]['detail'])
        self.assertEqual(projected['next_actions'][0]['state'], 'proposed')

    def test_old_missing_observation_keeps_prepared_reference_with_unknown_progress(self):
        value = copy.deepcopy(self.snapshot)
        del value['projects'][0]['items'][0]['draft_observation']
        inbox = self.read(value)
        self.assertNotIn('draft_observation', inbox['projects'][0]['items'][0])
        projected = self.project_status(inbox)
        item = projected['suggestion_drafts']['items'][0]
        self.assertEqual(item['draft']['state'], 'prepared')
        self.assertEqual(item['draft_observation']['state'], 'unavailable')
        self.assertNotIn('current_stage', item['draft_observation'])
        self.assertIn('progress and Start status are unknown', projected['next_actions'][0]['detail'])

    def test_invalid_optional_schema_types_authority_and_bounds_are_local(self):
        for key, values in {'schema_version': [True, 2, '1'], 'accepted': [True, 0, None],
                            'executable': [True, 0, None], 'execution_preflight': ['checked', True],
                            'state_verified': [1, None], 'start_status': [[], 'can_start'],
                            'start_detail': ['', 'x' * 513, '\ud800'], 'stages': [[], None]}.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.invalid(dict(self.observation, **{key: value}))
        for missing in self.observation:
            value = dict(self.observation)
            del value[missing]
            self.invalid(value)
        self.invalid(dict(self.observation, can_start=True))
        self.invalid(None)

    def test_stale_future_and_outer_timestamp_mismatch_do_not_hide_the_draft(self):
        for observed in (self.now + timedelta(microseconds=1), self.now - timedelta(seconds=61)):
            self.invalid(dict(self.observation, observed_at=observed.isoformat()))
        self.invalid(dict(self.observation, observed_at='2026-09-10T08:00:00'))
        value = self.changed_observation(dict(self.observation, observed_at=(self.now - timedelta(seconds=60)).isoformat()))
        self.assertEqual(self.read(value)['projects'][0]['items'][0]['draft_observation']['state'], 'reported')
        self.assertEqual(self.read(now=self.now + timedelta(seconds=31))['state'], 'unavailable')

    def test_foreign_mission_packet_goal_or_changed_revision_is_never_attached(self):
        for key, value in [('mission_id', 'APP-AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA'),
                           ('packet', '/tmp/foreign-packet'), ('goal_digest', 'e' * 64)]:
            self.invalid(dict(self.observation, **{key: value}))
        revised = copy.deepcopy(self.snapshot)
        revised['projects'][0]['items'][0].update(record_sha256='e' * 64, changed=True)
        row = self.read(revised)['projects'][0]['items'][0]
        self.assertEqual(row['draft']['state'], 'unavailable')
        self.assertEqual(row['draft_observation']['state'], 'unavailable')
        del revised['projects'][0]['items'][0]['draft']
        self.assertEqual(self.read(revised)['projects'][0]['items'][0]['draft_observation']['state'], 'unavailable')

    def test_stage_order_roles_and_reports_are_fixed(self):
        for index, key, invalid in [(0, 'id', True), (1, 'id', 2), (0, 'title', 'Run the code'),
                                     (2, 'role', 'Builder'), (0, 'required_reports', ['TEST_EVIDENCE.md']),
                                     (1, 'objective', 'x' * 2049), (2, 'objective', '')]:
            value = copy.deepcopy(self.observation)
            value['stages'][index][key] = invalid
            self.invalid(value)
        value = copy.deepcopy(self.observation)
        value['stages'].reverse()
        self.invalid(value)

    def test_unknown_saved_state_does_not_invent_stage_zero(self):
        value = dict(self.observation, state_verified=False, start_status='needs_review')
        del value['saved_status'], value['current_stage']
        inbox = self.read(self.changed_observation(value))
        row = inbox['projects'][0]['items'][0]['draft_observation']
        self.assertEqual(row['state'], 'reported')
        self.assertNotIn('current_stage', row)
        self.assertIn('Saved progress unknown', self.project_status(inbox)['next_actions'][0]['detail'])
        self.invalid(dict(value, current_stage=0))
        self.invalid(dict(value, saved_status=None))
        self.invalid(dict(value, completed_stage_ids=[0]))
        self.invalid(dict(value, start_status='awaiting_start'))

    def test_saved_progress_requires_consistent_ordered_prefix_and_completion_state(self):
        for patch_value in [dict(current_stage=True), dict(current_stage=4), dict(current_stage=1),
                            dict(completed_stage_ids=[True]), dict(completed_stage_ids=[1]),
                            dict(completed_stage_ids=[0, 0]), dict(saved_status='completed'),
                            dict(current_stage=3, completed_stage_ids=[0, 1, 2])]:
            self.invalid(dict(self.observation, **patch_value))
        for status in ('idle', 'paused', 'stopped', 'failed'):
            value = dict(self.observation, saved_status=status, current_stage=1, completed_stage_ids=[0])
            self.assertEqual(self.read(self.changed_observation(value))['projects'][0]['items'][0]['draft_observation']['state'], 'reported')

    def test_start_status_relationships_never_turn_saved_running_into_live_work(self):
        self.invalid(dict(self.observation, start_status='running'))
        self.invalid(dict(self.observation, start_status='completed'))
        self.invalid(dict(self.observation, start_status='queued', saved_status='running'))
        for start in ('needs_review', 'worker_offline', 'worker_busy', 'unavailable', 'running'):
            value = dict(self.observation, saved_status='running', start_status=start)
            result = self.project_status(self.read(self.changed_observation(value)))
            self.assertEqual(result['suggestion_drafts']['items'][0]['draft_observation']['state'], 'reported')
            self.assertEqual(result['current_work'], [])
            self.assertIn('reported running', result['next_actions'][0]['detail'])

    def test_completed_is_saved_report_not_acceptance_and_blockers_are_preserved(self):
        for start in ('completed', 'needs_review', 'unavailable'):
            value = dict(self.observation, saved_status='completed', current_stage=3,
                         completed_stage_ids=[0, 1, 2], start_status=start)
            projected = self.project_status(self.read(self.changed_observation(value)))
            self.assertIn('completion is not independently verified', projected['next_actions'][0]['detail'])
            self.assertFalse(projected['suggestion_drafts']['accepted'])
            self.assertFalse(projected['suggestion_drafts']['executable'])

    def test_redacts_controls_and_secrets_before_bounded_projection(self):
        value = copy.deepcopy(self.observation)
        value['start_detail'] = 'session_token=private-observation-value\x1b[31m\nNeeds review.'
        value['stages'][0]['objective'] = '-----BEGIN PRIVATE KEY-----\nprivate-plan-value\n-----END PRIVATE KEY-----'
        inbox = self.read(self.changed_observation(value))
        row = inbox['projects'][0]['items'][0]['draft_observation']
        self.assertEqual(row['state'], 'reported')
        text = json.dumps(self.project_status(inbox))
        for secret in ('private-observation-value', 'private-plan-value', '\\u001b'):
            self.assertNotIn(secret, text)
        self.assertLessEqual(len(row['start_detail'].encode('utf-8')), 512)

    def test_project_projection_keeps_reviewed_excludes_dismissed_and_bounds_references(self):
        value = copy.deepcopy(self.snapshot)
        items = []
        for index in range(10):
            item = copy.deepcopy(self.item)
            item['id'] = 'list-proposal:' + format(index, '064x')
            item['draft']['source_proposal_id'] = item['id']
            item['review_state'] = 'dismissed' if index == 9 else 'reviewed'
            item['reviewed_at'] = self.now.isoformat()
            items.append(item)
        value['projects'][0]['items'] = items
        value['counts'] = dict(pending=0, reviewed=9, dismissed=1)
        value['retained_decisions'] = 10
        result = self.project_status(self.read(value))
        plans = result['suggestion_drafts']
        self.assertEqual((plans['displayed'], plans['omitted']), (6, 3))
        self.assertEqual(result['next_actions'], [])
        self.assertTrue(all(item['review_state'] == 'reviewed' for item in plans['items']))
        self.assertEqual(plans['project_path'], str(self.project))

    def test_unknown_project_or_inbox_never_falls_back_to_plan_or_old_shelf(self):
        for inbox in (unavailable_inbox(), dict(self.read(), projects=[])):
            result = self.project_status(inbox)
            self.assertNotIn('suggestion_drafts', result)
            self.assertEqual(result['next_actions'], [])
            self.assertEqual(result['sources'][0]['state'], 'unavailable')

    def test_existing_mcp_keeps_worker_status_and_counts_when_observation_is_invalid(self):
        from list_kist_mcp import status
        worker = {'state': 'idle', 'attention_required': True, 'accepted': False, 'executable': False}
        for observation in (self.observation, dict(self.observation, accepted=True)):
            inbox = self.read(self.changed_observation(observation))
            with patch('file_memory_suggestion_inbox.suggestion_inbox_status', return_value=inbox) as reader, \
                    patch('file_memory_worker_observation.worker_observation_status', return_value=worker), \
                    patch('subprocess.Popen', side_effect=AssertionError('No new process')):
                result = status(self.home / 'missing-catalog', observation_home=self.home)
            reader.assert_called_once_with(home=self.home)
            self.assertEqual(result['worker_observation'], worker)
            self.assertEqual(result['suggestion_inbox']['counts']['pending'], 1)
            self.assertEqual(result['suggestion_inbox']['projects'][0]['items'][0]['draft']['state'], 'prepared')
            self.assertFalse((self.home / 'missing-catalog').exists())


if __name__ == '__main__':
    unittest.main()
