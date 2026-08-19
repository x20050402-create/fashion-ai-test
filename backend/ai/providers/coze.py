import logging
import time
from typing import Any

from ...coze_client import UploadedFileData, run_workflow, upload_file
from ..config import get_vision_provider_name
from ..schemas import (
    FASHION_ANALYSIS_FIELDS,
    FashionAnalysis,
    GenerationImageInput,
    GenerationRequest,
    GenerationResult,
)
from .gemini_vision import GeminiVisionProvider


logger = logging.getLogger(__name__)

COZE_VISION_FIELD_MAPPING = {
    "fashion_analysis": "fashion_analysis",
    "silhouette_observation": "silhouette_obs",
    "neckline_observation": "neckline_obs",
    "garment_length_observation": "garment_len_obs",
    "hem_observation": "hem_obs",
    "pattern_observation": "pattern_obs",
    "fabric_visual_observation": "fabric_visual_obs",
    "design_detail_observation": "design_detail_obs",
    "proportion_observation": "proportion_obs",
    "product_type": "product_type",
}


class CozeProvider:
    def __init__(
        self,
        *,
        gemini_provider: GeminiVisionProvider | None = None,
        vision_provider_name: str | None = None,
    ) -> None:
        self._gemini_provider = gemini_provider
        self._vision_provider_name = vision_provider_name

    async def generate_product_assets(self, request: GenerationRequest) -> GenerationResult:
        workflow_extra_parameters = await self._build_vision_workflow_parameters(request)

        front_file_id = await upload_file(
            _to_coze_uploaded_file(request.front_image),
            image_name="front_image",
        )
        back_file_id = (
            await upload_file(_to_coze_uploaded_file(request.back_image), image_name="back_image")
            if request.back_image
            else front_file_id
        )

        result = await run_workflow(front_file_id, back_file_id, workflow_extra_parameters)
        return _to_generation_result(result)

    async def _build_vision_workflow_parameters(self, request: GenerationRequest) -> dict[str, str] | None:
        vision_provider = self._vision_provider_name or get_vision_provider_name()
        if vision_provider != "gemini":
            logger.info(
                "Vision provider selected: vision_provider=%s gemini_success=%s "
                "gemini_elapsed=%.3f gemini_fields_complete=%s coze_fallback_used=%s "
                "vision_ready_sent=%s",
                vision_provider,
                False,
                0.0,
                False,
                False,
                False,
            )
            return None

        gemini_provider = self._gemini_provider or GeminiVisionProvider()
        started_at = time.perf_counter()
        try:
            fashion_analysis = await gemini_provider.analyze_product(
                request.front_image,
                request.back_image,
            )
        except Exception as exc:
            elapsed = _gemini_elapsed_seconds(gemini_provider, started_at)
            logger.warning(
                "Gemini vision fallback used: vision_provider=%s gemini_success=%s "
                "gemini_elapsed=%.3f gemini_fields_complete=%s coze_fallback_used=%s "
                "vision_ready_sent=%s error_type=%s",
                vision_provider,
                False,
                elapsed,
                False,
                True,
                False,
                type(exc).__name__,
            )
            return None

        fields_complete = _fashion_analysis_fields_complete(fashion_analysis)
        if not fields_complete:
            elapsed = _gemini_elapsed_seconds(gemini_provider, started_at)
            logger.warning(
                "Gemini vision fallback used: vision_provider=%s gemini_success=%s "
                "gemini_elapsed=%.3f gemini_fields_complete=%s coze_fallback_used=%s "
                "vision_ready_sent=%s error_type=%s",
                vision_provider,
                True,
                elapsed,
                False,
                True,
                False,
                "IncompleteFashionAnalysisFields",
            )
            return None

        elapsed = _gemini_elapsed_seconds(gemini_provider, started_at)
        logger.info(
            "Gemini vision succeeded: vision_provider=%s gemini_success=%s "
            "gemini_elapsed=%.3f gemini_fields_complete=%s coze_fallback_used=%s "
            "vision_ready_sent=%s",
            vision_provider,
            True,
            elapsed,
            True,
            False,
            True,
        )
        return _to_coze_vision_parameters(fashion_analysis)


def _to_coze_uploaded_file(image: GenerationImageInput) -> UploadedFileData:
    return UploadedFileData(
        filename=image.filename,
        content_type=image.content_type,
        data=image.data,
    )


def _to_generation_result(result: dict[str, Any]) -> GenerationResult:
    usage = result.get("usage")
    marketing = result.get("marketing")
    images = result.get("images")

    return GenerationResult(
        success=result.get("success") is True,
        images=list(images) if isinstance(images, list) else [],
        marketing=dict(marketing) if isinstance(marketing, dict) else {},
        usage=dict(usage) if isinstance(usage, dict) else {},
        provider_metadata={
            "provider": "coze",
            "execute_id": result.get("execute_id", ""),
        },
        compatibility_fields={
            "execute_id": result.get("execute_id", ""),
        },
    )


def _to_coze_vision_parameters(fashion_analysis: FashionAnalysis) -> dict[str, str]:
    payload = fashion_analysis.to_dict()
    parameters = {
        coze_field_name: str(payload[standard_field_name])
        for standard_field_name, coze_field_name in COZE_VISION_FIELD_MAPPING.items()
    }
    parameters["vision_ready"] = "1"
    parameters["style_tags"] = _style_tags_to_coze_string(fashion_analysis.style_tags)
    return parameters


def _style_tags_to_coze_string(style_tags: list[str]) -> str:
    return "、".join(tag.strip() for tag in style_tags if tag.strip())


def _fashion_analysis_fields_complete(fashion_analysis: FashionAnalysis) -> bool:
    payload = fashion_analysis.to_dict()
    for field_name in FASHION_ANALYSIS_FIELDS:
        value = payload.get(field_name)
        if field_name == "style_tags":
            if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
                return False
            continue
        if not isinstance(value, str):
            return False
    return True


def _gemini_elapsed_seconds(provider: GeminiVisionProvider, started_at: float) -> float:
    diagnostics = getattr(provider, "last_diagnostics", None)
    if diagnostics is not None:
        return diagnostics.elapsed_seconds
    return time.perf_counter() - started_at
