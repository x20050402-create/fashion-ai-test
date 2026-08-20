import random
import unittest
from unittest.mock import patch

from backend.ai.model_pose import (
    ModelPoseSelectionResult,
    ModelRepository,
    ModelSelector,
    PoseRepository,
    PoseSelector,
    model_pose_to_coze_parameters,
)
from backend.ai.model_pose.schemas import ModelPoseCatalogError, ModelProfile, PoseProfile
from backend.ai.providers.coze import CozeProvider
from backend.ai.schemas import GenerationImageInput, GenerationRequest


class ModelPoseCatalogTest(unittest.TestCase):
    def test_models_json_loads_m001_to_m008(self) -> None:
        models = ModelRepository().get_all_models()

        self.assertEqual([model.model_id for model in models], [f"M{index:03d}" for index in range(1, 9)])
        for model in models:
            self.assertTrue(model.model_name)
            self.assertTrue(model.reference_frontimage.startswith("https://"))
            self.assertTrue(model.reference_45_image.startswith("https://"))
            self.assertTrue(model.reference_back_image.startswith("https://"))
            self.assertTrue(model.model_prompt)
            self.assertTrue(model.model_profile)

    def test_poses_json_loads_p004_to_p015(self) -> None:
        poses = PoseRepository().get_all_poses()

        self.assertEqual([pose.pose_id for pose in poses], [f"P{index:03d}" for index in range(4, 16)])
        for pose in poses:
            self.assertTrue(pose.pose_name)
            self.assertTrue(pose.pose_prompt)
            self.assertTrue(pose.pose_profile)

    def test_random_selectors_return_legal_ids(self) -> None:
        model = ModelSelector(rng=random.Random(1)).select_random()
        pose = PoseSelector(rng=random.Random(1)).select_random()

        self.assertIn(model.model_id, {f"M{index:03d}" for index in range(1, 9)})
        self.assertIn(pose.pose_id, {f"P{index:03d}" for index in range(4, 16)})

    def test_coze_adapter_outputs_complete_fields(self) -> None:
        model = _model()
        pose = _pose()

        parameters = model_pose_to_coze_parameters(ModelPoseSelectionResult(model=model, pose=pose))

        self.assertEqual(
            set(parameters),
            {
                "model_pose_ready",
                "selected_model_id",
                "selected_model_name",
                "model_reference_image",
                "reference_frontimage",
                "reference_45_image",
                "reference_back_image",
                "model_prompt",
                "model_profile",
                "model_hairstyle",
                "model_body_type",
                "model_temperament",
                "model_suitable_products",
                "model_fit_tags",
                "selected_pose_id",
                "selected_pose_name",
                "pose_prompt",
                "pose_profile",
            },
        )
        self.assertEqual(parameters["model_pose_ready"], "1")
        self.assertEqual(parameters["selected_model_id"], "M001")
        self.assertEqual(parameters["model_reference_image"], model.reference_frontimage)
        self.assertEqual(parameters["reference_frontimage"], model.reference_frontimage)
        self.assertEqual(parameters["reference_45_image"], model.reference_45_image)
        self.assertEqual(parameters["reference_back_image"], model.reference_back_image)
        self.assertEqual(parameters["selected_pose_id"], "P004")


class CozeProviderModelPoseTest(unittest.IsolatedAsyncioTestCase):
    async def test_coze_provider_sends_model_pose_parameters_on_success(self) -> None:
        captured: dict[str, object] = {}

        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            captured["extra_parameters"] = extra_parameters
            return _workflow_result()

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(
                vision_provider_name="coze",
                marketing_provider_name="coze",
                model_selector=_FakeModelSelector(_model()),
                pose_selector=_FakePoseSelector(_pose()),
            )
            result = await provider.generate_product_assets(_generation_request())

        self.assertTrue(result.success)
        parameters = captured["extra_parameters"]
        self.assertEqual(parameters["model_pose_ready"], "1")
        self.assertEqual(parameters["selected_model_id"], "M001")
        self.assertEqual(parameters["selected_model_name"], "测试模特")
        self.assertEqual(parameters["reference_frontimage"], "https://example.test/model-front.png")
        self.assertEqual(parameters["reference_45_image"], "https://example.test/model-45.png")
        self.assertEqual(parameters["reference_back_image"], "https://example.test/model-back.png")
        self.assertEqual(parameters["selected_pose_id"], "P004")
        self.assertEqual(parameters["selected_pose_name"], "测试动作")
        self.assertEqual(parameters["marketing_mode"], "coze")

    async def test_coze_provider_falls_back_when_model_pose_selection_fails(self) -> None:
        captured: dict[str, object] = {}

        async def fake_run_workflow(front_file_id: str, back_file_id: str, extra_parameters=None):
            captured["extra_parameters"] = extra_parameters
            return _workflow_result()

        with (
            patch("backend.ai.providers.coze.upload_file", side_effect=_fake_upload_file),
            patch("backend.ai.providers.coze.run_workflow", side_effect=fake_run_workflow),
        ):
            provider = CozeProvider(
                vision_provider_name="coze",
                marketing_provider_name="coze",
                model_selector=_FailingModelSelector(),
                pose_selector=_FakePoseSelector(_pose()),
            )
            result = await provider.generate_product_assets(_generation_request())

        self.assertTrue(result.success)
        self.assertEqual(result.images, ["image-1", "image-2", "image-3", "image-4"])
        self.assertEqual(captured["extra_parameters"]["model_pose_ready"], "0")
        self.assertEqual(captured["extra_parameters"]["marketing_mode"], "coze")


def _model() -> ModelProfile:
    return ModelProfile(
        model_id="M001",
        model_name="测试模特",
        reference_frontimage="https://example.test/model-front.png",
        reference_45_image="https://example.test/model-45.png",
        reference_back_image="https://example.test/model-back.png",
        visual_age="21-24",
        temperament="测试气质",
        hairstyle="测试发型",
        hair_color="测试发色",
        body_type="测试体型",
        fit_tags="测试标签",
        suitable_products="测试商品",
        model_prompt="测试模特prompt",
        model_profile="测试模特档案",
    )


def _pose() -> PoseProfile:
    return PoseProfile(
        pose_id="P004",
        pose_name="测试动作",
        pose_prompt="测试动作prompt",
        pose_profile="测试动作档案",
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
        "marketing": {"wechat_copy": "Coze朋友圈"},
        "usage": {"token_count": 0},
    }


class _FakeModelSelector:
    def __init__(self, model: ModelProfile) -> None:
        self.model = model

    def select_random(self) -> ModelProfile:
        return self.model


class _FakePoseSelector:
    def __init__(self, pose: PoseProfile) -> None:
        self.pose = pose

    def select_random(self) -> PoseProfile:
        return self.pose


class _FailingModelSelector:
    def select_random(self) -> ModelProfile:
        raise ModelPoseCatalogError("model catalog failed")


if __name__ == "__main__":
    unittest.main()
