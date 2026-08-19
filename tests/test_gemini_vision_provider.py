import io
import json
import logging
import os
import unittest
from unittest.mock import patch

import httpx
from PIL import Image

from backend.ai.providers.gemini_vision import (
    GeminiVisionInputError,
    GeminiVisionProvider,
    GeminiVisionRequestError,
)
from backend.ai.schemas import FASHION_ANALYSIS_FIELDS, FashionAnalysisSchemaError, GenerationImageInput


class GeminiVisionProviderTest(unittest.IsolatedAsyncioTestCase):
    async def test_single_front_jpg(self) -> None:
        provider = _provider_with_response(_gemini_response(_valid_analysis_payload()))
        analysis = await provider.analyze_product(_image_input("front.jpg", "image/jpeg", "JPEG"))

        self.assertEqual(analysis.product_type, "连衣裙")
        self.assertEqual(analysis.style_tags, ["简约", "通勤"])
        self.assertEqual(provider.last_diagnostics.http_status, 200)
        self.assertTrue(provider.last_diagnostics.json_parse_success)
        self.assertTrue(all(provider.last_diagnostics.fields_present.values()))

    async def test_front_and_back_png(self) -> None:
        provider = _provider_with_response(_gemini_response(_valid_analysis_payload()))
        analysis = await provider.analyze_product(
            _image_input("front.png", "image/png", "PNG"),
            _image_input("back.png", "image/png", "PNG"),
        )

        self.assertEqual(analysis.fashion_analysis, "一件适合女装电商展示的简约连衣裙。")

    async def test_webp_input(self) -> None:
        provider = _provider_with_response(_gemini_response(_valid_analysis_payload()))
        analysis = await provider.analyze_product(_image_input("front.webp", "image/webp", "WEBP"))

        self.assertEqual(analysis.product_type, "连衣裙")

    async def test_invalid_image(self) -> None:
        provider = _provider_with_response(_gemini_response(_valid_analysis_payload()))
        with self.assertRaises(GeminiVisionInputError):
            await provider.analyze_product(
                GenerationImageInput(
                    filename="front.jpg",
                    content_type="image/jpeg",
                    data=b"not-an-image",
                )
            )

    async def test_timeout(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.TimeoutException("timed out", request=request)

        provider = _provider_with_transport(httpx.MockTransport(handler))
        with self.assertRaises(GeminiVisionRequestError) as context:
            await provider.analyze_product(_image_input("front.jpg", "image/jpeg", "JPEG"))

        self.assertEqual(context.exception.error_type, "TimeoutException")
        self.assertFalse(provider.last_diagnostics.json_parse_success)

    async def test_non_json_response_text(self) -> None:
        provider = _provider_with_response(
            {
                "candidates": [
                    {
                        "content": {
                            "parts": [{"text": "not json"}],
                        }
                    }
                ]
            }
        )

        with self.assertRaises(FashionAnalysisSchemaError):
            await provider.analyze_product(_image_input("front.jpg", "image/jpeg", "JPEG"))

        self.assertFalse(provider.last_diagnostics.json_parse_success)

    async def test_missing_field(self) -> None:
        payload = _valid_analysis_payload()
        payload.pop("hem_observation")
        provider = _provider_with_response(_gemini_response(payload))

        with self.assertRaises(FashionAnalysisSchemaError) as context:
            await provider.analyze_product(_image_input("front.jpg", "image/jpeg", "JPEG"))

        self.assertIn("hem_observation", str(context.exception))
        self.assertFalse(provider.last_diagnostics.fields_present["hem_observation"])

    async def test_style_tags_type_error(self) -> None:
        payload = _valid_analysis_payload()
        payload["style_tags"] = "简约"
        provider = _provider_with_response(_gemini_response(payload))

        with self.assertRaises(FashionAnalysisSchemaError) as context:
            await provider.analyze_product(_image_input("front.jpg", "image/jpeg", "JPEG"))

        self.assertIn("style_tags", str(context.exception))

    async def test_rejects_unexpected_field(self) -> None:
        payload = _valid_analysis_payload()
        payload["color"] = "白色"
        provider = _provider_with_response(_gemini_response(payload))

        with self.assertRaises(FashionAnalysisSchemaError) as context:
            await provider.analyze_product(_image_input("front.jpg", "image/jpeg", "JPEG"))

        self.assertIn("unexpected fields", str(context.exception))

    async def test_request_body_uses_structured_output_and_inline_images(self) -> None:
        captured: dict[str, object] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["headers"] = dict(request.headers)
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json=_gemini_response(_valid_analysis_payload()))

        provider = _provider_with_transport(httpx.MockTransport(handler))
        await provider.analyze_product(_image_input("front.png", "image/png", "PNG"))

        body = captured["body"]
        generation_config = body["generationConfig"]
        self.assertEqual(generation_config["responseMimeType"], "application/json")
        self.assertEqual(set(generation_config["responseSchema"]["required"]), set(FASHION_ANALYSIS_FIELDS))

        parts = body["contents"][0]["parts"]
        self.assertEqual(parts[1]["inlineData"]["mimeType"], "image/png")
        self.assertNotIn("metadata", parts[1])
        self.assertIn("Do not invent or infer back-side structure", parts[0]["text"])
        self.assertEqual(captured["headers"].get("accept-encoding"), "identity")
        self.assertEqual(captured["headers"].get("x-goog-api-key"), "test-api-key")
        self.assertNotIn("key=", captured["url"])
        self.assertNotIn("test-api-key", captured["url"])

    async def test_api_key_is_not_logged_or_added_to_url(self) -> None:
        captured: dict[str, object] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["headers"] = dict(request.headers)
            return httpx.Response(200, json=_gemini_response(_valid_analysis_payload()))

        provider = _provider_with_transport(httpx.MockTransport(handler))
        log_stream = io.StringIO()
        handler_for_test = logging.StreamHandler(log_stream)
        logger = logging.getLogger("backend.ai.providers.gemini_vision")
        logger.addHandler(handler_for_test)
        try:
            await provider.analyze_product(_image_input("front.jpg", "image/jpeg", "JPEG"))
        finally:
            logger.removeHandler(handler_for_test)

        self.assertNotIn("test-api-key", log_stream.getvalue())
        self.assertEqual(captured["headers"].get("x-goog-api-key"), "test-api-key")
        self.assertNotIn("test-api-key", captured["url"])

    def test_http_client_kwargs_ignore_system_proxy_without_gemini_proxy(self) -> None:
        with patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://127.0.0.1:7890",
                "HTTPS_PROXY": "http://127.0.0.1:7890",
                "ALL_PROXY": "http://127.0.0.1:9",
                "GEMINI_HTTP_PROXY": "",
            },
            clear=False,
        ):
            kwargs = GeminiVisionProvider(timeout_seconds=3)._http_client_kwargs()

        self.assertFalse(kwargs["trust_env"])
        self.assertNotIn("proxy", kwargs)

    def test_http_client_kwargs_use_explicit_gemini_proxy(self) -> None:
        with patch.dict(os.environ, {"GEMINI_HTTP_PROXY": "http://proxy.example:8080"}, clear=False):
            kwargs = GeminiVisionProvider(timeout_seconds=3)._http_client_kwargs()

        self.assertFalse(kwargs["trust_env"])
        self.assertEqual(kwargs["proxy"], "http://proxy.example:8080")


def _provider_with_response(response_payload: dict) -> GeminiVisionProvider:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response_payload)

    return _provider_with_transport(httpx.MockTransport(handler))


def _provider_with_transport(transport: httpx.MockTransport) -> GeminiVisionProvider:
    return GeminiVisionProvider(
        api_key="test-api-key",
        model="gemini-3.7-flash",
        timeout_seconds=1,
        http_client=httpx.AsyncClient(transport=transport),
    )


def _gemini_response(payload: dict) -> dict:
    return {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": json.dumps(payload, ensure_ascii=False)}],
                }
            }
        ],
        "usageMetadata": {
            "promptTokenCount": 100,
            "candidatesTokenCount": 80,
            "totalTokenCount": 180,
        },
    }


def _valid_analysis_payload() -> dict:
    return {
        "fashion_analysis": "一件适合女装电商展示的简约连衣裙。",
        "silhouette_observation": "整体为直筒偏微收腰廓形。",
        "neckline_observation": "领口为简洁圆领，未见复杂装饰。",
        "garment_length_observation": "衣长约在膝上到膝部区间。",
        "hem_observation": "下摆平整自然，未见明显开衩。",
        "pattern_observation": "整体为纯色或近似纯色，未见清晰印花。",
        "fabric_visual_observation": "面料视觉上较平整，具体成分无法确认。",
        "design_detail_observation": "正面设计简洁，细节以基础剪裁为主。",
        "proportion_observation": "上下比例均衡，适合常规女装展示。",
        "product_type": "连衣裙",
        "style_tags": ["简约", "通勤"],
    }


def _image_input(filename: str, content_type: str, image_format: str) -> GenerationImageInput:
    image = Image.new("RGB", (16, 16), color=(245, 245, 245))
    buffer = io.BytesIO()
    image.save(buffer, format=image_format)
    return GenerationImageInput(
        filename=filename,
        content_type=content_type,
        data=buffer.getvalue(),
    )


if __name__ == "__main__":
    unittest.main()
