import io
import json
import logging
import os
import unittest
from unittest.mock import patch

import httpx

from backend.ai.providers.qwen_marketing import (
    MARKETING_RESPONSE_FORMAT,
    MarketingCopyParseError,
    QwenMarketingConfigError,
    QwenMarketingProvider,
    QwenMarketingRequestError,
    QwenMarketingTimeoutError,
)
from backend.ai.schemas import FashionAnalysis, MarketingCopySchemaError


class QwenMarketingProviderTest(unittest.IsolatedAsyncioTestCase):
    async def test_valid_json_returns_marketing_copy(self) -> None:
        provider = _provider_with_response(_qwen_response(_valid_marketing_payload()))

        copy = await provider.generate_copy(_valid_analysis())

        self.assertEqual(copy.xiaohongshu_titles, ["通勤也能穿得松弛", "这件衬衫很适合日常精致感", "简约白衬衫的清爽打开方式"])
        self.assertEqual(copy.xiaohongshu_content, "这件衬衫适合想要清爽、利落又不紧绷穿搭感的日常场景。")
        self.assertEqual(copy.wechat_copy, "这款白衬衫版型简洁，通勤和日常都好搭。")
        self.assertEqual(provider.last_diagnostics.http_status, 200)
        self.assertTrue(provider.last_diagnostics.json_parse_success)
        self.assertTrue(provider.last_diagnostics.schema_valid)
        self.assertTrue(all(provider.last_diagnostics.fields_present.values()))
        self.assertEqual(provider.last_diagnostics.usage["total_tokens"], 177)

    async def test_titles_must_be_array(self) -> None:
        payload = _valid_marketing_payload()
        payload["xiaohongshu_titles"] = "标题"
        await self._assert_schema_error(payload, "xiaohongshu_titles")

    async def test_titles_must_have_three_items_not_two(self) -> None:
        payload = _valid_marketing_payload()
        payload["xiaohongshu_titles"] = ["标题1", "标题2"]
        await self._assert_schema_error(payload, "exactly 3")

    async def test_titles_must_have_three_items_not_four(self) -> None:
        payload = _valid_marketing_payload()
        payload["xiaohongshu_titles"] = ["标题1", "标题2", "标题3", "标题4"]
        await self._assert_schema_error(payload, "exactly 3")

    async def test_title_must_not_be_empty(self) -> None:
        payload = _valid_marketing_payload()
        payload["xiaohongshu_titles"] = ["标题1", " ", "标题3"]
        await self._assert_schema_error(payload, "empty titles")

    async def test_xiaohongshu_content_must_not_be_empty(self) -> None:
        payload = _valid_marketing_payload()
        payload["xiaohongshu_content"] = ""
        await self._assert_schema_error(payload, "xiaohongshu_content")

    async def test_wechat_copy_must_not_be_empty(self) -> None:
        payload = _valid_marketing_payload()
        payload["wechat_copy"] = ""
        await self._assert_schema_error(payload, "wechat_copy")

    async def test_missing_field_fails(self) -> None:
        payload = _valid_marketing_payload()
        payload.pop("wechat_copy")
        await self._assert_schema_error(payload, "wechat_copy")

    async def test_non_json_content_fails_with_parse_error(self) -> None:
        provider = _provider_with_response(_qwen_response_text("不是 JSON"))

        with self.assertRaises(MarketingCopyParseError):
            await provider.generate_copy(_valid_analysis())

        self.assertFalse(provider.last_diagnostics.json_parse_success)
        self.assertFalse(provider.last_diagnostics.schema_valid)

    async def test_extra_business_field_fails(self) -> None:
        payload = _valid_marketing_payload()
        payload["product_strategy"] = "不应出现在最终输出"
        await self._assert_schema_error(payload, "unexpected fields")

    async def test_api_http_error_fails_with_request_error(self) -> None:
        provider = _provider_with_transport(
            httpx.MockTransport(lambda request: httpx.Response(500, text="server error"))
        )

        with self.assertRaises(QwenMarketingRequestError) as context:
            await provider.generate_copy(_valid_analysis())

        self.assertEqual(context.exception.http_status, 500)
        self.assertEqual(context.exception.error_type, "HTTPStatusError")

    async def test_timeout_fails_with_timeout_error(self) -> None:
        async def handler(request: httpx.Request) -> httpx.Response:
            raise httpx.TimeoutException("timed out", request=request)

        provider = _provider_with_transport(httpx.MockTransport(handler))

        with self.assertRaises(QwenMarketingTimeoutError) as context:
            await provider.generate_copy(_valid_analysis())

        self.assertEqual(context.exception.error_type, "TimeoutException")
        self.assertFalse(provider.last_diagnostics.json_parse_success)

    async def test_missing_dashscope_api_key_fails_with_config_error(self) -> None:
        with patch.dict(os.environ, {"DASHSCOPE_BASE_URL": "https://example.test/compatible-mode/v1"}, clear=True):
            provider = QwenMarketingProvider(http_client=httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler)))

            with self.assertRaises(QwenMarketingConfigError) as context:
                await provider.generate_copy(_valid_analysis())

        self.assertEqual(context.exception.error_type, "MissingDashScopeApiKey")

    async def test_missing_dashscope_base_url_fails_with_config_error(self) -> None:
        with patch.dict(os.environ, {"DASHSCOPE_API_KEY": "unit-test-token"}, clear=True):
            provider = QwenMarketingProvider(http_client=httpx.AsyncClient(transport=httpx.MockTransport(_ok_handler)))

            with self.assertRaises(QwenMarketingConfigError) as context:
                await provider.generate_copy(_valid_analysis())

        self.assertEqual(context.exception.error_type, "MissingDashScopeBaseUrl")

    async def test_request_body_uses_strict_marketing_schema_and_no_thinking(self) -> None:
        captured: dict[str, object] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            captured["headers"] = dict(request.headers)
            captured["body"] = json.loads(request.content.decode("utf-8"))
            return httpx.Response(200, json=_qwen_response(_valid_marketing_payload()))

        provider = _provider_with_transport(httpx.MockTransport(handler))
        await provider.generate_copy(_valid_analysis())

        body = captured["body"]
        self.assertEqual(body["model"], "qwen4-max")
        self.assertFalse(body["enable_thinking"])
        self.assertEqual(body["response_format"], MARKETING_RESPONSE_FORMAT)
        schema = body["response_format"]["json_schema"]["schema"]
        self.assertEqual(schema["required"], ["xiaohongshu_titles", "xiaohongshu_content", "wechat_copy"])
        self.assertEqual(schema["properties"]["xiaohongshu_titles"]["minItems"], 3)
        self.assertEqual(schema["properties"]["xiaohongshu_titles"]["maxItems"], 3)
        self.assertFalse(schema["additionalProperties"])
        self.assertIn("JSON", body["messages"][0]["content"])
        self.assertIn("FashionAnalysis JSON", body["messages"][1]["content"])
        self.assertIn("silhouette_observation", body["messages"][1]["content"])
        self.assertEqual(captured["headers"].get("authorization"), "Bearer unit-test-token")
        self.assertNotIn("unit-test-token", captured["url"])
        self.assertNotIn("api_key", captured["url"].lower())
        self.assertTrue(captured["url"].endswith("/compatible-mode/v1/chat/completions"))

    async def test_api_key_is_not_logged_or_added_to_url(self) -> None:
        captured: dict[str, object] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            return httpx.Response(200, json=_qwen_response(_valid_marketing_payload()))

        provider = _provider_with_transport(httpx.MockTransport(handler))
        log_stream = io.StringIO()
        handler_for_test = logging.StreamHandler(log_stream)
        logger = logging.getLogger("backend.ai.providers.qwen_marketing")
        logger.addHandler(handler_for_test)
        try:
            await provider.generate_copy(_valid_analysis())
        finally:
            logger.removeHandler(handler_for_test)

        self.assertNotIn("unit-test-token", log_stream.getvalue())
        self.assertNotIn("unit-test-token", captured["url"])

    async def test_schema_failure_logs_only_safe_diagnostics(self) -> None:
        payload = _valid_marketing_payload()
        payload["wechat_copy"] = "private customer text"
        payload.pop("xiaohongshu_content")
        provider = _provider_with_response(_qwen_response(payload))
        with self.assertLogs("backend.ai.providers.qwen_marketing", level=logging.WARNING) as captured:
            with self.assertRaises(MarketingCopySchemaError):
                await provider.generate_copy(_valid_analysis())
        log = "\n".join(captured.output)
        self.assertIn("http_status=200", log)
        self.assertIn("json_parse_success=True", log)
        self.assertIn("'xiaohongshu_content': False", log)
        self.assertNotIn("private customer text", log)
        self.assertNotIn("unit-test-token", log)

    def test_http_client_kwargs_ignore_system_proxy(self) -> None:
        with patch.dict(
            os.environ,
            {
                "HTTP_PROXY": "http://127.0.0.1:7890",
                "HTTPS_PROXY": "http://127.0.0.1:7890",
                "ALL_PROXY": "http://127.0.0.1:9",
            },
            clear=False,
        ):
            kwargs = QwenMarketingProvider(timeout_seconds=3)._http_client_kwargs()

        self.assertFalse(kwargs["trust_env"])
        self.assertNotIn("proxy", kwargs)

    async def test_base_url_can_already_include_chat_completions_path(self) -> None:
        captured: dict[str, object] = {}

        async def handler(request: httpx.Request) -> httpx.Response:
            captured["url"] = str(request.url)
            return httpx.Response(200, json=_qwen_response(_valid_marketing_payload()))

        provider = QwenMarketingProvider(
            api_key="unit-test-token",
            base_url="https://example.test/compatible-mode/v1/chat/completions",
            model="qwen4-max",
            timeout_seconds=1,
            http_client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        await provider.generate_copy(_valid_analysis())

        self.assertEqual(captured["url"], "https://example.test/compatible-mode/v1/chat/completions")

    async def _assert_schema_error(self, payload: dict, expected_message: str) -> None:
        provider = _provider_with_response(_qwen_response(payload))
        with self.assertRaises(MarketingCopySchemaError) as context:
            await provider.generate_copy(_valid_analysis())

        self.assertIn(expected_message, str(context.exception))
        self.assertTrue(provider.last_diagnostics.json_parse_success)
        self.assertFalse(provider.last_diagnostics.schema_valid)


async def _ok_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=_qwen_response(_valid_marketing_payload()))


def _provider_with_response(response_payload: dict) -> QwenMarketingProvider:
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=response_payload)

    return _provider_with_transport(httpx.MockTransport(handler))


def _provider_with_transport(transport: httpx.MockTransport) -> QwenMarketingProvider:
    return QwenMarketingProvider(
        api_key="unit-test-token",
        base_url="https://example.test/compatible-mode/v1",
        model="qwen4-max",
        timeout_seconds=1,
        http_client=httpx.AsyncClient(transport=transport),
    )


def _qwen_response(payload: dict) -> dict:
    return _qwen_response_text(json.dumps(payload, ensure_ascii=False))


def _qwen_response_text(content: str) -> dict:
    return {
        "choices": [
            {
                "message": {
                    "content": content,
                }
            }
        ],
        "usage": {
            "prompt_tokens": 120,
            "completion_tokens": 57,
            "total_tokens": 177,
        },
    }


def _valid_marketing_payload() -> dict:
    return {
        "xiaohongshu_titles": [
            "通勤也能穿得松弛",
            "这件衬衫很适合日常精致感",
            "简约白衬衫的清爽打开方式",
        ],
        "xiaohongshu_content": "这件衬衫适合想要清爽、利落又不紧绷穿搭感的日常场景。",
        "wechat_copy": "这款白衬衫版型简洁，通勤和日常都好搭。",
    }


def _valid_analysis() -> FashionAnalysis:
    return FashionAnalysis(
        fashion_analysis="适合电商展示的白色衬衫，整体简洁利落，适合日常和通勤场景。",
        silhouette_observation="直筒偏宽松。",
        neckline_observation="翻领。",
        garment_length_observation="常规衣长。",
        hem_observation="平直下摆。",
        pattern_observation="纯色。",
        fabric_visual_observation="视觉上较平整，具体成分无法确认。",
        design_detail_observation="前襟纽扣和胸前口袋。",
        proportion_observation="比例均衡。",
        product_type="衬衫",
        style_tags=["简约", "通勤", "日常"],
    )


if __name__ == "__main__":
    unittest.main()
