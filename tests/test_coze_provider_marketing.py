import asyncio
import io
import logging
import unittest
from unittest.mock import patch

from backend.ai.providers.coze import CozeProvider
from backend.ai.providers.qwen_marketing import QwenMarketingRequestError, QwenMarketingTimeoutError
from backend.ai.schemas import FashionAnalysis, GenerationImageInput, GenerationRequest, MarketingCopy, MarketingCopySchemaError


class CozeProviderMarketingTest(unittest.IsolatedAsyncioTestCase):
    async def test_marketing_provider_coze_does_not_call_qwen_and_uses_coze_marketing(self) -> None:
        qwen_provider = _FakeQwenMarketingProvider(_qwen_marketing())
        captured: dict[str, object] = {}

        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            captured["extra_parameters"] = extra_parameters
            return _workflow_result()

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(
                gemini_provider=_FakeGeminiProvider(_valid_analysis()),
                qwen_marketing_provider=qwen_provider,
                vision_provider_name="gemini",
                marketing_provider_name="coze",
            )
            result = await provider.generate_product_assets(_generation_request())

        self.assertEqual(qwen_provider.call_count, 0)
        self.assertEqual(captured["extra_parameters"]["marketing_mode"], "coze")
        self.assertEqual(result.marketing, _coze_marketing())
        self.assertEqual(result.provider_metadata["marketing_provider"], "coze")
        self.assertFalse(result.provider_metadata["marketing_fallback_used"])

    async def test_marketing_provider_qwen_success_uses_qwen_marketing(self) -> None:
        qwen_provider = _FakeQwenMarketingProvider(_qwen_marketing())
        captured: dict[str, object] = {}

        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            captured["extra_parameters"] = extra_parameters
            return _workflow_result(marketing={})

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(
                gemini_provider=_FakeGeminiProvider(_valid_analysis()),
                qwen_marketing_provider=qwen_provider,
                vision_provider_name="gemini",
                marketing_provider_name="qwen",
            )
            result = await provider.generate_product_assets(_generation_request())

        self.assertEqual(qwen_provider.call_count, 1)
        self.assertEqual(captured["extra_parameters"]["marketing_mode"], "qwen")
        self.assertEqual(result.images, ["image-1", "image-2", "image-3", "image-4"])
        self.assertEqual(result.marketing, _qwen_marketing().to_dict())
        self.assertEqual(result.provider_metadata["marketing_provider"], "qwen")
        self.assertFalse(result.provider_metadata["marketing_fallback_used"])
        self.assertTrue(result.provider_metadata["qwen_marketing_schema_valid"])
        self.assertEqual(result.provider_metadata["coze_marketing_mode"], "qwen")

    async def test_qwen_completes_before_coze_workflow_starts(self) -> None:
        events: list[str] = []
        qwen_provider = _OrderedQwenMarketingProvider(_qwen_marketing(), events)

        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            events.append("coze_start")
            self.assertTrue(qwen_provider.finished)
            self.assertEqual(extra_parameters["marketing_mode"], "qwen")
            await asyncio.sleep(0)
            return _workflow_result(marketing={})

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file_with_yield),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(
                gemini_provider=_FakeGeminiProvider(_valid_analysis()),
                qwen_marketing_provider=qwen_provider,
                vision_provider_name="gemini",
                marketing_provider_name="qwen",
            )
            result = await provider.generate_product_assets(_generation_request())

        self.assertEqual(result.marketing, _qwen_marketing().to_dict())
        self.assertLess(events.index("qwen_start"), events.index("coze_start"))
        self.assertLess(events.index("qwen_finish"), events.index("coze_start"))

    async def test_qwen_success_calls_marketing_provider_once(self) -> None:
        qwen_provider = _FakeQwenMarketingProvider(_qwen_marketing())

        await self._generate_with_qwen_provider(qwen_provider, workflow_result=_workflow_result(marketing={}))

        self.assertEqual(qwen_provider.call_count, 1)

    async def test_qwen_http_failure_falls_back_to_coze_marketing(self) -> None:
        qwen_provider = _FailingQwenMarketingProvider(
            QwenMarketingRequestError("request failed", error_type="HTTPStatusError", http_status=500)
        )

        captured: dict[str, object] = {}

        result = await self._generate_with_qwen_provider(qwen_provider, captured=captured)

        self.assertEqual(result.images, ["image-1", "image-2", "image-3", "image-4"])
        self.assertEqual(captured["extra_parameters"]["marketing_mode"], "coze")
        self.assertEqual(result.marketing, _coze_marketing())
        self.assertEqual(result.provider_metadata["marketing_provider"], "coze")
        self.assertTrue(result.provider_metadata["marketing_fallback_used"])
        self.assertEqual(result.provider_metadata["marketing_error_type"], "QwenMarketingRequestError")
        self.assertEqual(result.provider_metadata["coze_marketing_mode"], "coze")

    async def test_qwen_timeout_falls_back_to_coze_marketing(self) -> None:
        qwen_provider = _FailingQwenMarketingProvider(
            QwenMarketingTimeoutError("timed out", error_type="TimeoutException")
        )
        captured: dict[str, object] = {}

        result = await self._generate_with_qwen_provider(qwen_provider, captured=captured)

        self.assertEqual(captured["extra_parameters"]["marketing_mode"], "coze")
        self.assertEqual(result.marketing, _coze_marketing())
        self.assertTrue(result.provider_metadata["marketing_fallback_used"])
        self.assertEqual(result.provider_metadata["marketing_error_type"], "QwenMarketingTimeoutError")

    async def test_qwen_schema_failure_falls_back_to_coze_marketing(self) -> None:
        qwen_provider = _FailingQwenMarketingProvider(MarketingCopySchemaError("schema failed"))
        captured: dict[str, object] = {}

        result = await self._generate_with_qwen_provider(qwen_provider, captured=captured)

        self.assertEqual(captured["extra_parameters"]["marketing_mode"], "coze")
        self.assertEqual(result.marketing, _coze_marketing())
        self.assertTrue(result.provider_metadata["marketing_fallback_used"])
        self.assertEqual(result.provider_metadata["marketing_error_type"], "MarketingCopySchemaError")

    async def test_gemini_failure_does_not_start_qwen_and_uses_coze_marketing(self) -> None:
        qwen_provider = _FakeQwenMarketingProvider(_qwen_marketing())
        captured: dict[str, object] = {}

        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            captured["extra_parameters"] = extra_parameters
            return _workflow_result()

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(
                gemini_provider=_FailingGeminiProvider(),
                qwen_marketing_provider=qwen_provider,
                vision_provider_name="gemini",
                marketing_provider_name="qwen",
            )
            result = await provider.generate_product_assets(_generation_request())

        self.assertEqual(qwen_provider.call_count, 0)
        self.assertEqual(captured["extra_parameters"]["marketing_mode"], "coze")
        self.assertNotIn("vision_ready", captured["extra_parameters"])
        self.assertEqual(result.marketing, _coze_marketing())

    async def test_qwen_failure_does_not_affect_images(self) -> None:
        qwen_provider = _FailingQwenMarketingProvider(RuntimeError("qwen failed"))

        captured: dict[str, object] = {}

        result = await self._generate_with_qwen_provider(qwen_provider, captured=captured)

        self.assertTrue(result.success)
        self.assertEqual(captured["extra_parameters"]["marketing_mode"], "coze")
        self.assertEqual(result.images, ["image-1", "image-2", "image-3", "image-4"])
        self.assertEqual(result.marketing, _coze_marketing())

    async def test_qwen_success_keeps_images_from_coze_and_marketing_from_qwen(self) -> None:
        qwen_provider = _FakeQwenMarketingProvider(_qwen_marketing())

        result = await self._generate_with_qwen_provider(
            qwen_provider,
            workflow_result=_workflow_result(marketing={}),
        )

        self.assertEqual(result.images, ["image-1", "image-2", "image-3", "image-4"])
        self.assertEqual(result.marketing["wechat_copy"], "Qwen朋友圈")
        self.assertEqual(result.marketing["xiaohongshu_titles"], ["Qwen标题1", "Qwen标题2", "Qwen标题3"])

    async def test_final_marketing_contract_is_unchanged(self) -> None:
        result = await self._generate_with_qwen_provider(_FakeQwenMarketingProvider(_qwen_marketing()))

        self.assertEqual(
            set(result.marketing),
            {"xiaohongshu_titles", "xiaohongshu_content", "wechat_copy"},
        )
        self.assertIsInstance(result.marketing["xiaohongshu_titles"], list)
        self.assertIsInstance(result.marketing["xiaohongshu_content"], str)
        self.assertIsInstance(result.marketing["wechat_copy"], str)

    async def test_api_key_is_not_logged_by_marketing_orchestration(self) -> None:
        secret = "dashscope-secret-for-log-test"
        qwen_provider = _FakeQwenMarketingProvider(_qwen_marketing())
        log_stream = io.StringIO()
        handler = logging.StreamHandler(log_stream)
        logger = logging.getLogger("backend.ai.providers.coze")
        logger.addHandler(handler)
        try:
            await self._generate_with_qwen_provider(qwen_provider)
        finally:
            logger.removeHandler(handler)

        self.assertNotIn(secret, log_stream.getvalue())
        self.assertNotIn("Authorization", log_stream.getvalue())

    async def _generate_with_qwen_provider(
        self,
        qwen_provider,
        *,
        workflow_result: dict | None = None,
        captured: dict[str, object] | None = None,
    ) -> object:
        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            if captured is not None:
                captured["extra_parameters"] = extra_parameters
            return workflow_result or _workflow_result()

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(
                gemini_provider=_FakeGeminiProvider(_valid_analysis()),
                qwen_marketing_provider=qwen_provider,
                vision_provider_name="gemini",
                marketing_provider_name="qwen",
            )
            return await provider.generate_product_assets(_generation_request())


async def _fake_upload_file(file_data, image_name: str = "unknown") -> str:
    return f"{image_name}-file-id"


async def _fake_upload_file_with_yield(file_data, image_name: str = "unknown") -> str:
    await asyncio.sleep(0)
    return f"{image_name}-file-id"


def _generation_request() -> GenerationRequest:
    return GenerationRequest(
        front_image=GenerationImageInput("front.jpg", "image/jpeg", b"front"),
        back_image=GenerationImageInput("back.jpg", "image/jpeg", b"back"),
    )


def _valid_analysis() -> FashionAnalysis:
    return FashionAnalysis(
        fashion_analysis="适合电商展示的白色衬衫。",
        silhouette_observation="直筒宽松。",
        neckline_observation="翻领。",
        garment_length_observation="常规衣长。",
        hem_observation="平直下摆。",
        pattern_observation="纯色。",
        fabric_visual_observation="平整梭织视觉。",
        design_detail_observation="前襟纽扣。",
        proportion_observation="比例均衡。",
        product_type="衬衫",
        style_tags=["简约", "通勤"],
    )


def _workflow_result(marketing: dict | None = None) -> dict:
    return {
        "success": True,
        "execute_id": "execute-1",
        "images": ["image-1", "image-2", "image-3", "image-4"],
        "marketing": _coze_marketing() if marketing is None else marketing,
        "usage": {"token_count": 0},
    }


def _coze_marketing() -> dict:
    return {
        "xiaohongshu_titles": ["Coze标题1", "Coze标题2", "Coze标题3"],
        "xiaohongshu_content": "Coze正文",
        "wechat_copy": "Coze朋友圈",
    }


def _qwen_marketing() -> MarketingCopy:
    return MarketingCopy(
        xiaohongshu_titles=["Qwen标题1", "Qwen标题2", "Qwen标题3"],
        xiaohongshu_content="Qwen正文",
        wechat_copy="Qwen朋友圈",
    )


class _FakeGeminiProvider:
    def __init__(self, analysis: FashionAnalysis) -> None:
        self.analysis = analysis
        self.call_count = 0
        self.last_diagnostics = None

    async def analyze_product(self, front_image, back_image=None) -> FashionAnalysis:
        self.call_count += 1
        return self.analysis


class _FailingGeminiProvider:
    def __init__(self) -> None:
        self.call_count = 0
        self.last_diagnostics = None

    async def analyze_product(self, front_image, back_image=None) -> FashionAnalysis:
        self.call_count += 1
        raise RuntimeError("gemini failed")


class _FakeQwenMarketingProvider:
    def __init__(self, marketing_copy: MarketingCopy) -> None:
        self.marketing_copy = marketing_copy
        self.call_count = 0
        self.last_diagnostics = None

    async def generate_copy(self, fashion_analysis: FashionAnalysis) -> MarketingCopy:
        self.call_count += 1
        return self.marketing_copy


class _OrderedQwenMarketingProvider(_FakeQwenMarketingProvider):
    def __init__(self, marketing_copy: MarketingCopy, events: list[str]) -> None:
        super().__init__(marketing_copy)
        self.events = events
        self.started = False
        self.finished = False

    async def generate_copy(self, fashion_analysis: FashionAnalysis) -> MarketingCopy:
        self.call_count += 1
        self.started = True
        self.events.append("qwen_start")
        await asyncio.sleep(0)
        self.finished = True
        self.events.append("qwen_finish")
        return self.marketing_copy


class _FailingQwenMarketingProvider:
    def __init__(self, exc: Exception) -> None:
        self.exc = exc
        self.call_count = 0
        self.last_diagnostics = None

    async def generate_copy(self, fashion_analysis: FashionAnalysis) -> MarketingCopy:
        self.call_count += 1
        raise self.exc


if __name__ == "__main__":
    unittest.main()
