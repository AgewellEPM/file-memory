"""Adversarial draft metadata fixtures: never open a mission or dispatch work."""
import copy
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from file_memory_config import set_base_dir
from file_memory_suggestion_inbox import validate_inbox, add_project_suggestions


class SuggestionDraftTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.home = Path(self.temporary.name).resolve()
        set_base_dir(self.home / 'metadata')
        self.project = self.home / 'project'
        self.missions = self.home / 'Library/Application Support/BuildRoulette/Missions'
        self.now = datetime(2026, 9, 10, 8, tzinfo=timezone.utc)
        self.mission = 'APP-BCA4BB7C-CFC6-4AFE-86CA-43ECF7A82465'
        self.draft = {'state': 'prepared', 'profile': 'list-investigation-v1',
                      'detail': 'A draft is prepared for this exact suggestion revision.',
                      'source_project_id': 'a' * 64, 'source_proposal_id': 'list-proposal:' + 'b' * 64,
                      'source_record_sha256': 'c' * 64, 'accepted': False, 'executable': False,
                      'mission_id': self.mission, 'packet': str(self.missions / self.mission),
                      'goal_digest': 'd' * 64, 'prepared_at': self.now.isoformat()}
        self.item = {'id': self.draft['source_proposal_id'], 'record_sha256': 'c' * 64,
                     'title': 'Investigate a repeated workflow', 'summary': 'Review one concrete improvement.',
                     'source': 'list://activity/event-1', 'created_at': self.now.isoformat(),
                     'updated_at': self.now.isoformat(), 'review_state': 'pending', 'changed': False,
                     'draft': self.draft}
        self.snapshot = {'schema_version': 1, 'kind': 'build-roulette-suggestion-inbox',
                         'authority': 'advisory', 'executable': False, 'accepted': False,
                         'generated_at': self.now.isoformat(), 'counts': {'pending': 1, 'reviewed': 0, 'dismissed': 0},
                         'unavailable_projects': 0, 'retained_decisions': 0,
                         'projects': [{'id': 'a' * 64, 'path': str(self.project), 'state': 'available',
                                       'detail': 'Advisory inbox.', 'items': [self.item]}]}

    def read(self, value=None, *, now=None):
        return validate_inbox(value or self.snapshot, now=now or self.now, mission_root=self.missions)

    def with_draft(self, draft):
        value = copy.deepcopy(self.snapshot)
        value['projects'][0]['items'][0]['draft'] = draft
        return value

    def invalid_draft(self, draft):
        result = self.read(self.with_draft(draft))
        self.assertEqual(result['state'], 'available')
        self.assertEqual(result['counts'], self.snapshot['counts'])
        row = result['projects'][0]['items'][0]
        self.assertEqual(row['review_state'], 'pending')
        self.assertEqual(row['draft']['state'], 'unavailable')
        for key in ('mission_id', 'packet', 'goal_digest', 'prepared_at'):
            self.assertNotIn(key, row['draft'])
        self.assertFalse(row['draft']['accepted'])
        self.assertFalse(row['draft']['executable'])

    def test_prepared_reference_is_display_only_and_does_not_read_packet_or_mutate_inputs(self):
        before = copy.deepcopy(self.snapshot)
        with patch('builtins.open', side_effect=AssertionError('Do not read any packet')), \
                patch('pathlib.Path.resolve', side_effect=AssertionError('Paths are metadata only')), \
                patch('subprocess.Popen', side_effect=AssertionError('Do not start work')):
            result = self.read()
        self.assertEqual(result['projects'][0]['items'][0]['draft'], self.draft)
        self.assertFalse(result['accepted'])
        self.assertFalse(result['executable'])
        self.assertEqual(before, self.snapshot)

    def test_old_missing_draft_is_no_information_not_an_invented_state(self):
        value = copy.deepcopy(self.snapshot)
        del value['projects'][0]['items'][0]['draft']
        result = self.read(value)
        self.assertNotIn('draft', result['projects'][0]['items'][0])
        projected = {'sources': [], 'next_actions': []}
        with patch('file_memory_suggestion_inbox.suggestion_inbox_status', return_value=result):
            add_project_suggestions(self.project, self.now, projected, home=self.home)
        self.assertNotIn('draft', projected['sources'][0]['detail'].lower())
        self.assertNotIn('Draft prepared', projected['next_actions'][0]['detail'])

    def test_unknown_types_flags_profiles_and_extra_fields_are_locally_unavailable(self):
        for key, values in {'state': ['queued', 'running', 'accepted', None, []],
                            'profile': ['application-build', 'list-investigation-v2'],
                            'accepted': [True, 0, None], 'executable': [True, 0, None],
                            'detail': ['', 'x' * 513, None, '\ud800']}.items():
            for value in values:
                with self.subTest(key=key, value=value):
                    self.invalid_draft(dict(self.draft, **{key: value}))
        self.invalid_draft(None)
        self.invalid_draft(dict(self.draft, can_start=True))
        for key in ('state', 'profile', 'detail', 'source_project_id', 'source_proposal_id',
                    'source_record_sha256', 'accepted', 'executable'):
            partial = dict(self.draft)
            del partial[key]
            self.invalid_draft(partial)

    def test_foreign_project_proposal_and_changed_revision_cannot_reuse_old_draft(self):
        for key, value in [('source_project_id', 'e' * 64),
                           ('source_proposal_id', 'list-proposal:' + 'e' * 64),
                           ('source_record_sha256', 'e' * 64)]:
            self.invalid_draft(dict(self.draft, **{key: value}))
        revised = copy.deepcopy(self.snapshot)
        revised['projects'][0]['items'][0].update(record_sha256='f' * 64, changed=True)
        result = self.read(revised)
        self.assertEqual(result['projects'][0]['items'][0]['draft']['state'], 'unavailable')
        self.assertEqual(result['counts']['pending'], 1)

    def test_prepared_requires_all_refs_fixed_root_canonical_app_uuid_and_source_digest(self):
        for key in ('mission_id', 'packet', 'goal_digest', 'prepared_at'):
            partial = dict(self.draft)
            del partial[key]
            self.invalid_draft(partial)
        for key, value in [('mission_id', self.mission.lower()), ('mission_id', 'APP-not-a-uuid'),
                           ('packet', '/tmp/' + self.mission), ('packet', str(self.missions / 'other' / self.mission)),
                           ('packet', str(self.missions) + '/../Missions/' + self.mission),
                           ('packet', str(self.missions / self.mission) + '/'),
                           ('goal_digest', 'D' * 64), ('goal_digest', 'd' * 63),
                           ('prepared_at', self.now.timestamp()),
                           ('prepared_at', (self.now + timedelta(seconds=1)).isoformat())]:
            self.invalid_draft(dict(self.draft, **{key: value}))

    def test_needs_review_has_known_three_refs_and_no_preparation_claim(self):
        draft = dict(self.draft, state='needs_review', detail='Publication has not been verified.')
        del draft['prepared_at']
        result = self.read(self.with_draft(draft))
        self.assertEqual(result['projects'][0]['items'][0]['draft'], draft)
        self.invalid_draft(dict(draft, prepared_at=self.now.isoformat()))
        for key in ('mission_id', 'packet', 'goal_digest'):
            partial = dict(draft)
            del partial[key]
            self.invalid_draft(partial)

    def test_unavailable_carries_no_prepared_refs_or_implicit_read_of_them(self):
        draft = {key: value for key, value in self.draft.items()
                 if key not in {'mission_id', 'packet', 'goal_digest', 'prepared_at'}}
        draft.update(state='unavailable', detail='The recorded draft could not be verified.')
        self.assertEqual(self.read(self.with_draft(draft))['projects'][0]['items'][0]['draft'], draft)
        self.invalid_draft(dict(draft, packet=str(self.missions / self.mission)))

    def test_detail_redacted_and_control_codes_removed_before_output(self):
        draft = dict(self.draft, detail='\x1b[31mpassword: private-draft-value')
        result = self.read(self.with_draft(draft))
        self.assertEqual(result['projects'][0]['items'][0]['draft']['state'], 'prepared')
        self.assertNotIn('private-draft-value', json.dumps(result))
        self.assertNotIn('\\u001b', json.dumps(result))

    def test_stale_snapshot_never_exposes_a_prepared_draft(self):
        result = self.read(now=self.now + timedelta(seconds=31))
        self.assertEqual(result['state'], 'unavailable')
        self.assertEqual(result['projects'], [])

    def test_mcp_preserves_draft_projection_and_worker_status_when_optional_draft_is_invalid(self):
        from list_kist_mcp import status
        worker = {'state': 'idle', 'authority': 'advisory', 'executable': False, 'accepted': False,
                  'attention_required': True}
        for draft, expected in ((self.draft, 'prepared'), (dict(self.draft, source_record_sha256='e' * 64), 'unavailable')):
            inbox = self.read(self.with_draft(draft))
            with patch('file_memory_suggestion_inbox.suggestion_inbox_status', return_value=inbox) as reader, \
                    patch('file_memory_worker_observation.worker_observation_status', return_value=worker), \
                    patch('subprocess.Popen', side_effect=AssertionError('No extra draft process')):
                observed = status(self.home / 'missing-catalog', observation_home=self.home)
            reader.assert_called_once_with(home=self.home)
            self.assertEqual(observed['worker_observation'], worker)
            self.assertEqual(observed['suggestion_inbox']['counts']['pending'], 1)
            self.assertEqual(observed['suggestion_inbox']['projects'][0]['items'][0]['draft']['state'], expected)
            self.assertFalse((self.home / 'missing-catalog').exists())

    def test_annotation_keeps_decisions_separate_and_does_not_create_current_work(self):
        for state in ('prepared', 'needs_review', 'unavailable'):
            draft = dict(self.draft, state=state)
            if state != 'prepared':
                del draft['prepared_at']
            if state == 'unavailable':
                for key in ('mission_id', 'packet', 'goal_digest'):
                    del draft[key]
            inbox = self.read(self.with_draft(draft))
            result = {'sources': [], 'next_actions': [], 'current_work': []}
            with patch('file_memory_suggestion_inbox.suggestion_inbox_status', return_value=inbox) as reader, \
                    patch('subprocess.Popen', side_effect=AssertionError('No additional process')):
                add_project_suggestions(self.project, self.now, result, home=self.home)
            reader.assert_called_once_with(home=self.home)
            self.assertEqual(result['current_work'], [])
            self.assertEqual(result['next_actions'][0]['state'], 'proposed')
            expected = {'prepared': 'Draft prepared — open Build Roulette',
                        'needs_review': 'Draft needs review — open Build Roulette',
                        'unavailable': 'Draft status unavailable'}[state]
            self.assertIn(expected, result['next_actions'][0]['detail'])
            self.assertIn('1 pending; 0 reviewed; 0 dismissed', result['sources'][0]['detail'])
        for state in ('reviewed', 'dismissed'):
            changed = copy.deepcopy(self.snapshot)
            changed['projects'][0]['items'][0].update(review_state=state, reviewed_at=self.now.isoformat())
            changed['counts'] = dict(pending=0, reviewed=int(state == 'reviewed'), dismissed=int(state == 'dismissed'))
            changed['retained_decisions'] = 1
            result = {'sources': [], 'next_actions': []}
            with patch('file_memory_suggestion_inbox.suggestion_inbox_status', return_value=self.read(changed)):
                add_project_suggestions(self.project, self.now, result, home=self.home)
            self.assertEqual(result['next_actions'], [])
            self.assertIn('1 prepared draft(s)', result['sources'][0]['detail'])


if __name__ == '__main__':
    unittest.main()
