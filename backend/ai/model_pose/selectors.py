import random

from .repositories import ModelRepository, PoseRepository
from .schemas import ModelPoseCatalogError, ModelProfile, PoseProfile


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
