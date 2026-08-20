import json
import unittest
from unittest.mock import patch

from backend.ai.providers.coze import CozeProvider
from backend.ai.schemas import FashionAnalysis, GenerationImageInput, GenerationRequest


class CozeProviderFootwearTest(unittest.IsolatedAsyncioTestCase):
    async def test_gemini_dress_analysis_sends_s001_shoe_to_workflow(self) -> None:
        shoe = await _captured_shoe(_analysis(product_type="连衣裙", style_tags=["夏季", "轻盈", "度假"]))

        _assert_s001(self, shoe)

    async def test_gemini_commute_suit_analysis_sends_s001_shoe_to_workflow(self) -> None:
        shoe = await _captured_shoe(_analysis(product_type="西装", style_tags=["通勤", "轻熟"]))

        _assert_s001(self, shoe)

    async def test_gemini_sweatshirt_analysis_sends_s001_shoe_to_workflow(self) -> None:
        shoe = await _captured_shoe(_analysis(product_type="卫衣", style_tags=["休闲"]))

        _assert_s001(self, shoe)

    async def test_gemini_failure_sends_default_s001_shoe_without_breaking_fallback(self) -> None:
        captured: dict[str, object] = {}

        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            captured["extra_parameters"] = extra_parameters
            return _workflow_result()

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(gemini_provider=_FailingGeminiProvider(), vision_provider_name="gemini")
            result = await provider.generate_product_assets(_generation_request())

        self.assertTrue(result.success)
        parameters = captured["extra_parameters"]
        shoe = json.loads(parameters["shoe"])
        _assert_s001(self, shoe)
        self.assertNotIn("vision_ready", parameters)


async def _captured_shoe(analysis: FashionAnalysis) -> dict[str, str]:
    captured: dict[str, object] = {}

    async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
        captured["extra_parameters"] = extra_parameters
        return _workflow_result()

    with (
        patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
        patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
    ):
        provider = CozeProvider(gemini_provider=_FakeGeminiProvider(analysis), vision_provider_name="gemini")
        await provider.generate_product_assets(_generation_request())

    parameters = captured["extra_parameters"]
    return json.loads(parameters["shoe"])


def _analysis(*, product_type: str, style_tags: list[str]) -> FashionAnalysis:
    return FashionAnalysis(
        fashion_analysis="适合电商展示的服装。",
        silhouette_observation="版型清晰。",
        neckline_observation="领口自然。",
        garment_length_observation="衣长常规。",
        hem_observation="下摆自然。",
        pattern_observation="图案简洁。",
        fabric_visual_observation="视觉质感清晰。",
        design_detail_observation="设计细节明确。",
        proportion_observation="比例协调。",
        product_type=product_type,
        style_tags=style_tags,
    )


def _generation_request() -> GenerationRequest:
    return GenerationRequest(
        front_image=GenerationImageInput("front.jpg", "image/jpeg", b"front"),
        back_image=GenerationImageInput("back.jpg", "image/jpeg", b"back"),
    )


async def _fake_upload_file(file_data, image_name: str = "unknown") -> str:
    return f"{image_name}-file-id"


def _workflow_result() -> dict:
    return {
        "success": True,
        "execute_id": "execute-1",
        "images": ["image-1", "image-2", "image-3", "image-4"],
        "marketing": {"wechat_copy": "朋友圈文案"},
        "usage": {"token_count": 0},
    }


def _shoe_fields() -> set[str]:
    return {
        "shoe_id",
        "shoe_name",
        "shoe_type",
        "shoe_color",
        "shoe_prompt",
        "shoe_lock",
    }


def _assert_s001(test_case: unittest.TestCase, shoe: dict[str, str]) -> None:
    test_case.assertEqual(shoe["shoe_id"], "S001")
    test_case.assertEqual(shoe["shoe_name"], "极简小白鞋")
    test_case.assertEqual(set(shoe), _shoe_fields())


class _FakeGeminiProvider:
    def __init__(self, analysis: FashionAnalysis) -> None:
        self.analysis = analysis
        self.last_diagnostics = None

    async def analyze_product(self, front_image, back_image=None) -> FashionAnalysis:
        return self.analysis


class _FailingGeminiProvider:
    last_diagnostics = None

    async def analyze_product(self, front_image, back_image=None) -> FashionAnalysis:
        raise RuntimeError("gemini failed")


if __name__ == "__main__":
    unittest.main()
