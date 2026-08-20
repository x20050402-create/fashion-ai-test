import json
from pathlib import Path
from typing import Any

from .schemas import ModelPoseCatalogError, ModelProfile, PoseProfile


BACKEND_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_MODELS_PATH = BACKEND_ROOT / "data" / "models.json"
DEFAULT_POSES_PATH = BACKEND_ROOT / "data" / "poses.json"


class ModelRepository:
    def __init__(self, catalog_path: Path | str = DEFAULT_MODELS_PATH) -> None:
        self.catalog_path = Path(catalog_path)
        self._models: list[ModelProfile] | None = None

    def get_all_models(self) -> list[ModelProfile]:
        return list(self._load_models())

    def get_model_by_id(self, model_id: str) -> ModelProfile | None:
        normalized_id = model_id.strip()
        for model in self._load_models():
            if model.model_id == normalized_id:
                return model
        return None

    def _load_models(self) -> list[ModelProfile]:
        if self._models is None:
            payload = _read_json_array(self.catalog_path, "models")
            self._models = [ModelProfile.from_dict(item) for item in payload]
        return self._models


class PoseRepository:
    def __init__(self, catalog_path: Path | str = DEFAULT_POSES_PATH) -> None:
        self.catalog_path = Path(catalog_path)
        self._poses: list[PoseProfile] | None = None

    def get_all_poses(self) -> list[PoseProfile]:
        return list(self._load_poses())

    def get_pose_by_id(self, pose_id: str) -> PoseProfile | None:
        normalized_id = pose_id.strip()
        for pose in self._load_poses():
            if pose.pose_id == normalized_id:
                return pose
        return None

    def _load_poses(self) -> list[PoseProfile]:
        if self._poses is None:
            payload = _read_json_array(self.catalog_path, "poses")
            self._poses = [PoseProfile.from_dict(item) for item in payload]
        return self._poses


def _read_json_array(path: Path, catalog_name: str) -> list[dict[str, Any]]:
    try:
        with path.open("r", encoding="utf-8") as file:
            payload = json.load(file)
    except OSError as exc:
        raise ModelPoseCatalogError(f"Could not read {catalog_name} catalog: {path}") from exc
    except ValueError as exc:
        raise ModelPoseCatalogError(f"{catalog_name} catalog is not valid JSON: {path}") from exc

    if not isinstance(payload, list):
        raise ModelPoseCatalogError(f"{catalog_name} catalog must be a JSON array.")
    if not payload:
        raise ModelPoseCatalogError(f"{catalog_name} catalog must not be empty.")
    if not all(isinstance(item, dict) for item in payload):
        raise ModelPoseCatalogError(f"{catalog_name} catalog entries must be objects.")
    return payload
