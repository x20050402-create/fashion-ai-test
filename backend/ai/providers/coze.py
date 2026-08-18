from typing import Any

from ...coze_client import UploadedFileData, run_workflow, upload_file
from ..schemas import GenerationImageInput, GenerationRequest, GenerationResult


class CozeProvider:
    async def generate_product_assets(self, request: GenerationRequest) -> GenerationResult:
        front_file_id = await upload_file(
            _to_coze_uploaded_file(request.front_image),
            image_name="front_image",
        )
        back_file_id = (
            await upload_file(_to_coze_uploaded_file(request.back_image), image_name="back_image")
            if request.back_image
            else front_file_id
        )

        result = await run_workflow(front_file_id, back_file_id)
        return _to_generation_result(result)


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

