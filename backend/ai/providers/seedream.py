import os
import re
import ssl
from urllib.parse import urlparse
import httpx

ARK_URL = 'https://ark.cn-beijing.volces.com/api/v3/images/generations'

class SeedreamError(RuntimeError):
    def __init__(self, diagnostics):
        super().__init__('Seedream image generation failed')
        self.diagnostics = diagnostics

def safe_identifier(value, secrets=()):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value):
        return None
    if any(secret and secret in value for secret in secrets) or value.lower().startswith(('bearer', 'ark-', 'sk-')):
        return None
    return value

def failure_diagnostics(exc, response=None, *, secrets=()):
    """Never retain upstream free text: it can echo prompts, keys or image data."""
    result = dict(http_status=None, error_code=None, request_id=None,
                  failure_stage='client', error_message='客户端处理失败；未记录敏感异常原文。')
    chain, current = [], exc
    while current is not None and len(chain) < 8 and all(current is not e for e in chain):
        chain.append(current)
        current = current.__cause__ or current.__context__
    if any(isinstance(e, ssl.SSLCertVerificationError) or 'CERTIFICATE_VERIFY_FAILED' in str(e) for e in chain):
        result.update(failure_stage='tls', error_message='TLS 证书验证失败；尚未获得可用 API 响应。')
    elif isinstance(exc, httpx.TimeoutException):
        result.update(failure_stage='timeout', error_message='HTTP 请求超时；不能据此确认服务端是否已执行。')
    elif isinstance(exc, httpx.ConnectError):
        result.update(failure_stage='connection', error_message='连接失败；需检查 DNS、网络连接或 TLS，未记录异常原文。')
    elif isinstance(exc, httpx.RequestError):
        result.update(failure_stage='transport', error_message='HTTP 传输失败，未获得完整响应。')
    if response is not None:
        result['http_status'] = response.status_code
        result['failure_stage'] = 'http' if response.status_code >= 400 else 'response'
        descriptions = {400: '请求参数被拒绝。', 401: '鉴权失败。', 403: '访问被拒绝。',
                        404: '请求的资源不存在或不可用。', 429: '请求受到限流或配额限制。'}
        result['error_message'] = descriptions.get(response.status_code, 'API 错误或响应结构不符合单图结果要求。')
        payload = {}
        try:
            payload = response.json()
        except ValueError:
            pass
        if not isinstance(payload, dict):
            payload = {}
        error = payload.get('error')
        if isinstance(error, dict):
            result['error_code'] = safe_identifier(error.get('code'), secrets)
        headers = getattr(response, 'headers', {})
        result['request_id'] = safe_identifier(
            headers.get('x-request-id') or headers.get('x-tt-logid') or
            payload.get('request_id') or (error.get('request_id') if isinstance(error, dict) else None), secrets)
    return result

class SeedreamProvider:
    def __init__(self, *, http_client=None, api_key=None, model=None, size=None):
        self.http_client = http_client
        self.api_key = api_key
        self.model = model or os.getenv('SEEDREAM_MODEL', 'doubao-seedream-5-0-flash-260915')
        self.size = size or os.getenv('SEEDREAM_SIZE', '1728x2304')

    async def generate_image(self, prompt, references, *, size=None, watermark=True):
        key = self.api_key if self.api_key is not None else os.getenv('ARK_API_KEY', '')
        if not key or not references:
            raise ValueError('Seedream credentials/references are missing')
        body = dict(model=self.model, prompt=prompt, image=list(references),
                    size=size or self.size, response_format='url', stream=False, watermark=watermark)
        response = None
        try:
            kwargs = dict(json=body, headers={'Authorization': f'Bearer {key}'})
            if self.http_client is not None:
                response = await self.http_client.post(ARK_URL, **kwargs)
            else:
                async with httpx.AsyncClient(timeout=300, trust_env=False) as client:
                    response = await client.post(ARK_URL, **kwargs)
            response.raise_for_status()
            payload = response.json()
            data = payload.get('data')
            if payload.get('error') or not isinstance(data, list) or len(data) != 1:
                raise ValueError('Expected one generated image')
            url = data[0].get('url', '')
            parsed = urlparse(url)
            if parsed.scheme != 'https' or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError('Invalid generated image URL')
            return url
        except Exception as exc:
            raise SeedreamError(failure_diagnostics(exc, response, secrets=(key,))) from None
