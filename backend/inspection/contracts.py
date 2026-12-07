"""Strict, storage-free visual observation contract. Never interprets text as code."""

from dataclasses import dataclass
import json
import re

from .rules import RULES, required_checks

SCHEMA_VERSION = 'photography_director.report.v2-draft'
QUALITY_STATUSES = frozenset({'PASS', 'WARNING', 'FAIL', 'REVIEW'})
EXECUTION_STATUSES = frozenset({'PENDING', 'RUNNING', 'COMPLETED', 'ERROR'})
CONFIDENCE_LEVELS = frozenset({'HIGH', 'MEDIUM', 'LOW', 'UNKNOWN'})
SOURCE_IDS = frozenset({'original_front', 'original_back', 'fashion_analysis', 'garment_lock',
                       'photography_plan', 'model_reference', 'executed_prompts', 'selection',
                       'image_1', 'image_2', 'image_3', 'image_4'})


class InspectionContractError(ValueError):
    """Fixed error codes only; callers must not log raw model responses."""


def require(condition, code):
    if not condition:
        raise InspectionContractError(code)


def text(value, limit=2000):
    require(type(value) is str and 0 < len(value.strip()) <= limit, 'INVALID_TEXT')
    return value


def identifier(value):
    require(type(value) is str and re.fullmatch(r'[A-Za-z0-9_-]{1,128}', value) is not None, 'INVALID_IDENTIFIER')
    return value


@dataclass(frozen=True)
class Evidence:
    source_id: str
    detail: str
    visible: bool

    @classmethod
    def from_dict(cls, raw):
        require(type(raw) is dict and set(raw) == {'source_id', 'detail', 'visible'}, 'INVALID_EVIDENCE_FIELDS')
        require(type(raw['source_id']) is str and raw['source_id'] in SOURCE_IDS, 'INVALID_EVIDENCE_SOURCE')
        require(type(raw['visible']) is bool, 'INVALID_VISIBILITY')
        return cls(raw['source_id'], text(raw['detail']), raw['visible'])

    def to_dict(self):
        return {'source_id': self.source_id, 'detail': self.detail, 'visible': self.visible}


@dataclass(frozen=True)
class Observation:
    rule_id: str
    image_indexes: tuple
    outcome: str
    severity: str
    confidence_level: str
    evidence: tuple
    location: str
    location_uncertain: bool
    reason: str

    @classmethod
    def from_dict(cls, raw):
        fields = {'rule_id', 'image_indexes', 'outcome', 'severity', 'confidence_level',
                  'evidence', 'location', 'location_uncertain', 'reason'}
        require(type(raw) is dict and set(raw) == fields, 'INVALID_OBSERVATION_FIELDS')
        key = raw['rule_id']
        require(type(key) is str and key in RULES, 'UNKNOWN_RULE')
        indexes = raw['image_indexes']
        require(type(indexes) is list and all(type(i) is int and 1 <= i <= 4 for i in indexes), 'INVALID_IMAGE_INDEXES')
        require(len(set(indexes)) == len(indexes), 'DUPLICATE_IMAGE_INDEX')
        require(len(indexes) == 1 if RULES[key].scope == 'IMAGE' else set(indexes) == {1, 2, 3, 4}, 'INVALID_RULE_SCOPE')
        for field, allowed in (
            ('outcome', {'MATCH', 'MISMATCH', 'UNVERIFIABLE'}),
            ('severity', {'CRITICAL', 'MAJOR', 'MINOR', 'INFO'}),
            ('confidence_level', CONFIDENCE_LEVELS),
        ):
            require(type(raw[field]) is str and raw[field] in allowed, 'INVALID_' + field.upper())
        require(type(raw['location_uncertain']) is bool, 'INVALID_LOCATION_UNCERTAINTY')
        require(type(raw['evidence']) is list and len(raw['evidence']) <= 16, 'INVALID_EVIDENCE_LIST')
        require(raw['outcome'] != 'MATCH' or raw['severity'] == 'INFO', 'MATCH_WITH_ISSUE_SEVERITY')
        require(raw['outcome'] != 'MISMATCH' or raw['severity'] != 'INFO', 'MISMATCH_WITHOUT_SEVERITY')
        return cls(key, tuple(sorted(indexes)), raw['outcome'], raw['severity'], raw['confidence_level'],
                   tuple(Evidence.from_dict(e) for e in raw['evidence']), text(raw['location'], 300),
                   raw['location_uncertain'], text(raw['reason']))


def parse_observations(payload):
    require(type(payload) is dict and set(payload) == {'observations'}, 'INVALID_RESPONSE_FIELDS')
    rows = payload['observations']
    require(type(rows) is list and len(rows) <= len(required_checks()), 'INVALID_OBSERVATION_COUNT')
    observations = tuple(Observation.from_dict(row) for row in rows)
    keys = [(o.rule_id, o.image_indexes) for o in observations]
    require(len(keys) == len(set(keys)), 'DUPLICATE_OBSERVATION')
    return observations


def execution_record(inspection_id, generation_id, status, *, report=None, error_code=None):
    """Contract for the future backend service; no DB or task transitions here."""
    identifier(inspection_id); identifier(generation_id)
    require(type(status) is str and status in EXECUTION_STATUSES, 'INVALID_EXECUTION_STATUS')
    if status == 'COMPLETED':
        require(type(report) is dict and report.get('inspection_id') == inspection_id and
                report.get('generation_id') == generation_id and report.get('inspection_status') == 'COMPLETED' and
                report.get('schema_version') == SCHEMA_VERSION and type(report.get('overall_status')) is str and
                report.get('overall_status') in QUALITY_STATUSES,
                'INVALID_COMPLETED_REPORT')
        require(error_code is None, 'COMPLETED_WITH_ERROR')
        images = report.get('image_results')
        cross = report.get('cross_image_results')
        require(type(images) is list and len(images) == 4 and
                all(type(row) is dict and type(row.get('image_index')) is int for row in images) and
                {row['image_index'] for row in images} == {1, 2, 3, 4} and
                type(cross) is list and len(cross) == 9, 'INCOMPLETE_COMPLETED_REPORT')
        require(type(report.get('manual_review_required')) is bool and
                type(report.get('detected_issues')) is list, 'INVALID_COMPLETED_REPORT')
    else:
        require(report is None, 'QUALITY_BEFORE_COMPLETION')
        if status == 'ERROR':
            require(type(error_code) is str and error_code in {'PROVIDER_TIMEOUT', 'INVALID_RESPONSE',
                    'ASSET_UNAVAILABLE', 'STORAGE_ERROR', 'CANCELLED', 'INSPECTION_DISABLED',
                    'PROVIDER_CONFIG', 'PROVIDER_ERROR', 'INPUT_TOO_LARGE'}, 'INVALID_ERROR_CODE')
        else:
            require(error_code is None, 'ERROR_BEFORE_FAILURE')
    return {'inspection_id': inspection_id, 'generation_id': generation_id, 'inspection_status': status,
            'overall_status': report['overall_status'] if report else None,
            'report': json.loads(json.dumps(report, ensure_ascii=False)) if report else None,
            'error_code': error_code}
