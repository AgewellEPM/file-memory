"""Bounded advisory plan/progress metadata from the existing inbox status read.

No packet, process, report or worker journal is opened here. Saved progress and
the producer's waiting reason never grant Start, acceptance or completion.
"""
import re

from file_memory_autopilot import _date, _text

_ISO = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})\Z')
_REQUIRED = {'schema_version', 'mission_id', 'goal_digest', 'packet', 'observed_at', 'stages',
             'state_verified', 'completed_stage_ids', 'start_status', 'start_detail',
             'execution_preflight', 'accepted', 'executable'}
_PROGRESS = {'saved_status', 'current_stage'}
_STATUSES = {'idle', 'preflighting', 'running', 'pausing', 'paused', 'stopping', 'stopped', 'completed', 'failed'}
_START = {'unavailable', 'needs_review', 'worker_offline', 'worker_busy', 'queued', 'running',
          'completed', 'awaiting_start'}
STAGE_SHAPES = (
    ('Inspect the suggested work', 'Planner', ['PLAN.md', 'HANDOFF.md']),
    ('Assess the evidence', 'Architect', ['REVIEW.md', 'HANDOFF.md']),
    ('Propose the next action', 'Planner', ['ACTION_PLAN.md', 'HANDOFF.md']),
)


def unavailable_observation():
    return {'schema_version': 1, 'state': 'unavailable',
            'detail': 'The plan observation is unavailable. Saved progress and Start status are unknown.',
            'accepted': False, 'executable': False}


def _bounded(value, maximum):
    if not isinstance(value, str) or not value:
        return False
    try:
        return len(value.encode('utf-8')) <= maximum
    except UnicodeError:
        return False


def _safe(value, maximum):
    return _text(value, maximum).encode('utf-8')[:maximum].decode('utf-8', errors='ignore')


def normalize_observation(value, *, draft, generated_at, now):
    """Localize invalid optional metadata; the separately verified draft survives."""
    failed = unavailable_observation()
    if (not isinstance(draft, dict) or draft.get('state') != 'prepared'
            or not isinstance(value, dict) or not _REQUIRED <= set(value)
            or set(value) - _REQUIRED - _PROGRESS
            or type(value['schema_version']) is not int or value['schema_version'] != 1
            or value['accepted'] is not False or value['executable'] is not False
            or value['execution_preflight'] != 'not_checked'
            or any(value[key] != draft.get(key) for key in ('mission_id', 'goal_digest', 'packet'))
            or type(value['state_verified']) is not bool
            or not isinstance(value['start_status'], str) or value['start_status'] not in _START
            or not _bounded(value['start_detail'], 512)):
        return failed
    wire = value['observed_at']
    observed = _date(wire) if isinstance(wire, str) and _ISO.fullmatch(wire) else None
    generated = _date(generated_at)
    if (observed is None or generated is None or not observed <= generated <= now
            or not 0 <= (now - observed).total_seconds() <= 60):
        return failed
    stages = value['stages']
    if not isinstance(stages, list) or len(stages) != 3:
        return failed
    safe_stages = []
    for index, (stage, shape) in enumerate(zip(stages, STAGE_SHAPES)):
        title, role, reports = shape
        if (not isinstance(stage, dict) or set(stage) != {'id', 'title', 'role', 'objective', 'required_reports'}
                or type(stage['id']) is not int or stage['id'] != index or stage['title'] != title
                or stage['role'] != role or stage['required_reports'] != reports
                or not _bounded(stage['objective'], 2048)):
            return failed
        safe_stages.append(dict(stage, objective=_safe(stage['objective'], 2048)))
    completed = value['completed_stage_ids']
    if (not isinstance(completed, list) or len(completed) > 3
            or any(type(stage) is not int or not 0 <= stage <= 2 for stage in completed)
            or completed != list(range(len(completed)))):
        return failed
    if value['state_verified']:
        current, status = value.get('current_stage'), value.get('saved_status')
        if (set(value) & _PROGRESS != _PROGRESS or type(current) is not int or not 0 <= current <= 3
                or not isinstance(status, str) or status not in _STATUSES or completed != list(range(current))
                or (status == 'completed') != (current == 3)):
            return failed
    elif set(value) & _PROGRESS or completed:
        return failed
    start = value['start_status']
    if (not value['state_verified'] and start != 'needs_review'
            or start == 'completed' and value.get('saved_status') != 'completed'
            or start == 'running' and value.get('saved_status') not in {'preflighting', 'running', 'pausing', 'stopping'}
            or start in {'queued', 'awaiting_start'} and value.get('saved_status') not in {'idle', 'paused', 'stopped', 'failed'}):
        return failed
    return dict(value, state='reported', stages=safe_stages, start_detail=_safe(value['start_detail'], 512))


def observation_note(value):
    """Compact next-attention text, never an inferred live task or admission grant."""
    if not isinstance(value, dict) or value.get('state') != 'reported':
        return 'Plan observation unavailable; saved progress and Start status are unknown. '
    note = 'Plan: Inspect → Assess → Propose. Observed status: ' + value['start_detail'] + ' '
    if value['state_verified']:
        current = value['current_stage']
        if current == 3:
            note += 'Saved progress reports all three stages; completion is not independently verified. '
        else:
            note += 'Saved stage {} of 3: {} (reported {}). '.format(
                current + 1, value['stages'][current]['title'], value['saved_status'])
    else:
        note += 'Saved progress unknown. '
    return note + 'Execution preflight has not been checked. '


def project_drafts(project, *, observed_at):
    """Select visible references without losing persisted review decisions."""
    eligible = [item for item in project['items'] if item['review_state'] != 'dismissed'
                and (item.get('draft') or {}).get('state') in {'prepared', 'needs_review'}]
    items = []
    for item in eligible[:6]:
        items.append({'project_id': project['id'], 'proposal_id': item['id'],
                      'record_sha256': item['record_sha256'], 'title': item['title'],
                      'review_state': item['review_state'], 'changed': item['changed'],
                      'draft': item['draft'],
                      'draft_observation': item.get('draft_observation') or unavailable_observation()})
    return {'schema_version': 1, 'authority': 'advisory', 'accepted': False, 'executable': False,
            'observed_at': observed_at, 'project_path': project['path'],
            'displayed': len(items), 'omitted': max(0, len(eligible) - len(items)), 'items': items}
