import os
import re
import ssl
import base64
from urllib.parse import urlparse, unquote
import httpx

ARK_URL = 'https://ark.cn-beijing.volces.com/api/v3/images/generations'

class SeedreamError(RuntimeError):
    def __init__(self, diagnostics):
        super().__init__('Seedream image generation failed')
        self.diagnostics = diagnostics

def safe_identifier(value, secrets=(), request_values=()):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_.:-]{1,128}', value):
        return None
    if any(secret and secret in value for secret in secrets) or value.lower().startswith(('bearer', 'ark-', 'sk-')):
        return None
    if re.search(r'authorization|password|api[_-]?key|access[_-]?token|signature', value, re.I):
        return None
    # Identifiers can also contain echoed prompt fragments or extracted image data.
    fragments = [value, *re.findall(r'[A-Za-z0-9_-]{8,}', value)]
    for raw in request_values:
        if not isinstance(raw, str):
            continue
        text = unquote(raw)
        if value == raw or any(len(part) >= 8 and part in text for part in fragments):
            return None
    # Encoded text is not a safe diagnostic identifier. Preserve ordinary IDs,
    # but omit Base64 that decodes to readable content (including hidden secrets).
    if len(value) >= 16 and re.fullmatch(r'[A-Za-z0-9_-]+', value):
        try:
            decoded = base64.b64decode(value + '=' * (-len(value) % 4), altchars=b'-_', validate=True).decode('utf-8')
            if decoded and all(c.isprintable() for c in decoded):
                return None
        except (ValueError, UnicodeError):
            pass
    return value

def safe_vendor_message(value, secrets=()):
    """Fail closed: only retain whole, non-user-specific diagnostic sentences.

    Regex removal alone cannot reliably distinguish customer text from an error.
    Unrecognized messages are omitted rather than partially leaking an echo.
    """
    omitted = dict(vendor_message_safe=None, vendor_message_redacted=False, message_omitted=True)
    if not isinstance(value, str) or not value.strip():
        return omitted
    omitted['vendor_message_redacted'] = True
    if len(value) > 1024 or any(s and s in value for s in secrets):
        return omitted
    text = value.strip()
    allowed = {
        'access denied.', 'permission denied.', 'forbidden.',
        'you do not have permission to access this model.',
        'the api key does not have permission to access the requested model.',
        'the model has not been activated.', 'the requested model is not available.',
        'the account is not authorized to access this model.',
        'your account is not authorized to access this resource.',
        'the api key is invalid.', 'the api key has expired.',
        'insufficient permissions.', 'insufficient balance.',
        '请求被拒绝。', '无权访问该模型。', '模型尚未开通。', '账户余额不足。',
    }
    if text.lower() not in allowed:
        return omitted
    return dict(vendor_message_safe=text, vendor_message_redacted=text != value, message_omitted=False)


def failure_diagnostics(exc, response=None, *, secrets=(), request_values=(), model_id=None, api_key_present=False):
    """Retain validated structured fields, never raw response/request bodies."""
    result = dict(http_status=None, error_code=None, request_id=None,
                  vendor_error_code=None, vendor_message_safe=None,
                  vendor_message_redacted=False, message_omitted=True,
                  model_id=safe_identifier(model_id, secrets),
                  endpoint_hostname=urlparse(ARK_URL).hostname,
                  api_key_present=bool(api_key_present), auth_scheme='Bearer',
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
        metadata = payload.get('ResponseMetadata')
        metadata = metadata if isinstance(metadata, dict) else {}
        errors = []
        for candidate in (payload.get('error'), payload.get('Error'), metadata.get('Error'), payload):
            if isinstance(candidate, dict):
                errors.append(candidate)
            elif isinstance(candidate, list):
                errors.extend(item for item in candidate if isinstance(item, dict))
        # Select one coherent error object, not code/message from different errors.
        error = next((item for item in errors if safe_identifier(
            item.get('code') or item.get('Code'), secrets, request_values)), errors[0] if errors else {})
        code = error.get('code') or error.get('Code')
        result['vendor_error_code'] = result['error_code'] = safe_identifier(code, secrets, request_values)
        result['vendor_error_code_omitted'] = bool(code) and result['vendor_error_code'] is None
        result.update(safe_vendor_message(error.get('message') or error.get('Message'), (*secrets, *request_values)))
        headers = getattr(response, 'headers', {})
        candidates = (headers.get('x-request-id'), headers.get('x-tt-logid'),
                      payload.get('request_id'), payload.get('RequestId'),
                      error.get('request_id'), error.get('RequestId'), metadata.get('RequestId'))
        result['request_id'] = next((safe_identifier(v, secrets, request_values) for v in candidates
                                     if safe_identifier(v, secrets, request_values)), None)
        result['request_id_omitted'] = any(bool(v) for v in candidates) and result['request_id'] is None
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
            raise SeedreamError(failure_diagnostics(
                exc, response, secrets=(key,), request_values=(prompt, *references),
                model_id=self.model, api_key_present=bool(key))) from None
