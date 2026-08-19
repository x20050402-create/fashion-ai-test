import json
import logging
import os
import time
from dataclasses import dataclass
from typing import Any

import httpx


COZE_UPLOAD_URL = "https://api.coze.cn/v1/files/upload"
COZE_WORKFLOW_URL = "https://api.coze.cn/v1/workflow/run"
REQUEST_TIMEOUT_SECONDS = 300

logger = logging.getLogger(__name__)


class CozeConfigError(RuntimeError):
    pass


class CozeUploadError(RuntimeError):
    pass


class CozeWorkflowError(RuntimeError):
    pass


@dataclass(frozen=True)
class UploadedFileData:
    filename: str
    content_type: str
    data: bytes


def _get_token() -> str:
    token = os.getenv("COZE_TOKEN", "").strip()
    if not token:
        raise CozeConfigError("COZE_TOKEN is not configured.")
    return token


def _get_workflow_id() -> str:
    workflow_id = os.getenv("COZE_WORKFLOW_ID", "").strip()
    if not workflow_id:
        raise CozeConfigError("COZE_WORKFLOW_ID is not configured.")
    return workflow_id


def _auth_headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {_get_token()}"}


async def upload_file(file_data: UploadedFileData, image_name: str = "unknown") -> str:
    files = {
        "file": (
            file_data.filename,
            file_data.data,
            file_data.content_type,
        )
    }

    started_at = time.perf_counter()
    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.post(
                COZE_UPLOAD_URL,
                headers=_auth_headers(),
                files=files,
            )
    except httpx.TimeoutException as exc:
        elapsed = time.perf_counter() - started_at
        _log_upload_failure(image_name=image_name, exc=exc, elapsed=elapsed)
        raise TimeoutError("Coze file upload timed out.") from exc
    except httpx.HTTPError as exc:
        elapsed = time.perf_counter() - started_at
        _log_upload_failure(image_name=image_name, exc=exc, elapsed=elapsed)
        raise CozeUploadError("Coze file upload request failed.") from exc

    elapsed = time.perf_counter() - started_at
    if response.status_code != 200:
        _log_upload_failure(
            image_name=image_name,
            error_type="HTTPStatusError",
            message=f"Coze file upload returned HTTP {response.status_code}.",
            response=response,
            elapsed=elapsed,
        )
        raise CozeUploadError("Coze file upload failed.")

    try:
        payload = response.json()
    except ValueError as exc:
        _log_upload_failure(image_name=image_name, exc=exc, response=response, elapsed=elapsed)
        raise CozeUploadError("Coze file upload returned invalid JSON.") from exc

    if payload.get("code") != 0:
        _log_upload_failure(
            image_name=image_name,
            error_type="CozeBusinessError",
            message=str(payload.get("msg", "")),
            response=response,
            elapsed=elapsed,
        )
        raise CozeUploadError("Coze file upload returned an error.")

    file_id = (payload.get("data") or {}).get("id")
    if not file_id:
        _log_upload_failure(
            image_name=image_name,
            error_type="MissingFileId",
            message="Coze file upload response did not include data.id.",
            response=response,
            elapsed=elapsed,
        )
        raise CozeUploadError("Coze file upload response did not include data.id.")

    return str(file_id)


def _log_upload_failure(
    *,
    image_name: str,
    elapsed: float,
    exc: BaseException | None = None,
    response: httpx.Response | None = None,
    error_type: str | None = None,
    message: str | None = None,
) -> None:
    if response is None and exc is not None:
        response = getattr(exc, "response", None)

    status_code = response.status_code if response is not None else None
    response_body = response.text if response is not None else None

    logger.warning(
        "Coze file upload failed:\n"
        "image=%s\n"
        "type=%s\n"
        "message=%s\n"
        "status_code=%s\n"
        "response_body=%s\n"
        "elapsed=%.3fs",
        image_name,
        type(exc).__name__ if exc is not None else error_type,
        str(exc) if exc is not None else message,
        status_code,
        response_body,
        elapsed,
    )


async def run_workflow(
    front_file_id: str,
    back_file_id: str,
    extra_parameters: dict[str, str] | None = None,
) -> dict[str, Any]:
    parameters = {
        "front_image1": json.dumps({"file_id": front_file_id}, ensure_ascii=False),
        "back_image1": json.dumps({"file_id": back_file_id}, ensure_ascii=False),
    }
    if extra_parameters:
        parameters.update(extra_parameters)

    body = {
        "workflow_id": _get_workflow_id(),
        "parameters": parameters,
    }

    try:
        async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as client:
            response = await client.post(
                COZE_WORKFLOW_URL,
                headers={**_auth_headers(), "Content-Type": "application/json"},
                json=body,
            )
    except httpx.TimeoutException as exc:
        raise TimeoutError("Coze workflow request timed out.") from exc
    except httpx.HTTPError as exc:
        logger.warning("Coze workflow request failed: %s", exc)
        raise CozeWorkflowError("Coze workflow request failed.") from exc

    if response.status_code != 200:
        logger.warning("Coze workflow returned HTTP %s", response.status_code)
        raise CozeWorkflowError("Coze workflow failed.")

    try:
        payload = response.json()
    except ValueError as exc:
        raise CozeWorkflowError("Coze workflow returned invalid JSON.") from exc

    _log_raw_workflow_response(payload)

    if payload.get("code") != 0:
        logger.warning("Coze workflow returned business error: %s", payload.get("msg"))
        raise CozeWorkflowError("Coze workflow returned an error.")

    inner_data = _parse_inner_data(payload.get("data"))
    workflow_result = _extract_workflow_result(inner_data)

    return {
        "success": True,
        "execute_id": payload.get("execute_id", ""),
        "images": _extract_images(workflow_result),
        "marketing": _extract_marketing(workflow_result),
        "usage": payload.get("usage") or {
            "input_count": 0,
            "output_count": 0,
            "token_count": 0,
        },
    }


def _parse_inner_data(raw_data: Any) -> dict[str, Any]:
    if isinstance(raw_data, dict):
        return raw_data
    if not isinstance(raw_data, str) or not raw_data:
        return {}
    try:
        parsed = json.loads(raw_data)
    except ValueError as exc:
        raise CozeWorkflowError("Coze workflow data field is not valid JSON.") from exc
    return parsed if isinstance(parsed, dict) else {}


def _log_raw_workflow_response(payload: Any) -> None:
    try:
        raw_json = json.dumps(payload, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        raw_json = repr(payload)

    logger.info("Coze workflow/run raw JSON response:\n%s", raw_json)

    if not isinstance(payload, dict):
        logger.info("Coze workflow/run raw JSON top-level type: %s", type(payload))
        return

    raw_data = payload.get("data")
    logger.info("Coze workflow/run raw payload.data type: %s", type(raw_data))

    candidates: list[tuple[str, Any]] = [("payload", payload)]
    if isinstance(raw_data, dict):
        candidates.append(("payload.data", raw_data))
    elif isinstance(raw_data, str) and raw_data.strip():
        try:
            parsed_data = json.loads(raw_data)
        except ValueError:
            logger.info("Coze workflow/run payload.data is a string but not valid JSON.")
        else:
            logger.info("Coze workflow/run parsed payload.data type: %s", type(parsed_data))
            candidates.append(("json.loads(payload.data)", parsed_data))
            if isinstance(parsed_data, dict):
                nested_data = parsed_data.get("data")
                if isinstance(nested_data, dict):
                    candidates.append(("json.loads(payload.data).data", nested_data))
                elif isinstance(nested_data, str) and nested_data.strip():
                    try:
                        parsed_nested_data = json.loads(nested_data)
                    except ValueError:
                        logger.info(
                            "Coze workflow/run json.loads(payload.data).data is a string "
                            "but not valid JSON."
                        )
                    else:
                        logger.info(
                            "Coze workflow/run parsed nested data type: %s",
                            type(parsed_nested_data),
                        )
                        candidates.append(
                            ("json.loads(json.loads(payload.data).data)", parsed_nested_data)
                        )

    for source_name, candidate in candidates:
        if not isinstance(candidate, dict):
            continue
        if any(key in candidate for key in ("data1", "data2", "data3", "data4")):
            logger.info("Coze workflow/run data variable source: %s", source_name)
            for key in ("data1", "data2", "data3", "data4"):
                value = candidate.get(key)
                logger.info("%s type: %s", key, type(value))
                logger.info("%s value: %r", key, value)
            return

    logger.info(
        "Coze workflow/run did not find data1/data2/data3/data4 in raw payload, "
        "payload.data, or nested data."
    )


def _extract_workflow_result(inner_data: dict[str, Any]) -> dict[str, Any]:
    if any(key in inner_data for key in ("data1", "data2", "data3", "data4")):
        return inner_data

    nested_data = inner_data.get("data")
    if isinstance(nested_data, dict):
        return nested_data
    if isinstance(nested_data, str) and nested_data.strip():
        try:
            parsed = json.loads(nested_data)
        except ValueError:
            return inner_data
        if isinstance(parsed, dict):
            return parsed

    return inner_data


def _extract_images(workflow_result: dict[str, Any]) -> list[str]:
    images: list[str] = []
    for key in ("data1", "data2", "data3", "data4"):
        image_url = _as_image_url(workflow_result.get(key))
        if image_url:
            images.append(image_url)
    return images


def _as_image_url(value: Any) -> str:
    if isinstance(value, str):
        stripped = value.strip()
        if not stripped:
            return ""
        if stripped.startswith("{"):
            try:
                parsed = json.loads(stripped)
            except ValueError:
                return stripped
            return _as_image_url(parsed)
        return stripped
    if isinstance(value, dict):
        for key in ("url", "uri", "image_url"):
            image_url = value.get(key)
            if isinstance(image_url, str) and image_url.strip():
                return image_url.strip()
    if isinstance(value, list):
        for item in value:
            image_url = _as_image_url(item)
            if image_url:
                return image_url
    return ""


def _extract_marketing(workflow_result: dict[str, Any]) -> dict[str, Any]:
    excluded_keys = {
        "data1",
        "data2",
        "data3",
        "data4",
        "success",
        "content",
        "content_type",
        "data",
        "original_result",
        "type_for_model",
    }

    marketing: dict[str, Any] = {}
    nested_marketing = workflow_result.get("marketing")
    if isinstance(nested_marketing, dict):
        marketing.update(nested_marketing)

    for key, value in workflow_result.items():
        if key in excluded_keys or key == "marketing":
            continue
        if value is None or value == "":
            continue
        marketing[key] = value

    return marketing
