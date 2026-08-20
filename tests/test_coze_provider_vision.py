import json
import unittest
from unittest.mock import patch

import httpx

from backend.ai.providers.coze import CozeProvider
from backend.ai.schemas import FashionAnalysis, GenerationImageInput, GenerationRequest
from backend.coze_client import run_workflow


class CozeProviderVisionTest(unittest.IsolatedAsyncioTestCase):
    async def test_vision_provider_coze_does_not_call_gemini_or_send_vision_parameters(self) -> None:
        gemini_provider = _FakeGeminiProvider(_valid_analysis())
        captured: dict[str, object] = {}

        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            captured["front_file_id"] = front_file_id
            captured["back_file_id"] = back_file_id
            captured["extra_parameters"] = extra_parameters
            return _workflow_result()

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(gemini_provider=gemini_provider, vision_provider_name="coze")
            result = await provider.generate_product_assets(_generation_request())

        self.assertEqual(gemini_provider.call_count, 0)
        self.assertEqual(captured["extra_parameters"]["marketing_mode"], "coze")
        self.assertNotIn("vision_ready", captured["extra_parameters"])
        self.assertEqual(result.images, ["image-1", "image-2", "image-3", "image-4"])

    async def test_vision_provider_gemini_success_sends_mapped_string_parameters(self) -> None:
        gemini_provider = _FakeGeminiProvider(_valid_analysis())
        captured: dict[str, object] = {}

        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            captured["extra_parameters"] = extra_parameters
            return _workflow_result()

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(gemini_provider=gemini_provider, vision_provider_name="gemini")
            result = await provider.generate_product_assets(_generation_request())

        extra_parameters = captured["extra_parameters"]
        self.assertEqual(gemini_provider.call_count, 1)
        self.assertEqual(result.marketing["wechat_copy"], "朋友圈文案")
        self.assertIsInstance(extra_parameters, dict)
        self.assertEqual(extra_parameters["vision_ready"], "1")
        self.assertEqual(extra_parameters["fashion_analysis"], "适合电商展示的白色衬衫。")
        self.assertEqual(extra_parameters["silhouette_obs"], "直筒宽松。")
        self.assertEqual(extra_parameters["neckline_obs"], "翻领。")
        self.assertEqual(extra_parameters["garment_len_obs"], "常规衣长。")
        self.assertEqual(extra_parameters["hem_obs"], "平直下摆。")
        self.assertEqual(extra_parameters["pattern_obs"], "纯色。")
        self.assertEqual(extra_parameters["fabric_visual_obs"], "平整梭织视觉。")
        self.assertEqual(extra_parameters["design_detail_obs"], "前襟纽扣。")
        self.assertEqual(extra_parameters["proportion_obs"], "比例均衡。")
        self.assertEqual(extra_parameters["product_type"], "衬衫")
        self.assertEqual(extra_parameters["style_tags"], "简约、通勤")
        self.assertEqual(extra_parameters["marketing_mode"], "coze")

    async def test_vision_provider_gemini_failure_falls_back_to_coze_without_vision_parameters(self) -> None:
        gemini_provider = _FailingGeminiProvider()
        captured: dict[str, object] = {}

        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            captured["extra_parameters"] = extra_parameters
            return _workflow_result()

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(gemini_provider=gemini_provider, vision_provider_name="gemini")
            result = await provider.generate_product_assets(_generation_request())

        self.assertEqual(gemini_provider.call_count, 1)
        self.assertEqual(captured["extra_parameters"]["marketing_mode"], "coze")
        self.assertNotIn("vision_ready", captured["extra_parameters"])
        self.assertTrue(result.success)
        self.assertEqual(result.images, ["image-1", "image-2", "image-3", "image-4"])


class CozeClientWorkflowParameterTest(unittest.IsolatedAsyncioTestCase):
    async def test_run_workflow_merges_optional_vision_parameters(self) -> None:
        captured: dict[str, object] = {}

        class FakeAsyncClient:
            def __init__(self, *args, **kwargs) -> None:
                pass

            async def __aenter__(self):
                return self

            async def __aexit__(self, exc_type, exc, traceback) -> None:
                return None

            async def post(self, url, *, headers, json):
                captured["url"] = url
                captured["headers"] = headers
                captured["json"] = json
                return httpx.Response(
                    200,
                    json={
                        "code": 0,
                        "execute_id": "execute-1",
                        "data": json_module.dumps(
                            {
                                "data1": "image-1",
                                "data2": "image-2",
                                "data3": "image-3",
                                "data4": "image-4",
                                "wechat_copy": "朋友圈文案",
                            }
                        ),
                    },
                )

        json_module = json
        extra_parameters = {
            "vision_ready": "1",
            "fashion_analysis": "服装分析",
            "style_tags": "简约、通勤",
        }
        token_env_name = "COZE" + "_TOKEN"
        with (
            patch.dict("os.environ", {token_env_name: "test-secret", "COZE_WORKFLOW_ID": "workflow"}, clear=False),
            patch("backend.coze_client.httpx.AsyncClient", FakeAsyncClient),
        ):
            result = await run_workflow("front-file-id", "back-file-id", extra_parameters)

        parameters = captured["json"]["parameters"]
        self.assertEqual(json.loads(parameters["front_image1"]), {"file_id": "front-file-id"})
        self.assertEqual(json.loads(parameters["back_image1"]), {"file_id": "back-file-id"})
        self.assertEqual(parameters["vision_ready"], "1")
        self.assertEqual(parameters["fashion_analysis"], "服装分析")
        self.assertEqual(parameters["style_tags"], "简约、通勤")
        self.assertEqual(result["images"], ["image-1", "image-2", "image-3", "image-4"])


async def _fake_upload_file(file_data, image_name: str = "unknown") -> str:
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


def _workflow_result() -> dict:
    return {
        "success": True,
        "execute_id": "execute-1",
        "images": ["image-1", "image-2", "image-3", "image-4"],
        "marketing": {"wechat_copy": "朋友圈文案"},
        "usage": {"token_count": 0},
    }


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


if __name__ == "__main__":
    unittest.main()
