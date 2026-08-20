import json
import logging
import time
from dataclasses import dataclass
from typing import Any

from ...coze_client import UploadedFileData, run_workflow, upload_file
from ..config import get_marketing_provider_name, get_vision_provider_name
from ..footwear import select_footwear
from ..model_pose import ModelPoseSelectionResult, ModelSelector, PoseSelector, model_pose_to_coze_parameters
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
        model_selector: ModelSelector | None = None,
        pose_selector: PoseSelector | None = None,
    ) -> None:
        self._gemini_provider = gemini_provider
        self._qwen_marketing_provider = qwen_marketing_provider
        self._vision_provider_name = vision_provider_name
        self._marketing_provider_name = marketing_provider_name
        self._model_selector = model_selector
        self._pose_selector = pose_selector

    async def generate_product_assets(self, request: GenerationRequest) -> GenerationResult:
        vision_context = await self._build_vision_workflow_context(request)
        marketing_context = await self._build_marketing_workflow_context(vision_context.fashion_analysis)
        model_pose_context = self._build_model_pose_workflow_context()
        footwear_context = self._build_footwear_workflow_context(vision_context.fashion_analysis)
        workflow_parameters = _with_marketing_mode(
            vision_context.extra_parameters,
            marketing_context.coze_marketing_mode,
        )
        workflow_parameters.update(model_pose_context.extra_parameters)
        workflow_parameters.update(footwear_context.extra_parameters)

        front_file_id = await upload_file(
            _to_coze_uploaded_file(request.front_image),
            image_name="front_image",
        )
        back_file_id = (
            await upload_file(_to_coze_uploaded_file(request.back_image), image_name="back_image")
            if request.back_image
            else front_file_id
        )

        result = await run_workflow(front_file_id, back_file_id, workflow_parameters)
        return _to_generation_result(result, marketing_context)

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

    async def _build_marketing_workflow_context(
        self,
        fashion_analysis: FashionAnalysis | None,
    ) -> "MarketingWorkflowContext":
        marketing_provider = self._marketing_provider_name or get_marketing_provider_name()
        if marketing_provider != "qwen":
            logger.info(
                "Marketing provider selected: marketing_provider=%s qwen_marketing_started=%s "
                "coze_marketing_mode=%s marketing_fallback_used=%s",
                marketing_provider,
                False,
                "coze",
                False,
            )
            return MarketingWorkflowContext(coze_marketing_mode="coze")

        if fashion_analysis is None:
            logger.info(
                "Qwen marketing skipped: marketing_provider=%s qwen_marketing_started=%s "
                "qwen_marketing_success=%s coze_marketing_mode=%s marketing_fallback_used=%s "
                "marketing_error_type=%s",
                marketing_provider,
                False,
                False,
                "coze",
                True,
                "MissingFashionAnalysis",
            )
            return MarketingWorkflowContext(
                coze_marketing_mode="coze",
                qwen_started=False,
                qwen_success=False,
                fallback_used=True,
                error_type="MissingFashionAnalysis",
            )

        provider = self._qwen_marketing_provider or QwenMarketingProvider()
        logger.info(
            "Qwen marketing started: marketing_provider=%s qwen_marketing_started=%s",
            marketing_provider,
            True,
        )
        started_at = time.perf_counter()
        try:
            qwen_marketing = await provider.generate_copy(fashion_analysis)
        except Exception as exc:
            qwen_elapsed = _qwen_elapsed_seconds(provider, started_at)
            logger.warning(
                "Qwen marketing failed: marketing_provider=%s qwen_marketing_started=%s "
                "qwen_marketing_success=%s qwen_marketing_elapsed=%.3f "
                "coze_marketing_mode=%s marketing_fallback_used=%s marketing_error_type=%s",
                "qwen",
                True,
                False,
                qwen_elapsed,
                "coze",
                True,
                type(exc).__name__,
            )
            return MarketingWorkflowContext(
                coze_marketing_mode="coze",
                qwen_started=True,
                qwen_success=False,
                qwen_elapsed=qwen_elapsed,
                fallback_used=True,
                error_type=type(exc).__name__,
            )

        qwen_elapsed = _qwen_elapsed_seconds(provider, started_at)
        logger.info(
            "Qwen marketing succeeded: marketing_provider=%s qwen_marketing_started=%s "
            "qwen_marketing_success=%s qwen_marketing_elapsed=%.3f "
            "coze_marketing_mode=%s marketing_fallback_used=%s",
            "qwen",
            True,
            True,
            qwen_elapsed,
            "qwen",
            False,
        )
        return MarketingWorkflowContext(
            coze_marketing_mode="qwen",
            qwen_marketing=qwen_marketing,
            qwen_started=True,
            qwen_success=True,
            qwen_elapsed=qwen_elapsed,
            fallback_used=False,
        )

    def _build_model_pose_workflow_context(self) -> "ModelPoseWorkflowContext":
        try:
            model_selector = self._model_selector or ModelSelector()
            pose_selector = self._pose_selector or PoseSelector()
            selected_model = model_selector.select_random()
            selected_pose = pose_selector.select_random()
            selection = ModelPoseSelectionResult(model=selected_model, pose=selected_pose)
            parameters = model_pose_to_coze_parameters(selection)
        except Exception as exc:
            logger.warning(
                "Model pose selection fallback used: model_pose_ready=%s error_type=%s",
                "0",
                type(exc).__name__,
            )
            return ModelPoseWorkflowContext(extra_parameters={"model_pose_ready": "0"})

        logger.info(
            "Model pose selection succeeded: model_pose_ready=%s selected_model_id=%s selected_pose_id=%s",
            "1",
            selected_model.model_id,
            selected_pose.pose_id,
        )
        return ModelPoseWorkflowContext(extra_parameters=parameters)

    def _build_footwear_workflow_context(self, fashion_analysis: FashionAnalysis | None) -> "FootwearWorkflowContext":
        product_type, style_tags = _footwear_inputs_from_fashion_analysis(fashion_analysis)
        shoe = select_footwear(product_type, style_tags)
        logger.info(
            "Footwear selection succeeded: shoe_id=%s product_type_present=%s style_tags_present=%s",
            shoe.get("shoe_id", ""),
            bool(product_type),
            bool(style_tags),
        )
        return FootwearWorkflowContext(
            extra_parameters={
                "shoe": json.dumps(shoe, ensure_ascii=False),
            },
            shoe=shoe,
        )


@dataclass(frozen=True)
class VisionWorkflowContext:
    extra_parameters: dict[str, str] | None
    fashion_analysis: FashionAnalysis | None


@dataclass(frozen=True)
class MarketingWorkflowContext:
    coze_marketing_mode: str
    qwen_marketing: MarketingCopy | None = None
    qwen_started: bool = False
    qwen_success: bool = False
    qwen_elapsed: float = 0.0
    fallback_used: bool = False
    error_type: str = ""


@dataclass(frozen=True)
class ModelPoseWorkflowContext:
    extra_parameters: dict[str, str]


@dataclass(frozen=True)
class FootwearWorkflowContext:
    extra_parameters: dict[str, str]
    shoe: dict[str, str]


def _to_coze_uploaded_file(image: GenerationImageInput) -> UploadedFileData:
    return UploadedFileData(
        filename=image.filename,
        content_type=image.content_type,
        data=image.data,
    )


def _to_generation_result(
    result: dict[str, Any],
    marketing_context: MarketingWorkflowContext,
) -> GenerationResult:
    usage = result.get("usage")
    marketing = result.get("marketing")
    images = result.get("images")
    final_marketing = dict(marketing) if isinstance(marketing, dict) else {}
    marketing_metadata: dict[str, Any] = {
        "marketing_provider": "qwen" if marketing_context.qwen_success else "coze",
        "marketing_fallback_used": marketing_context.fallback_used,
        "qwen_marketing_started": marketing_context.qwen_started,
        "qwen_marketing_success": marketing_context.qwen_success,
        "qwen_marketing_elapsed": marketing_context.qwen_elapsed,
        "coze_marketing_mode": marketing_context.coze_marketing_mode,
    }

    if marketing_context.error_type:
        marketing_metadata["marketing_error_type"] = marketing_context.error_type
    if marketing_context.qwen_started:
        marketing_metadata["qwen_marketing_schema_valid"] = marketing_context.qwen_success
    if marketing_context.qwen_marketing is not None:
        final_marketing = marketing_context.qwen_marketing.to_dict()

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


def _to_coze_vision_parameters(fashion_analysis: FashionAnalysis) -> dict[str, str]:
    payload = fashion_analysis.to_dict()
    parameters = {
        coze_field_name: str(payload[standard_field_name])
        for standard_field_name, coze_field_name in COZE_VISION_FIELD_MAPPING.items()
    }
    parameters["vision_ready"] = "1"
    parameters["style_tags"] = _style_tags_to_coze_string(fashion_analysis.style_tags)
    return parameters


def _with_marketing_mode(extra_parameters: dict[str, str] | None, marketing_mode: str) -> dict[str, str]:
    parameters = dict(extra_parameters) if extra_parameters else {}
    parameters["marketing_mode"] = marketing_mode
    return parameters


def _style_tags_to_coze_string(style_tags: list[str]) -> str:
    return "、".join(tag.strip() for tag in style_tags if tag.strip())


def _footwear_inputs_from_fashion_analysis(fashion_analysis: FashionAnalysis | None) -> tuple[str, list[str]]:
    if fashion_analysis is None:
        return "", []

    product_type = getattr(fashion_analysis, "product_type", "")
    if not isinstance(product_type, str):
        product_type = ""

    style_tags = getattr(fashion_analysis, "style_tags", [])
    if not isinstance(style_tags, list) or not all(isinstance(tag, str) for tag in style_tags):
        style_tags = []

    return product_type, list(style_tags)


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


def _qwen_elapsed_seconds(provider: QwenMarketingProvider, started_at: float) -> float:
    diagnostics = getattr(provider, "last_diagnostics", None)
    if diagnostics is not None:
        return diagnostics.elapsed_seconds
    return time.perf_counter() - started_at
