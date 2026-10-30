import base64
import io
import json
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
from PIL import Image, UnidentifiedImageError

from ..config import (
    get_gemini_api_key,
    get_gemini_http_proxy,
    get_gemini_vision_model_name,
    get_gemini_vision_timeout_seconds,
)
from ..schemas import (
    FASHION_ANALYSIS_FIELDS,
    FashionAnalysis,
    FashionAnalysisSchemaError,
    GenerationImageInput,
)


GEMINI_GENERATE_CONTENT_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
SUPPORTED_IMAGE_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp"}
FASHION_ANALYSIS_SCHEMA_VERSION = "fashion_analysis.v1"
GEMINI_REQUEST_HEADERS = {"Accept-Encoding": "identity"}
GEMINI_API_KEY_HEADER = "x-goog-api-key"

logger = logging.getLogger(__name__)


class GeminiVisionError(RuntimeError):
    def __init__(
        self,
        message: str,
        *,
        error_type: str,
        http_status: int | None = None,
        raw_error: str = "",
    ) -> None:
        super().__init__(message)
        self.error_type = error_type
        self.http_status = http_status
        self.raw_error = raw_error


class GeminiVisionConfigError(GeminiVisionError):
    pass


class GeminiVisionInputError(GeminiVisionError):
    pass


class GeminiVisionRequestError(GeminiVisionError):
    pass


@dataclass(frozen=True)
class GeminiVisionCallDiagnostics:
    elapsed_seconds: float
    http_status: int | None
    json_parse_success: bool
    fields_present: dict[str, bool]
    raw_error_type: str
    model: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "elapsed_seconds": self.elapsed_seconds,
            "http_status": self.http_status,
            "json_parse_success": self.json_parse_success,
            "fields_present": dict(self.fields_present),
            "raw_error_type": self.raw_error_type,
            "model": self.model,
        }


@dataclass
class GeminiVisionProvider:
    api_key: str | None = None
    model: str | None = None
    timeout_seconds: float | None = None
    base_url_template: str = GEMINI_GENERATE_CONTENT_URL
    http_client: httpx.AsyncClient | None = None
    last_diagnostics: GeminiVisionCallDiagnostics | None = field(default=None, init=False)

    async def analyze_product(
        self,
        front_image: GenerationImageInput,
        back_image: GenerationImageInput | None = None,
    ) -> FashionAnalysis:
        try:
            return await self._analyze_product(front_image, back_image)
        except Exception as exc:
            diagnostics = self._safe_failure_diagnostics(exc)
            exc.safe_diagnostics = diagnostics
            logger.warning('Gemini failure diagnostics: %s', json.dumps(diagnostics, ensure_ascii=False))
            raise

    def _safe_failure_diagnostics(self, exc: Exception) -> dict[str, Any]:
        chain, codes, seen = [], [], set()
        current = exc
        while current is not None and id(current) not in seen and len(chain) < 12:
            seen.add(id(current))
            chain.append(type(current).__name__)
            for name in ('errno', 'winerror'):
                value = getattr(current, name, None)
                if type(value) is int:
                    codes.append({'layer': len(chain) - 1, 'kind': name, 'value': value})
            current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
        status = getattr(exc, 'http_status', None)
        status = status if type(status) is int and 100 <= status <= 599 else None
        model = self.model if self.model is not None else get_gemini_vision_model_name()
        key = self.api_key if self.api_key is not None else get_gemini_api_key()
        model = model.strip()
        if not re.fullmatch(r'gemini-[A-Za-z0-9._-]{1,120}', model) or (key and key in model):
            model = '[redacted nonstandard model identifier]'
        injected = self.http_client is not None
        return {
            'error_type': getattr(exc, 'error_type', type(exc).__name__),
            'exception_chain_types': chain,
            'system_error_codes': codes,
            'http_status': status,
            'failure_stage': 'http_response' if status is not None else (
                'transport' if isinstance(exc, GeminiVisionRequestError) else 'validation_or_response'),
            'model': model,
            'configured_timeout_seconds': self._timeout_seconds(),
            'effective_timeout_seconds': None if injected else self._timeout_seconds(),
            'gemini_http_proxy_configured': bool(self._http_proxy()),
            'proxy_used': None if injected else bool(self._http_proxy()),
            'trust_env': None if injected else False,
            'client_mode': 'injected' if injected else 'provider_owned',
        }

    async def _analyze_product(
        self,
        front_image: GenerationImageInput,
        back_image: GenerationImageInput | None = None,
    ) -> FashionAnalysis:
        _validate_image_input(front_image, image_name="front_image")
        if back_image is not None:
            _validate_image_input(back_image, image_name="back_image")

        api_key = self._api_key()
        model = self._model()
        body = self._build_request_body(front_image, back_image)
        url = self.base_url_template.format(model=model)
        started_at = time.perf_counter()

        try:
            if self.http_client is not None:
                response = await self.http_client.post(
                    url,
                    headers=_request_headers(api_key),
                    json=body,
                )
            else:
                async with httpx.AsyncClient(**self._http_client_kwargs()) as client:
                    response = await client.post(
                        url,
                        headers=_request_headers(api_key),
                        json=body,
                    )
        except httpx.TimeoutException as exc:
            elapsed = time.perf_counter() - started_at
            self._set_diagnostics(
                elapsed,
                http_status=None,
                json_parse_success=False,
                payload=None,
                raw_error_type=type(exc).__name__,
            )
            raise GeminiVisionRequestError(
                "Gemini vision request timed out.",
                error_type=type(exc).__name__,
                raw_error=str(exc),
            ) from exc
        except httpx.HTTPError as exc:
            elapsed = time.perf_counter() - started_at
            self._set_diagnostics(
                elapsed,
                http_status=None,
                json_parse_success=False,
                payload=None,
                raw_error_type=type(exc).__name__,
            )
            raise GeminiVisionRequestError(
                "Gemini vision request failed.",
                error_type=type(exc).__name__,
                raw_error=str(exc),
            ) from exc

        elapsed = time.perf_counter() - started_at
        http_status = response.status_code
        if response.status_code >= 400:
            self._set_diagnostics(
                elapsed,
                http_status=http_status,
                json_parse_success=False,
                payload=None,
                raw_error_type="HTTPStatusError",
            )
            raise GeminiVisionRequestError(
                f"Gemini vision API returned HTTP {response.status_code}.",
                error_type="HTTPStatusError",
                http_status=response.status_code,
                raw_error=response.text,
            )

        try:
            response_payload = response.json()
        except ValueError as exc:
            self._set_diagnostics(
                elapsed,
                http_status=http_status,
                json_parse_success=False,
                payload=None,
                raw_error_type=type(exc).__name__,
            )
            raise FashionAnalysisSchemaError("Gemini vision API returned invalid JSON response.") from exc

        raw_text = _extract_response_text(response_payload)
        try:
            analysis_payload = json.loads(raw_text)
        except ValueError as exc:
            self._set_diagnostics(
                elapsed,
                http_status=http_status,
                json_parse_success=False,
                payload=None,
                raw_error_type=type(exc).__name__,
            )
            raise FashionAnalysisSchemaError("Gemini vision response text was not valid JSON.") from exc

        self._set_diagnostics(
            elapsed,
            http_status=http_status,
            json_parse_success=True,
            payload=analysis_payload,
            raw_error_type="",
        )
        return FashionAnalysis.from_dict(analysis_payload)

    def _api_key(self) -> str:
        api_key = (self.api_key if self.api_key is not None else get_gemini_api_key()).strip()
        if not api_key:
            raise GeminiVisionConfigError(
                "GEMINI_API_KEY is not configured.",
                error_type="MissingGeminiApiKey",
            )
        return api_key

    def _model(self) -> str:
        model = (self.model if self.model is not None else get_gemini_vision_model_name()).strip()
        if not model:
            raise GeminiVisionConfigError(
                "GEMINI_VISION_MODEL is not configured.",
                error_type="MissingGeminiVisionModel",
            )
        return model

    def _timeout_seconds(self) -> float:
        return self.timeout_seconds if self.timeout_seconds is not None else get_gemini_vision_timeout_seconds()

    def _http_proxy(self) -> str:
        return get_gemini_http_proxy()

    def _http_client_kwargs(self) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "timeout": httpx.Timeout(self._timeout_seconds()),
            "trust_env": False,
        }
        proxy = self._http_proxy()
        if proxy:
            kwargs["proxy"] = proxy
        return kwargs

    def _build_request_body(
        self,
        front_image: GenerationImageInput,
        back_image: GenerationImageInput | None,
    ) -> dict[str, Any]:
        parts = [{"text": _build_fashion_analysis_prompt(has_back_image=back_image is not None)}]
        parts.append(_image_part(front_image, label="front_image"))
        if back_image is not None:
            parts.append(_image_part(back_image, label="back_image"))

        return {
            "contents": [
                {
                    "role": "user",
                    "parts": parts,
                }
            ],
            "generationConfig": {
                "temperature": 0.1,
                "responseMimeType": "application/json",
                "responseSchema": _fashion_analysis_response_schema(),
            },
        }

    def _set_diagnostics(
        self,
        elapsed_seconds: float,
        *,
        http_status: int | None,
        json_parse_success: bool,
        payload: Any,
        raw_error_type: str,
    ) -> None:
        self.last_diagnostics = GeminiVisionCallDiagnostics(
            elapsed_seconds=elapsed_seconds,
            http_status=http_status,
            json_parse_success=json_parse_success,
            fields_present=_fields_present(payload),
            raw_error_type=raw_error_type,
            model=self._model(),
        )


def _request_headers(api_key: str) -> dict[str, str]:
    return {
        **GEMINI_REQUEST_HEADERS,
        GEMINI_API_KEY_HEADER: api_key,
    }


def _validate_image_input(image: GenerationImageInput, *, image_name: str) -> None:
    if not image.data:
        raise GeminiVisionInputError(
            f"{image_name} is empty.",
            error_type="EmptyImage",
        )
    if image.content_type not in SUPPORTED_IMAGE_CONTENT_TYPES:
        raise GeminiVisionInputError(
            f"{image_name} content type is not supported: {image.content_type}",
            error_type="UnsupportedImageContentType",
        )
    try:
        with Image.open(io.BytesIO(image.data)) as opened:
            opened.verify()
    except (OSError, UnidentifiedImageError) as exc:
        raise GeminiVisionInputError(
            f"{image_name} is not a valid image.",
            error_type=type(exc).__name__,
        ) from exc


def _image_part(image: GenerationImageInput, *, label: str) -> dict[str, Any]:
    _ = label
    return {
        "inlineData": {
            "mimeType": image.content_type,
            "data": base64.b64encode(image.data).decode("ascii"),
        },
    }


def _extract_response_text(payload: dict[str, Any]) -> str:
    candidates = payload.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        raise FashionAnalysisSchemaError("Gemini response did not include candidates.")

    first_candidate = candidates[0]
    if not isinstance(first_candidate, dict):
        raise FashionAnalysisSchemaError("Gemini response candidate was not an object.")

    content = first_candidate.get("content")
    if not isinstance(content, dict):
        raise FashionAnalysisSchemaError("Gemini response candidate did not include content.")

    parts = content.get("parts")
    if not isinstance(parts, list) or not parts:
        raise FashionAnalysisSchemaError("Gemini response content did not include parts.")

    text_parts = [part.get("text", "") for part in parts if isinstance(part, dict) and isinstance(part.get("text"), str)]
    raw_text = "".join(text_parts).strip()
    if not raw_text:
        raise FashionAnalysisSchemaError("Gemini response text was empty.")
    return raw_text


def _fields_present(payload: Any) -> dict[str, bool]:
    if not isinstance(payload, dict):
        return {field_name: False for field_name in FASHION_ANALYSIS_FIELDS}
    return {field_name: field_name in payload for field_name in FASHION_ANALYSIS_FIELDS}


def _fashion_analysis_response_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "required": list(FASHION_ANALYSIS_FIELDS),
        "properties": {
            "fashion_analysis": {"type": "string"},
            "silhouette_observation": {"type": "string"},
            "neckline_observation": {"type": "string"},
            "garment_length_observation": {"type": "string"},
            "hem_observation": {"type": "string"},
            "pattern_observation": {"type": "string"},
            "fabric_visual_observation": {"type": "string"},
            "design_detail_observation": {"type": "string"},
            "proportion_observation": {"type": "string"},
            "product_type": {"type": "string"},
            "style_tags": {"type": "array", "items": {"type": "string"}},
        },
    }


def _build_fashion_analysis_prompt(*, has_back_image: bool) -> str:
    back_image_rule = (
        "A back image is provided; only describe back-side details when they are visible."
        if has_back_image
        else "No back image is provided. Do not invent or infer back-side structure."
    )
    return (
        "You are analyzing a women's ecommerce fashion product. "
        "Analyze only the garment itself, not the person or model. "
        "Return JSON only. Do not return Markdown, comments, code fences, or explanatory text. "
        "The JSON must contain exactly these 11 fields: "
        "fashion_analysis, silhouette_observation, neckline_observation, "
        "garment_length_observation, hem_observation, pattern_observation, "
        "fabric_visual_observation, design_detail_observation, proportion_observation, "
        "product_type, style_tags. "
        "Every field except style_tags must be a string. style_tags must be an array of strings. "
        "Prioritize visual truth and conservative ecommerce product description over complexity. "
        "Do not guess unknown fabric composition, brand, price, hidden construction, or unclear details. "
        "Do not treat body shape, pose, face, hair, skin, or other model features as garment features. "
        "Do not change product color because of lighting; use moderately broad color wording when needed. "
        "Keep product_type broad and practical, such as dress, blouse, coat, skirt, pants, knitwear, set. "
        "If a detail cannot be confirmed, say that it is not clearly visible. "
        f"{back_image_rule}"
    )
