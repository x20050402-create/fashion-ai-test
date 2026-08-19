from dataclasses import dataclass, field
from typing import Any


FASHION_ANALYSIS_FIELDS = (
    "fashion_analysis",
    "silhouette_observation",
    "neckline_observation",
    "garment_length_observation",
    "hem_observation",
    "pattern_observation",
    "fabric_visual_observation",
    "design_detail_observation",
    "proportion_observation",
    "product_type",
    "style_tags",
)


class FashionAnalysisSchemaError(ValueError):
    pass


@dataclass(frozen=True)
class GenerationImageInput:
    filename: str
    content_type: str
    data: bytes


@dataclass(frozen=True)
class GenerationRequest:
    front_image: GenerationImageInput
    back_image: GenerationImageInput | None = None


@dataclass(frozen=True)
class FashionAnalysis:
    fashion_analysis: str
    silhouette_observation: str
    neckline_observation: str
    garment_length_observation: str
    hem_observation: str
    pattern_observation: str
    fabric_visual_observation: str
    design_detail_observation: str
    proportion_observation: str
    product_type: str
    style_tags: list[str]

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "FashionAnalysis":
        if not isinstance(value, dict):
            raise FashionAnalysisSchemaError("FashionAnalysis payload must be an object.")

        missing_fields = [field_name for field_name in FASHION_ANALYSIS_FIELDS if field_name not in value]
        if missing_fields:
            raise FashionAnalysisSchemaError(
                f"FashionAnalysis payload is missing required fields: {', '.join(missing_fields)}"
            )

        unexpected_fields = sorted(set(value) - set(FASHION_ANALYSIS_FIELDS))
        if unexpected_fields:
            raise FashionAnalysisSchemaError(
                f"FashionAnalysis payload contains unexpected fields: {', '.join(unexpected_fields)}"
            )

        string_fields = [field_name for field_name in FASHION_ANALYSIS_FIELDS if field_name != "style_tags"]
        for field_name in string_fields:
            if not isinstance(value[field_name], str):
                raise FashionAnalysisSchemaError(f"FashionAnalysis field {field_name} must be a string.")

        style_tags = value["style_tags"]
        if not isinstance(style_tags, list) or not all(isinstance(item, str) for item in style_tags):
            raise FashionAnalysisSchemaError("FashionAnalysis field style_tags must be a string array.")

        return cls(
            fashion_analysis=value["fashion_analysis"],
            silhouette_observation=value["silhouette_observation"],
            neckline_observation=value["neckline_observation"],
            garment_length_observation=value["garment_length_observation"],
            hem_observation=value["hem_observation"],
            pattern_observation=value["pattern_observation"],
            fabric_visual_observation=value["fabric_visual_observation"],
            design_detail_observation=value["design_detail_observation"],
            proportion_observation=value["proportion_observation"],
            product_type=value["product_type"],
            style_tags=list(style_tags),
        )

    def to_dict(self) -> dict[str, Any]:
        return {field_name: getattr(self, field_name) for field_name in FASHION_ANALYSIS_FIELDS}


@dataclass(frozen=True)
class GenerationResult:
    success: bool
    images: list[str]
    marketing: dict[str, Any]
    usage: dict[str, Any]
    provider_metadata: dict[str, Any] = field(default_factory=dict)
    compatibility_fields: dict[str, Any] = field(default_factory=dict)

    def to_api_response(self) -> dict[str, Any]:
        return {
            "success": self.success,
            "images": list(self.images),
            "marketing": dict(self.marketing),
            "usage": dict(self.usage),
            **dict(self.compatibility_fields),
        }
