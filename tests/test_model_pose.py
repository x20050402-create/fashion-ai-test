import random
import unittest

from backend.ai.model_pose import (
    ModelRepository,
    ModelSelector,
    PoseRepository,
    PoseSelector,
)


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
