import asyncio
import logging
import time
from contextlib import suppress
from dataclasses import dataclass
from typing import Any

from ...coze_client import UploadedFileData, run_workflow, upload_file
from ..config import get_marketing_provider_name, get_vision_provider_name
from ..schemas import (
    FASHION_ANALYSIS_FIELDS,
    FashionAnalysis,
    GenerationImageInput,
    GenerationRequest,
    GenerationResult,
    MarketingCopy,
)
from .gemini_vision import GeminiVisionProvider
from .qwen_marketing import QwenMarketingProvider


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
        qwen_marketing_provider: QwenMarketingProvider | None = None,
        vision_provider_name: str | None = None,
        marketing_provider_name: str | None = None,
    ) -> None:
        self._gemini_provider = gemini_provider
        self._qwen_marketing_provider = qwen_marketing_provider
        self._vision_provider_name = vision_provider_name
        self._marketing_provider_name = marketing_provider_name

    async def generate_product_assets(self, request: GenerationRequest) -> GenerationResult:
        vision_context = await self._build_vision_workflow_context(request)
        marketing_context = self._start_marketing_task(vision_context.fashion_analysis)

        front_file_id = await upload_file(
            _to_coze_uploaded_file(request.front_image),
            image_name="front_image",
        )
        back_file_id = (
            await upload_file(_to_coze_uploaded_file(request.back_image), image_name="back_image")
            if request.back_image
            else front_file_id
        )

        try:
            result = await run_workflow(front_file_id, back_file_id, vision_context.extra_parameters)
        except Exception:
            await _cancel_marketing_task(marketing_context)
            raise
        return await _to_generation_result(result, marketing_context)

    async def _build_vision_workflow_context(self, request: GenerationRequest) -> "VisionWorkflowContext":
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
            return VisionWorkflowContext(extra_parameters=None, fashion_analysis=None)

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
            return VisionWorkflowContext(extra_parameters=None, fashion_analysis=None)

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
            return VisionWorkflowContext(extra_parameters=None, fashion_analysis=None)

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
        return VisionWorkflowContext(
            extra_parameters=_to_coze_vision_parameters(fashion_analysis),
            fashion_analysis=fashion_analysis,
        )

    def _start_marketing_task(self, fashion_analysis: FashionAnalysis | None) -> "MarketingTaskContext | None":
        marketing_provider = self._marketing_provider_name or get_marketing_provider_name()
        if marketing_provider != "qwen":
            logger.info(
                "Marketing provider selected: marketing_provider=%s qwen_marketing_started=%s "
                "marketing_fallback_used=%s",
                marketing_provider,
                False,
                False,
            )
            return None

        if fashion_analysis is None:
            logger.info(
                "Qwen marketing skipped: marketing_provider=%s qwen_marketing_started=%s "
                "marketing_fallback_used=%s marketing_error_type=%s",
                marketing_provider,
                False,
                True,
                "MissingFashionAnalysis",
            )
            return None

        provider = self._qwen_marketing_provider or QwenMarketingProvider()
        logger.info(
            "Qwen marketing started: marketing_provider=%s qwen_marketing_started=%s",
            marketing_provider,
            True,
        )
        return MarketingTaskContext(
            provider=provider,
            task=asyncio.create_task(provider.generate_copy(fashion_analysis)),
            started_at=time.perf_counter(),
        )


@dataclass(frozen=True)
class VisionWorkflowContext:
    extra_parameters: dict[str, str] | None
    fashion_analysis: FashionAnalysis | None


@dataclass(frozen=True)
class MarketingTaskContext:
    provider: QwenMarketingProvider
    task: asyncio.Task[MarketingCopy]
    started_at: float


def _to_coze_uploaded_file(image: GenerationImageInput) -> UploadedFileData:
    return UploadedFileData(
        filename=image.filename,
        content_type=image.content_type,
        data=image.data,
    )


async def _to_generation_result(
    result: dict[str, Any],
    marketing_context: MarketingTaskContext | None = None,
) -> GenerationResult:
    usage = result.get("usage")
    marketing = result.get("marketing")
    images = result.get("images")
    final_marketing = dict(marketing) if isinstance(marketing, dict) else {}
    marketing_metadata: dict[str, Any] = {
        "marketing_provider": "coze",
        "marketing_fallback_used": False,
    }

    if marketing_context is not None:
        qwen_elapsed = 0.0
        try:
            qwen_marketing = await marketing_context.task
        except Exception as exc:
            qwen_elapsed = _qwen_elapsed_seconds(marketing_context)
            marketing_metadata.update(
                {
                    "marketing_provider": "coze",
                    "marketing_fallback_used": True,
                    "marketing_error_type": type(exc).__name__,
                    "qwen_marketing_elapsed": qwen_elapsed,
                    "qwen_marketing_schema_valid": False,
                }
            )
            logger.warning(
                "Qwen marketing fallback used: marketing_provider=%s qwen_marketing_success=%s "
                "qwen_marketing_elapsed=%.3f qwen_marketing_schema_valid=%s "
                "marketing_fallback_used=%s marketing_error_type=%s",
                "qwen",
                False,
                qwen_elapsed,
                False,
                True,
                type(exc).__name__,
            )
        else:
            qwen_elapsed = _qwen_elapsed_seconds(marketing_context)
            final_marketing = qwen_marketing.to_dict()
            marketing_metadata.update(
                {
                    "marketing_provider": "qwen",
                    "marketing_fallback_used": False,
                    "marketing_error_type": "",
                    "qwen_marketing_elapsed": qwen_elapsed,
                    "qwen_marketing_schema_valid": True,
                }
            )
            logger.info(
                "Qwen marketing succeeded: marketing_provider=%s qwen_marketing_success=%s "
                "qwen_marketing_elapsed=%.3f qwen_marketing_schema_valid=%s "
                "marketing_fallback_used=%s",
                "qwen",
                True,
                qwen_elapsed,
                True,
                False,
            )

    return GenerationResult(
        success=result.get("success") is True,
        images=list(images) if isinstance(images, list) else [],
        marketing=final_marketing,
        usage=dict(usage) if isinstance(usage, dict) else {},
        provider_metadata={
            "provider": "coze",
            "execute_id": result.get("execute_id", ""),
            **marketing_metadata,
        },
        compatibility_fields={
            "execute_id": result.get("execute_id", ""),
        },
    )


async def _cancel_marketing_task(marketing_context: MarketingTaskContext | None) -> None:
    if marketing_context is None or marketing_context.task.done():
        return
    marketing_context.task.cancel()
    with suppress(asyncio.CancelledError):
        await marketing_context.task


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


def _qwen_elapsed_seconds(marketing_context: MarketingTaskContext) -> float:
    diagnostics = getattr(marketing_context.provider, "last_diagnostics", None)
    if diagnostics is not None:
        return diagnostics.elapsed_seconds
    return time.perf_counter() - marketing_context.started_at
