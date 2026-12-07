"""Bounded error classification. Never retain free-form provider content."""
import asyncio
import re

from .resources import strict_json

MAX_ERROR_BYTES = 8192
ERROR_READ_SECONDS = 1.0
STATUSES = frozenset({'INVALID_ARGUMENT', 'FAILED_PRECONDITION', 'OUT_OF_RANGE',
    'UNAUTHENTICATED', 'PERMISSION_DENIED', 'NOT_FOUND', 'RESOURCE_EXHAUSTED',
    'INTERNAL', 'UNAVAILABLE', 'DEADLINE_EXCEEDED', 'CANCELLED', 'UNKNOWN',
    'ALREADY_EXISTS', 'ABORTED', 'UNIMPLEMENTED', 'DATA_LOSS'})
FIELDS = ('model', 'contents', 'systemInstruction', 'generationConfig',
          'generationConfig.candidateCount', 'generationConfig.maxOutputTokens',
          'generationConfig.responseMimeType', 'generationConfig.responseJsonSchema',
          'generationConfig.responseSchema', 'generationConfig.thinkingConfig')


def diagnostic(state):
    return {'body_state': state, 'status': 'UNKNOWN', 'category': 'UNCLASSIFIED', 'fields': []}


def _field(value):
    if type(value) is not str:
        return None
    normalized = value.replace('_', '').lower()
    for field in sorted(FIELDS, key=len, reverse=True):
        prefix = field.lower()
        if normalized == prefix or normalized.startswith(prefix + '.') or normalized.startswith(prefix + '['):
            return field  # Only a constant field prefix; never the echoed suffix.
    return None


def classify_error(raw):
    result = diagnostic('PARSED')
    if type(raw) is not dict or type(raw.get('error')) is not dict:
        return diagnostic('INVALID_ENVELOPE')
    error = raw['error']
    status = error.get('status')
    if type(status) is str and status in STATUSES:
        result['status'] = status
    categories = {'INVALID_ARGUMENT': 'INVALID_REQUEST', 'FAILED_PRECONDITION': 'PRECONDITION',
                  'UNAUTHENTICATED': 'AUTHENTICATION', 'PERMISSION_DENIED': 'PERMISSION',
                  'NOT_FOUND': 'NOT_FOUND', 'RESOURCE_EXHAUSTED': 'QUOTA',
                  'UNAVAILABLE': 'SERVICE_UNAVAILABLE', 'INTERNAL': 'SERVICE_INTERNAL'}
    result['category'] = categories.get(result['status'], 'UNCLASSIFIED')
    details = error.get('details')
    if type(details) is list:
        for detail in details[:32]:
            if type(detail) is not dict or detail.get('@type') != 'type.googleapis.com/google.rpc.BadRequest':
                continue
            violations = detail.get('fieldViolations')
            if type(violations) is list:
                for violation in violations[:32]:
                    field = _field(violation.get('field')) if type(violation) is dict else None
                    if field and field not in result['fields']:
                        result['fields'].append(field)
    message = error.get('message')
    if result['status'] == 'INVALID_ARGUMENT' and type(message) is str:
        # These are hints from the supplier's message, not a proven root cause.
        lower = message.lower()
        if ('schema' in lower and any(s in lower for s in
                ('too complex', 'too many states', 'too many nesting', 'complexity', 'exceeds the state'))):
            result['category'] = 'SCHEMA_COMPLEXITY_HINT'
        elif re.search(r'candidate_?count', lower) and any(s in lower for s in
                ('not supported', 'unsupported', 'unknown name')):
            result['category'] = 'UNSUPPORTED_CANDIDATE_COUNT_HINT'
    return result


async def read_error_diagnostic(response):
    if response.headers.get('content-encoding', 'identity').lower() != 'identity':
        return diagnostic('COMPRESSED_SKIPPED')
    declared = response.headers.get('content-length', '')
    if re.fullmatch(r'[0-9]+', declared):
        # Do not convert an unbounded header to an integer. Leading zeros are
        # harmless; the actual streaming limit remains authoritative.
        number = declared.lstrip('0') or '0'
        if len(number) > len(str(MAX_ERROR_BYTES)) or int(number) > MAX_ERROR_BYTES:
            return diagnostic('TOO_LARGE')
    try:
        async with asyncio.timeout(ERROR_READ_SECONDS):
            data = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=1024):
                if len(data) + len(chunk) > MAX_ERROR_BYTES:
                    return diagnostic('TOO_LARGE')
                data.extend(chunk)
        if not data:
            return diagnostic('EMPTY')
        try:
            return classify_error(strict_json(bytes(data)))
        except Exception:
            return diagnostic('INVALID_JSON')
    except TimeoutError:
        return diagnostic('READ_TIMEOUT')
    except Exception:
        return diagnostic('READ_FAILED')
