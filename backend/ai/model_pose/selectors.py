import random

from .repositories import ModelRepository, PoseRepository
from .schemas import ModelPoseCatalogError, ModelProfile, PoseProfile
from ..schemas import BrandModeError

BAIXIAOT_MODEL_IDS = frozenset({'M001', 'M004', 'M005', 'M006', 'M007'})


class ModelSelector:
    def __init__(
        self,
        repository: ModelRepository | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.repository = repository or ModelRepository()
        self.rng = rng or random.SystemRandom()

    def select_random(self) -> ModelProfile:
        models = self.repository.get_all_models()
        if not models:
            raise ModelPoseCatalogError("Model catalog is empty.")
        return self.rng.choice(models)

    def select_baixiaot(self) -> ModelProfile:
        models = self.repository.get_all_models()
        missing = BAIXIAOT_MODEL_IDS - {m.model_id for m in models}
        if missing:
            raise BrandModeError('品牌模特配置缺失：' + ', '.join(sorted(missing)))
        return self.rng.choice([m for m in models if m.model_id in BAIXIAOT_MODEL_IDS])


class PoseSelector:
    def __init__(
        self,
        repository: PoseRepository | None = None,
        rng: random.Random | None = None,
    ) -> None:
        self.repository = repository or PoseRepository()
        self.rng = rng or random.SystemRandom()

    def select_random(self) -> PoseProfile:
        poses = self.repository.get_all_poses()
        if not poses:
            raise ModelPoseCatalogError("Pose catalog is empty.")
        return self.rng.choice(poses)
