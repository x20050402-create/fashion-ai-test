"""Local V2 planner. Reuses Qwen configuration/transport conventions; never Coze."""
import json
from pathlib import Path
import httpx
from .qwen_marketing import QwenMarketingProvider, _chat_completions_url, _request_headers, _extract_response_content

PLAN_FIELDS = ('shoot_theme', 'background_prompt', 'image_1_prompt', 'image_2_prompt', 'image_3_prompt', 'image_4_prompt')
V2_PROMPT = Path(__file__).resolve().parents[1] / 'prompts' / 'four_image_v2.txt'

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
            'response_format': {'type': 'json_object'}}
        try:
            kwargs = dict(headers=_request_headers(client._api_key()), json=body)
            url = _chat_completions_url(client._base_url())
            if client.http_client is not None:
                response = await client.http_client.post(url, **kwargs)
            else:
                async with httpx.AsyncClient(**client._http_client_kwargs()) as http:
                    response = await http.post(url, **kwargs)
            response.raise_for_status()
            return parse_plan(_extract_response_content(response.json()))
        except Exception:
            # Do not propagate response bodies, signed URLs or authorization headers.
            raise ValueError('Four-image planning failed') from None
