from dataclasses import dataclass
from typing import Any


MODEL_PROFILE_FIELDS = (
    "model_id",
    "model_name",
    "reference_frontimage",
    "reference_45_image",
    "reference_back_image",
    "visual_age",
    "temperament",
    "hairstyle",
    "hair_color",
    "body_type",
    "fit_tags",
    "suitable_products",
    "model_prompt",
    "model_profile",
)

POSE_PROFILE_FIELDS = (
    "pose_id",
    "pose_name",
    "pose_prompt",
    "pose_profile",
)


class ModelPoseCatalogError(ValueError):
    pass


@dataclass(frozen=True)
class ModelProfile:
    model_id: str
    model_name: str
    reference_frontimage: str
    reference_45_image: str
    reference_back_image: str
    visual_age: str
    temperament: str
    hairstyle: str
    hair_color: str
    body_type: str
    fit_tags: str
    suitable_products: str
    model_prompt: str
    model_profile: str

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "ModelProfile":
        _validate_string_fields(value, MODEL_PROFILE_FIELDS, "ModelProfile")
        return cls(**{field_name: value[field_name] for field_name in MODEL_PROFILE_FIELDS})

    def to_dict(self) -> dict[str, str]:
        return {field_name: getattr(self, field_name) for field_name in MODEL_PROFILE_FIELDS}


@dataclass(frozen=True)
class PoseProfile:
    pose_id: str
    pose_name: str
    pose_prompt: str
    pose_profile: str

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "PoseProfile":
        _validate_string_fields(value, POSE_PROFILE_FIELDS, "PoseProfile")
        return cls(**{field_name: value[field_name] for field_name in POSE_PROFILE_FIELDS})

    def to_dict(self) -> dict[str, str]:
        return {field_name: getattr(self, field_name) for field_name in POSE_PROFILE_FIELDS}


@dataclass(frozen=True)
class ModelPoseSelectionResult:
    model: ModelProfile
    pose: PoseProfile


def _validate_string_fields(value: dict[str, Any], fields: tuple[str, ...], schema_name: str) -> None:
    if not isinstance(value, dict):
        raise ModelPoseCatalogError(f"{schema_name} entry must be an object.")

    missing_fields = [field_name for field_name in fields if field_name not in value]
    if missing_fields:
        raise ModelPoseCatalogError(
            f"{schema_name} entry is missing required fields: {', '.join(missing_fields)}"
        )

    unexpected_fields = sorted(set(value) - set(fields))
    if unexpected_fields:
        raise ModelPoseCatalogError(
            f"{schema_name} entry contains unexpected fields: {', '.join(unexpected_fields)}"
        )

    for field_name in fields:
        field_value = value[field_name]
        if not isinstance(field_value, str) or not field_value.strip():
            raise ModelPoseCatalogError(f"{schema_name} field {field_name} must be a non-empty string.")
