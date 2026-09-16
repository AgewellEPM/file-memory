"""Display-only validation of the inbox's optional mission draft reference.

No referenced packet is opened. Preparation metadata cannot establish worker
admission, task execution, completion, or permission to perform the suggestion.
"""
from pathlib import Path
import re

from file_memory_autopilot import _date, _text

_PROFILE = 'list-investigation-v1'
_COMMON = {'state', 'profile', 'detail', 'source_project_id', 'source_proposal_id',
           'source_record_sha256', 'accepted', 'executable'}
_REFERENCES = {'mission_id', 'packet', 'goal_digest', 'prepared_at'}
_MISSION = re.compile(r'APP-[0-9A-F]{8}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{4}-[0-9A-F]{12}\Z')
_SHA = re.compile(r'[0-9a-f]{64}\Z')
_ISO = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})\Z')


def normalize_draft(value, *, project_id, proposal_id, record_sha256, now, mission_root):
    """Malformed optional data stays unavailable without discarding review marks."""
    binding = {'source_project_id': project_id, 'source_proposal_id': proposal_id,
               'source_record_sha256': record_sha256}
    failure = dict(binding, state='unavailable', profile=_PROFILE, accepted=False, executable=False,
                   detail='Draft metadata is unavailable or does not match this suggestion revision.')
    if (not isinstance(value, dict) or not _COMMON <= set(value) or set(value) - _COMMON - _REFERENCES
            or value['profile'] != _PROFILE or value['accepted'] is not False or value['executable'] is not False
            or not isinstance(value['state'], str) or value['state'] not in {'prepared', 'needs_review', 'unavailable'}
            or any(value[key] != expected for key, expected in binding.items())
            or not isinstance(value['detail'], str) or not value['detail']):
        return failure
    try:
        if len(value['detail'].encode('utf-8')) > 512:
            return failure
    except UnicodeError:
        return failure
    expected = (set() if value['state'] == 'unavailable' else _REFERENCES if value['state'] == 'prepared'
                else _REFERENCES - {'prepared_at'})
    if set(value) & _REFERENCES != expected:
        return failure
    if expected:
        mission = value['mission_id']
        packet = value['packet']
        root = str(mission_root)
        if (not isinstance(mission, str) or not _MISSION.fullmatch(mission)
                or not isinstance(packet, str) or packet != root + '/' + mission
                or not Path(root).is_absolute() or '..' in Path(root).parts
                or not isinstance(value['goal_digest'], str) or not _SHA.fullmatch(value['goal_digest'])):
            return failure
        try:
            if len(packet.encode('utf-8')) > 4096:
                return failure
        except UnicodeError:
            return failure
    if value['state'] == 'prepared':
        wire = value['prepared_at']
        at = _date(wire) if isinstance(wire, str) and _ISO.fullmatch(wire) else None
        if at is None or at > now:
            return failure
    return dict(value, detail=_text(value['detail'], 512))
