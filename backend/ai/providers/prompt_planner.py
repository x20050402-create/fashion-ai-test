"""Local V2 planner. Reuses Qwen configuration/transport conventions."""
import json
import logging
from pathlib import Path
import httpx
from .qwen_marketing import QwenMarketingProvider, _chat_completions_url, _request_headers, _extract_response_content
from .seedream import safe_identifier

PLAN_FIELDS = ('shoot_theme', 'background_prompt', 'image_1_prompt', 'image_2_prompt', 'image_3_prompt', 'image_4_prompt')
PLAN_RESPONSE_FORMAT = {
    'type': 'json_schema',
    'json_schema': {
        'name': 'four_image_plan',
        'strict': True,
        'schema': {
            'type': 'object',
            'properties': {field: {'type': 'string', 'minLength': 1} for field in PLAN_FIELDS},
            'required': list(PLAN_FIELDS),
            'additionalProperties': False,
        },
    },
}
V2_PROMPT = Path(__file__).resolve().parents[1] / 'prompts' / 'four_image_v2.txt'
logger = logging.getLogger(__name__)

def parse_plan(content: str) -> dict[str, str]:
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError('Duplicate planner JSON field')
            result[key] = value
        return result
    value = json.loads(content, object_pairs_hook=unique_object)
    if not isinstance(value, dict) or set(value) != set(PLAN_FIELDS):
        raise ValueError('Planner must return exactly six fields')
    if any(not isinstance(v, str) or not v.strip() for v in value.values()):
        raise ValueError('Planner fields must be non-empty strings')
    return value

class FourImagePromptPlanner:
    def __init__(self, client=None):
        self.client = client or QwenMarketingProvider()

    async def plan(self, context):
        client = self.client
        body = {'model': client._model(), 'messages': [
            {'role': 'system', 'content': V2_PROMPT.read_text(encoding='utf-8')},
            {'role': 'user', 'content': json.dumps(context, ensure_ascii=False)}],
            'temperature': 0.2, 'enable_thinking': False,
            'response_format': PLAN_RESPONSE_FORMAT}
        response = None
        api_key = None
        try:
            api_key = client._api_key()
            kwargs = dict(headers=_request_headers(api_key), json=body)
            url = _chat_completions_url(client._base_url())
            if client.http_client is not None:
                response = await client.http_client.post(url, **kwargs)
            else:
                async with httpx.AsyncClient(**client._http_client_kwargs()) as http:
                    response = await http.post(url, **kwargs)
            response.raise_for_status()
            return parse_plan(_extract_response_content(response.json()))
        except Exception as exc:
            status = response.status_code if response is not None else None
            error_code = None
            if response is not None and status >= 400:
                try:
                    payload = response.json()
                    if isinstance(payload, dict):
                        error = payload.get('error')
                        error = error if isinstance(error, dict) else payload
                        error_code = safe_identifier(error.get('code'), secrets=(api_key,))
                except Exception:
                    # Diagnostic parsing must never replace the original failure.
                    pass
            failure_stage = ('timeout' if isinstance(exc, httpx.TimeoutException) else
                             'transport' if isinstance(exc, httpx.RequestError) else
                             'http' if status is not None and status >= 400 else
                             'response' if response is not None else 'configuration')
            validation_error = str(exc) if type(exc) is ValueError and str(exc) in (
                'Duplicate planner JSON field',
                'Planner must return exactly six fields',
                'Planner fields must be non-empty strings',
            ) else None
            # Never log exception text, response bodies, URLs, prompts, or credentials.
            logger.warning('Qwen planning failed: model=%s failure_stage=%s exception_type=%s http_status=%s vendor_error_code=%s validation_error=%s',
                           safe_identifier(body['model'], secrets=(api_key,)),
                           failure_stage, type(exc).__name__, status, error_code, validation_error)
            raise ValueError('Four-image planning failed') from None
