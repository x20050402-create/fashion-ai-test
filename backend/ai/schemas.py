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

MARKETING_COPY_FIELDS = (
    "xiaohongshu_titles",
    "xiaohongshu_content",
    "wechat_copy",
)


class FashionAnalysisSchemaError(ValueError):
    pass


class MarketingCopySchemaError(ValueError):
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
    # Optional confirmed product facts/locks for the isolated direct provider.
    planning_context: dict[str, Any] = field(default_factory=dict)
    brand_mode: str = 'normal'

    def __post_init__(self):
        if self.brand_mode not in ('normal', 'baixiaot'):
            raise BrandModeError('不支持的 brand_mode；仅支持 normal 或 baixiaot。')


class BrandModeError(ValueError):
    pass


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
class MarketingCopy:
    xiaohongshu_titles: list[str]
    xiaohongshu_content: str
    wechat_copy: str

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "MarketingCopy":
        if not isinstance(value, dict):
            raise MarketingCopySchemaError("MarketingCopy payload must be an object.")

        missing_fields = [field_name for field_name in MARKETING_COPY_FIELDS if field_name not in value]
        if missing_fields:
            raise MarketingCopySchemaError(
                f"MarketingCopy payload is missing required fields: {', '.join(missing_fields)}"
            )

        unexpected_fields = sorted(set(value) - set(MARKETING_COPY_FIELDS))
        if unexpected_fields:
            raise MarketingCopySchemaError(
                f"MarketingCopy payload contains unexpected fields: {', '.join(unexpected_fields)}"
            )

        titles = value["xiaohongshu_titles"]
        if not isinstance(titles, list):
            raise MarketingCopySchemaError("MarketingCopy field xiaohongshu_titles must be a string array.")
        if len(titles) != 3:
            raise MarketingCopySchemaError("MarketingCopy field xiaohongshu_titles must contain exactly 3 titles.")
        if not all(isinstance(title, str) for title in titles):
            raise MarketingCopySchemaError("MarketingCopy field xiaohongshu_titles must contain only strings.")
        if any(not title.strip() for title in titles):
            raise MarketingCopySchemaError("MarketingCopy field xiaohongshu_titles must not contain empty titles.")

        xiaohongshu_content = value["xiaohongshu_content"]
        if not isinstance(xiaohongshu_content, str) or not xiaohongshu_content.strip():
            raise MarketingCopySchemaError("MarketingCopy field xiaohongshu_content must be a non-empty string.")

        wechat_copy = value["wechat_copy"]
        if not isinstance(wechat_copy, str) or not wechat_copy.strip():
            raise MarketingCopySchemaError("MarketingCopy field wechat_copy must be a non-empty string.")

        return cls(
            xiaohongshu_titles=list(titles),
            xiaohongshu_content=xiaohongshu_content,
            wechat_copy=wechat_copy,
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "xiaohongshu_titles": list(self.xiaohongshu_titles),
            "xiaohongshu_content": self.xiaohongshu_content,
            "wechat_copy": self.wechat_copy,
        }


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
