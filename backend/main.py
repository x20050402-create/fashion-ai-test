import asyncio
import time
import html
import io
import json
import logging
import os
import re
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from sqlite3 import IntegrityError
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, Form, HTTPException, Query, Request, UploadFile, status
from typing import Literal
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel

from .context_worker import ContextService
from .context_spool import StageBusy
from . import database as context_database
from .ai.orchestrator import AIOrchestrator
from .ai.brand_image import BrandImageError, compose_brand_image
from .ai.schemas import GenerationImageInput, GenerationRequest, BrandModeError
from .ai.prompts.product_first import InvalidBackImageError
from .auth import (
    clear_login_cookie,
    get_current_user_optional,
    public_user,
    require_current_user,
    set_login_cookie,
    hash_password,
    validate_auth_settings,
    verify_password,
)
from .ai.providers.direct_generation import DirectGenerationDisabledError
from .image_storage import (
    TOS_PRESIGNED_URL_EXPIRES_SECONDS,
    TosStorageClient,
    TosStorageConfigError,
    TosStorageError,
    build_tos_object_key,
    is_tos_storage_enabled,
    parse_tos_image_filename,
)
from .database import (
    GenerationRecord,
    User,
    adjust_user_credits,
    create_generation_record_and_decrement_credit,
    create_user,
    delete_generation_for_user,
    delete_user,
    GenerationDeleteConflict,
    get_generation_for_user,
    get_user_by_id,
    get_user_by_username,
    init_db,
    list_generations_for_user,
    list_users,
    set_user_expire_at,
    set_user_password_hash,
    set_user_status,
)


load_dotenv()
logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = BASE_DIR / "frontend"
ALLOWED_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp"}
MAX_UPLOAD_BYTES = 15 * 1024 * 1024
BEIJING_TZ = ZoneInfo("Asia/Shanghai")
IMAGE_PROXY_TIMEOUT_SECONDS = 15
IMAGE_PROXY_MAX_BYTES = 20 * 1024 * 1024
IMAGE_PROXY_MAX_REDIRECTS = 5
IMAGE_PROXY_SOURCE_HOSTS = {"s.coze.cn"}
IMAGE_PROXY_FINAL_HOST_SUFFIX = ".byteimg.com"
IMAGE_PROXY_FINAL_HOST = "byteimg.com"
IMAGE_PROXY_CONTENT_TYPES = {"image/jpeg", "image/png", "image/webp", "image/gif"}
GENERATED_IMAGE_EXTENSIONS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
DEFAULT_MIN_FREE_DISK_MB = 100
BYTES_PER_MB = 1024 * 1024
DEFAULT_TOS_UPLOAD_WORKERS = 2
MIN_TOS_UPLOAD_WORKERS = 1
MAX_TOS_UPLOAD_WORKERS = 4


def _get_tos_upload_workers() -> int:
    raw_value = os.getenv("TOS_UPLOAD_WORKERS", "").strip()
    if not raw_value:
        return DEFAULT_TOS_UPLOAD_WORKERS

    try:
        workers = int(raw_value)
    except ValueError:
        logger.warning(
            "Invalid TOS_UPLOAD_WORKERS value; using default: value=%r default=%s",
            raw_value,
            DEFAULT_TOS_UPLOAD_WORKERS,
        )
        return DEFAULT_TOS_UPLOAD_WORKERS

    if MIN_TOS_UPLOAD_WORKERS <= workers <= MAX_TOS_UPLOAD_WORKERS:
        return workers

    logger.warning(
        "TOS_UPLOAD_WORKERS out of range; using default: value=%s min=%s max=%s default=%s",
        workers,
        MIN_TOS_UPLOAD_WORKERS,
        MAX_TOS_UPLOAD_WORKERS,
        DEFAULT_TOS_UPLOAD_WORKERS,
    )
    return DEFAULT_TOS_UPLOAD_WORKERS


TOS_PARALLEL_UPLOAD_WORKERS = _get_tos_upload_workers()
IMAGE_PROXY_HEADERS = {
    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    "User-Agent": "Mozilla/5.0 (compatible; AIClothingImageProxy/1.0)",
}
GENERATION_POLL_STATUSES = {"pending", "running", "success", "failed"}
GENERATION_TASKS: dict[str, dict] = {}
AI_ORCHESTRATOR = AIOrchestrator()
CONTEXT_SERVICE: ContextService | None = None
INSPECTION_SERVICE = None

app = FastAPI(title="AI服装电商智能生成助手 V0.1")
app.mount("/static", StaticFiles(directory=FRONTEND_DIR), name="static")


class LoginRequest(BaseModel):
    username: str
    password: str


class AdminCreateUserRequest(BaseModel):
    username: str
    password: str
    remaining_credits: int
    plan: str
    expire_at: str


class AdminPasswordRequest(BaseModel):
    password: str


class AdminCreditRequest(BaseModel):
    amount: int


class AdminExpireRequest(BaseModel):
    expire_at: str


class AdminStatusRequest(BaseModel):
    status: str


class ImageProxyError(RuntimeError):
    def __init__(self, message: str, status_code: int = status.HTTP_502_BAD_GATEWAY) -> None:
        super().__init__(message)
        self.status_code = status_code


class ImagePersistenceError(RuntimeError):
    pass


@dataclass(frozen=True)
class TosUploadItem:
    image_index: int
    image_name: str
    image_bytes: bytes
    content_type: str
    object_key: str
    filename: str


@dataclass(frozen=True)
class TosUploadResult:
    image_index: int
    object_key: str
    filename: str
    success: bool
    elapsed_seconds: float
    error_type: str = ""
    error_message: str = ""


@dataclass(frozen=True)
class TosUploadBatchResult:
    results: list[TosUploadResult]
    elapsed_seconds: float
    max_single_upload_seconds: float


class LowDiskSpaceError(RuntimeError):
    pass


@app.on_event("startup")
async def startup() -> None:
    validate_auth_settings()
    init_db()
    global CONTEXT_SERVICE
    try:
        root = _persistent_data_root().resolve()
        if os.getenv('APP_ENV', '').lower() == 'production':
            if not os.getenv('RAILWAY_VOLUME_MOUNT_PATH') or not context_database.get_database_path().resolve().is_relative_to(root):
                raise ValueError('Persistent context storage is unavailable.')
        service = ContextService(root, lambda record: _delete_generation_images(record, {'deleted': False}))
        service.start()
        CONTEXT_SERVICE = service
    except Exception:
        logger.warning('Original context persistence unavailable; generation remains enabled.')
    await _start_inspections()


@app.on_event('shutdown')
async def shutdown_contexts():
    global INSPECTION_SERVICE
    inspection, INSPECTION_SERVICE = INSPECTION_SERVICE, None
    if inspection:
        await asyncio.to_thread(inspection.stop)
    global CONTEXT_SERVICE
    service, CONTEXT_SERVICE = CONTEXT_SERVICE, None
    if service:
        await asyncio.to_thread(service.stop)


async def _start_inspections():
    global INSPECTION_SERVICE
    if os.getenv('INSPECTION_VISION_ENABLED') != '1':
        return
    try:
        from .inspection.repository import InspectionRepository
        from .inspection.service import InspectionService
        from .inspection.vision import GeminiInspectionProvider, VisionConfig
        root = _persistent_data_root().resolve(strict=True)
        path = context_database.get_database_path()
        if os.getenv('APP_ENV', '').lower() == 'production' and (
                not os.getenv('APP_DATABASE_PATH') or not os.getenv('RAILWAY_VOLUME_MOUNT_PATH') or
                not path.resolve(strict=True).is_relative_to(root)):
            raise ValueError('Persistent inspection storage is unavailable.')
        repository = InspectionRepository(path)
        service = InspectionService(repository, GeminiInspectionProvider(VisionConfig.from_environment()),
            backend='tos' if is_tos_storage_enabled() else 'local', generated_root=_generated_images_root())
        await asyncio.to_thread(service.start)
        INSPECTION_SERVICE = service
    except Exception:
        logger.warning('Inspection startup deferred; generation remains enabled.')


def _wake_inspections():
    try:
        if INSPECTION_SERVICE:
            INSPECTION_SERVICE.notify()
    except Exception:
        logger.warning('Inspection notification deferred; successful history will be scanned.')


@app.get("/")
async def index(request: Request):
    if get_current_user_optional(request) is None:
        return RedirectResponse(url="/login", status_code=status.HTTP_302_FOUND)
    return FileResponse(FRONTEND_DIR / "index_auth.html")


@app.get("/login")
async def login_page(request: Request):
    if get_current_user_optional(request) is not None:
        return RedirectResponse(url="/", status_code=status.HTTP_302_FOUND)
    return FileResponse(FRONTEND_DIR / "login.html")


@app.get("/admin")
async def admin_page(current_user: User = Depends(require_current_user)):
    if not _is_admin_user(current_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="只有管理员可以访问后台。",
        )
    return FileResponse(
        FRONTEND_DIR / "admin.html",
        headers={"Cache-Control": "no-store"},
    )


@app.get("/api/health")
async def health() -> dict[str, bool | str]:
    return {"success": True, "status": "ok"}


@app.get("/api/image-proxy")
async def image_proxy(
    url: str = Query(..., min_length=1),
    index: int | None = Query(default=None),
    current_user: User = Depends(require_current_user),
) -> Response:
    image_name = f"data{index}" if index in {1, 2, 3, 4} else "unknown"
    try:
        image_bytes, content_type = await _fetch_trusted_image(url, image_name)
    except ImageProxyError as exc:
        logger.warning(
            "Image proxy failed: image=%s url=%s reason=%s",
            image_name,
            _safe_url_for_log(url),
            exc,
        )
        raise HTTPException(status_code=exc.status_code, detail="图片加载失败，请稍后重试。") from exc
    except httpx.TimeoutException as exc:
        logger.warning(
            "Image proxy timeout: image=%s url=%s error=%s",
            image_name,
            _safe_url_for_log(url),
            exc,
        )
        raise HTTPException(status_code=status.HTTP_504_GATEWAY_TIMEOUT, detail="图片加载超时，请稍后重试。") from exc
    except httpx.HTTPError as exc:
        logger.warning(
            "Image proxy request failed: image=%s url=%s error_type=%s error=%r",
            image_name,
            _safe_url_for_log(url),
            type(exc).__name__,
            exc,
        )
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="图片加载失败，请稍后重试。") from exc

    return Response(
        content=image_bytes,
        media_type=content_type,
        headers={"Cache-Control": "private, max-age=3600"},
    )


@app.get("/api/generated-images/{filename}")
def generated_image(
    filename: str,
    current_user: User = Depends(require_current_user),
) -> Response:
    if not _is_safe_generated_image_filename(filename):
        logger.info(
            "Serving generated image rejected: filename=%s user_id=%s status=404 reason=unsafe_filename",
            filename,
            current_user.id,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="图片不存在。")

    if is_tos_storage_enabled():
        tos_redirect = _redirect_to_tos_generated_image(filename, current_user.id)
        if tos_redirect is not None:
            return tos_redirect

    return _serve_legacy_generated_image(filename, current_user.id)


def _redirect_to_tos_generated_image(filename: str, user_id: int) -> RedirectResponse | None:
    parsed = parse_tos_image_filename(filename)
    if parsed is None:
        return None

    generation_id, image_index, extension = parsed
    object_key = build_tos_object_key(user_id, generation_id, image_index, extension)
    try:
        storage_client = TosStorageClient()
        if not storage_client.object_exists(object_key):
            logger.info(
                "Generated image TOS object not found, falling back to legacy volume: "
                "filename=%s user_id=%s object_key=%s",
                filename,
                user_id,
                object_key,
            )
            return None
        signed_url = storage_client.presigned_get_url(object_key)
    except TosStorageConfigError as exc:
        logger.warning(
            "Generated image TOS config unavailable, falling back to legacy volume: "
            "filename=%s user_id=%s object_key=%s error=%s",
            filename,
            user_id,
            object_key,
            exc,
        )
        return None
    except TosStorageError as exc:
        logger.warning(
            "Generated image TOS lookup failed: filename=%s user_id=%s object_key=%s error_type=%s error=%r",
            filename,
            user_id,
            object_key,
            type(exc).__name__,
            exc,
        )
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="图片加载失败，请稍后重试。") from exc

    logger.info(
        "Serving generated image via TOS presigned URL: filename=%s user_id=%s object_key=%s expires=%s",
        filename,
        user_id,
        object_key,
        TOS_PRESIGNED_URL_EXPIRES_SECONDS,
    )
    return RedirectResponse(url=signed_url, status_code=status.HTTP_302_FOUND)


def _serve_legacy_generated_image(filename: str, user_id: int) -> FileResponse:
    user_dir = _generated_images_user_dir(user_id)
    image_path = (user_dir / filename).resolve()
    expected_parent = user_dir.resolve()
    exists = image_path.is_file()
    if image_path.parent != expected_parent or not exists:
        logger.info(
            "Serving generated image:\nfilename=%s\npath=%s\nexists=%s\nfile_size=0\ncontent_type=\ncontent_length=0\nuser_id=%s\nstatus=404",
            filename,
            image_path,
            exists,
            user_id,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="图片不存在。")

    content_type = _content_type_from_generated_filename(filename)
    if not content_type:
        logger.info(
            "Serving generated image:\nfilename=%s\npath=%s\nexists=%s\nfile_size=%s\ncontent_type=\ncontent_length=0\nuser_id=%s\nstatus=404",
            filename,
            image_path,
            True,
            image_path.stat().st_size,
            user_id,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="图片不存在。")

    file_size = image_path.stat().st_size
    logger.info(
        "Serving generated image:\nfilename=%s\npath=%s\nexists=%s\nfile_size=%s\ncontent_type=%s\ncontent_length=%s\nuser_id=%s\nstatus=200",
        filename,
        image_path,
        True,
        file_size,
        content_type,
        file_size,
        user_id,
    )
    return FileResponse(
        image_path,
        media_type=content_type,
        headers={
            "Cache-Control": "private, max-age=86400",
            "Content-Length": str(file_size),
            "X-Content-Type-Options": "nosniff",
        },
    )


@app.post("/api/login")
async def login(payload: LoginRequest) -> JSONResponse:
    username = payload.username.strip()
    if not username or not payload.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请输入用户名和密码。",
        )

    user = get_user_by_username(username)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="用户不存在。",
        )

    if not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="密码错误。",
        )

    response = JSONResponse({"success": True, "user": public_user(user)})
    set_login_cookie(response, user)
    return response


@app.post("/api/logout")
async def logout() -> JSONResponse:
    response = JSONResponse({"success": True})
    clear_login_cookie(response)
    return response


@app.get("/api/me")
async def me(current_user: User = Depends(require_current_user)) -> dict:
    fresh_user = get_user_by_id(current_user.id)
    if fresh_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="请先登录后再使用。",
        )
    return {"success": True, "user": public_user(fresh_user)}


def require_admin_user(current_user: User = Depends(require_current_user)) -> User:
    fresh_user = get_user_by_id(current_user.id)
    if fresh_user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="请先登录后再使用。",
        )
    if not _is_admin_user(fresh_user):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="只有管理员可以访问后台。",
        )
    return fresh_user


@app.get("/api/admin/users")
async def admin_users(current_user: User = Depends(require_admin_user)) -> dict:
    return {"success": True, "users": [public_user(user) | {"created_at": user.created_at} for user in list_users()]}


@app.delete("/api/admin/users/{user_id}")
async def admin_delete_user(
    user_id: int,
    current_user: User = Depends(require_admin_user),
) -> dict:
    target_user = get_user_by_id(user_id)
    if target_user is None:
        logger.warning(
            "Admin user delete failed: target_user_id=%s admin_user_id=%s reason=not_found",
            user_id,
            current_user.id,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在。")

    if target_user.id == current_user.id:
        logger.warning(
            "Admin user delete blocked: target_user_id=%s admin_user_id=%s reason=current_admin",
            user_id,
            current_user.id,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能删除当前正在使用的管理员账号。",
        )

    if target_user.username == "admin" and target_user.is_admin:
        logger.warning(
            "Admin user delete blocked: target_user_id=%s admin_user_id=%s reason=fixed_admin",
            user_id,
            current_user.id,
        )
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="不能删除固定管理员账号。",
        )

    try:
        deleted = delete_user(user_id)
    except GenerationDeleteConflict as exc:
        raise HTTPException(status_code=409, detail='请先清理该账号的生成历史及待处理资料。') from exc
    except Exception as exc:
        logger.exception(
            "Admin user delete failed: target_user_id=%s admin_user_id=%s",
            user_id,
            current_user.id,
        )
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="删除用户失败，请稍后重试。",
        ) from exc

    if not deleted:
        logger.warning(
            "Admin user delete failed: target_user_id=%s admin_user_id=%s reason=delete_missed",
            user_id,
            current_user.id,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在。")

    logger.info(
        "Admin deleted user: target_user_id=%s target_username=%s admin_user_id=%s",
        target_user.id,
        target_user.username,
        current_user.id,
    )
    return {"success": True}


@app.post("/api/admin/users")
async def admin_create_user(
    payload: AdminCreateUserRequest,
    current_user: User = Depends(require_admin_user),
) -> dict:
    username = payload.username.strip()
    password = payload.password
    plan = payload.plan.strip() or "trial"
    if not username or not password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请输入用户名和密码。",
        )
    if payload.remaining_credits < 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="剩余生成次数不能小于 0。",
        )

    expire_at = _beijing_input_to_utc_text(payload.expire_at)
    try:
        user = create_user(
            username=username,
            password_hash=hash_password(password),
            remaining_credits=payload.remaining_credits,
            plan=plan,
            expire_at=expire_at,
            status="active",
            is_admin=False,
        )
    except IntegrityError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="用户名已存在。",
        ) from exc

    return {"success": True, "user": public_user(user) | {"created_at": user.created_at}}


@app.post("/api/admin/users/{user_id}/password")
async def admin_update_password(
    user_id: int,
    payload: AdminPasswordRequest,
    current_user: User = Depends(require_admin_user),
) -> dict:
    if not payload.password:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请输入新密码。",
        )

    user = set_user_password_hash(user_id, hash_password(payload.password))
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在。")
    return {"success": True, "user": public_user(user) | {"created_at": user.created_at}}


@app.post("/api/admin/users/{user_id}/credits")
async def admin_adjust_credits(
    user_id: int,
    payload: AdminCreditRequest,
    current_user: User = Depends(require_admin_user),
) -> dict:
    if payload.amount == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="调整次数不能为 0。",
        )

    user = adjust_user_credits(user_id, payload.amount)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在。")
    return {"success": True, "user": public_user(user) | {"created_at": user.created_at}}


@app.post("/api/admin/users/{user_id}/expire-at")
async def admin_update_expire_at(
    user_id: int,
    payload: AdminExpireRequest,
    current_user: User = Depends(require_admin_user),
) -> dict:
    expire_at = _beijing_input_to_utc_text(payload.expire_at)
    user = set_user_expire_at(user_id, expire_at)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在。")
    return {"success": True, "user": public_user(user) | {"created_at": user.created_at}}


@app.post("/api/admin/users/{user_id}/status")
async def admin_update_status(
    user_id: int,
    payload: AdminStatusRequest,
    current_user: User = Depends(require_admin_user),
) -> dict:
    if payload.status not in {"active", "suspended"}:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="账号状态不正确。",
        )

    user = set_user_status(user_id, payload.status)
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="用户不存在。")
    return {"success": True, "user": public_user(user) | {"created_at": user.created_at}}


@app.post("/api/generate-task")
async def create_generate_task(
    front_image: UploadFile | None = File(None),
    back_image: UploadFile | None = File(None),
    brand_mode: Literal['normal', 'baixiaot'] = Form('normal'),
    current_user: User = Depends(require_current_user),
) -> dict:
    _require_generation_allowed(current_user.id)

    front_data = await _read_image(front_image, "请上传服装正面图。")
    back_data = await _read_image(back_image, "请上传服装背面图。") if back_image else None

    task_id = uuid4().hex
    GENERATION_TASKS[task_id] = {
        "task_id": task_id,
        "user_id": current_user.id,
        "status": "pending",
        "detail": "",
        "result": None,
    }
    GENERATION_TASKS[task_id]['brand_mode'] = brand_mode
    asyncio.create_task(_run_generate_task(task_id, current_user.id, front_data, back_data, brand_mode))
    return {"success": True, "task_id": task_id, "status": "pending"}


@app.get("/api/generate-task/{task_id}")
async def get_generate_task(
    task_id: str,
    current_user: User = Depends(require_current_user),
) -> dict:
    task = GENERATION_TASKS.get(task_id)
    if task is None or task.get("user_id") != current_user.id:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="生成任务不存在。")

    task_status = task.get("status")
    if task_status not in GENERATION_POLL_STATUSES:
        task_status = "failed"

    if task_status == "success" and isinstance(task.get("result"), dict):
        result_generation_id = task["result"].get("generation_id")
        if result_generation_id and get_generation_for_user(result_generation_id, current_user.id) is None:
            GENERATION_TASKS.pop(task_id, None)
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="生成任务不存在。")

    response = {
        "success": True,
        "task_id": task_id,
        "status": task_status,
    }
    if task_status == "success" and isinstance(task.get("result"), dict):
        response.update(task["result"])
    elif task_status == "failed":
        response["detail"] = task.get("detail") or "生成失败，请稍后重试。"
    return response


@app.get("/api/generations")
async def list_generation_history(
    current_user: User = Depends(require_current_user),
) -> dict:
    try:
        generations = list_generations_for_user(current_user.id, limit=30)
    except Exception as exc:
        logger.exception(
            "generation history query failed: user_id=%s error_type=%s error=%r",
            current_user.id,
            type(exc).__name__,
            exc,
        )
        raise HTTPException(status_code=500, detail="历史记录加载失败，请稍后重试。") from exc

    return {
        "success": True,
        "generations": [
            _generation_record_to_api(record, include_detail=False)
            for record in generations
        ],
    }


@app.get("/api/generations/{generation_id}")
async def get_generation_history_detail(
    generation_id: str,
    current_user: User = Depends(require_current_user),
) -> dict:
    try:
        generation = get_generation_for_user(generation_id, current_user.id)
    except Exception as exc:
        logger.exception(
            "generation detail query failed: generation_id=%s user_id=%s error_type=%s error=%r",
            generation_id,
            current_user.id,
            type(exc).__name__,
            exc,
        )
        raise HTTPException(status_code=500, detail="历史详情加载失败，请稍后重试。") from exc

    if generation is None:
        logger.info(
            "generation detail not found: generation_id=%s user_id=%s",
            generation_id,
            current_user.id,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="历史记录不存在。")

    return {
        "success": True,
        "generation": _generation_record_to_api(generation, include_detail=True),
    }


class InspectionRetryRequest(BaseModel):
    inspection_id: str
    state_version: int


def _inspection_repository():
    from .inspection.repository import InspectionRepository
    return InspectionRepository(context_database.get_database_path())


@app.get('/api/generations/{generation_id}/inspection')
def get_generation_inspection(generation_id: str, current_user: User = Depends(require_current_user)):
    from .inspection.repository import InspectionNotFound, public_inspection
    if not re.fullmatch('[0-9a-f]{32}', generation_id):
        raise HTTPException(status_code=400, detail='无效的历史记录 ID。')
    try:
        row, eligible = _inspection_repository().get(current_user.id, generation_id)
        can_run = bool(INSPECTION_SERVICE and INSPECTION_SERVICE.available)
        return {'success': True, 'inspection': public_inspection(row, can_run),
                'pending_discovery': bool(can_run and eligible and row is None), 'enabled': can_run}
    except InspectionNotFound:
        raise HTTPException(status_code=404, detail='历史记录不存在或正在删除。') from None
    except Exception:
        raise HTTPException(status_code=503, detail='质检报告暂时无法读取，已生成图片不受影响。') from None


@app.post('/api/generations/{generation_id}/inspection/retry')
def retry_generation_inspection(generation_id: str, payload: InspectionRetryRequest,
                               current_user: User = Depends(require_current_user)):
    from .inspection.repository import InspectionConflict, InspectionNotFound
    if not re.fullmatch('[0-9a-f]{32}', generation_id):
        raise HTTPException(status_code=400, detail='无效的历史记录 ID。')
    if not (INSPECTION_SERVICE and INSPECTION_SERVICE.available):
        raise HTTPException(status_code=503, detail='质检暂未启用，请稍后重试。')
    try:
        _inspection_repository().retry(current_user.id, generation_id, payload.inspection_id, payload.state_version)
    except InspectionNotFound:
        raise HTTPException(status_code=404, detail='质检记录不存在或正在删除。') from None
    except InspectionConflict:
        raise HTTPException(status_code=409, detail='质检状态已变化，请刷新后重试。') from None
    except Exception:
        raise HTTPException(status_code=503, detail='质检暂时无法重试，已生成图片不受影响。') from None
    _wake_inspections()
    return {'success': True, 'inspection_status': 'PENDING'}


class GenerationImageDeleteError(RuntimeError):
    def __init__(self, *, partial: bool) -> None:
        super().__init__("Generation image deletion failed.")
        self.partial = partial


@app.delete("/api/generations/{generation_id}")
def delete_generation_history(
    generation_id: str,
    current_user: User = Depends(require_current_user),
):
    if not re.fullmatch(r"[0-9a-f]{32}", generation_id):
        raise HTTPException(status_code=400, detail="无效的历史记录 ID。")

    # task_id is distinct from generation_id. Only completed task results carry
    # a generation_id; pending/running tasks are never deletion targets.
    for task_id, task in list(GENERATION_TASKS.items()):
        if task.get("user_id") != current_user.id:
            continue
        if task_id == generation_id and task.get("status") in {"pending", "running"}:
            raise HTTPException(status_code=409, detail="生成任务尚未完成，不能删除。")
        if (task.get("status") in {"pending", "running"}
                and isinstance(task.get("result"), dict)
                and task["result"].get("generation_id") == generation_id):
            raise HTTPException(status_code=409, detail="生成任务尚未完成，不能删除。")

    try:
        generation = get_generation_for_user(generation_id, current_user.id)
    except Exception as exc:
        logger.exception("Generation deletion lookup failed: generation_id=%s user_id=%s", generation_id, current_user.id)
        raise HTTPException(status_code=500, detail="历史记录查询失败，请稍后重试。") from exc
    if generation is None:
        raise HTTPException(status_code=404, detail="历史记录不存在。")

    storage_progress = {"deleted": False}
    try:
        context = context_database.get_generation_context(generation_id)
        if context:
            if CONTEXT_SERVICE is None:
                raise GenerationDeleteConflict('Context cleanup is temporarily unavailable.')
            deleted = CONTEXT_SERVICE.delete(generation_id, current_user.id, progress=storage_progress)
        else:
            deleted = delete_generation_for_user(
                generation,
                lambda record: _delete_generation_images(record, storage_progress),
            )
    except ValueError as exc:
        logger.warning("Generation deletion rejected unsafe image keys: generation_id=%s user_id=%s", generation_id, current_user.id)
        return JSONResponse(status_code=409, content={
            "success": False, "error_code": "unsafe_image_keys", "partial_deletion": False,
            "detail": "历史图片归属无法确认，已保留记录，请联系管理员。",
        })
    except (GenerationDeleteConflict, StageBusy) as exc:
        logger.warning("Generation deletion conflict: generation_id=%s user_id=%s error=%s", generation_id, current_user.id, exc)
        return JSONResponse(status_code=409, content={
            "success": False, "error_code": "record_changed", "partial_deletion": storage_progress["deleted"],
            "detail": "历史记录已变化，请刷新后重试。",
        })
    except (GenerationImageDeleteError, TosStorageError, TosStorageConfigError):
        logger.exception("Generation image deletion failed: generation_id=%s user_id=%s", generation_id, current_user.id)
        return JSONResponse(status_code=502, content={
            "success": False, "error_code": "storage_delete_failed",
            "partial_deletion": storage_progress["deleted"],
            "detail": "部分图片删除失败，请重试。" if storage_progress["deleted"] else "图片删除失败，记录已保留，请重试。",
        })
    except Exception:
        logger.exception("Generation database deletion failed: generation_id=%s user_id=%s", generation_id, current_user.id)
        return JSONResponse(status_code=500, content={
            "success": False, "error_code": "database_delete_failed",
            "partial_deletion": storage_progress["deleted"],
            "detail": "图片可能已删除，但历史记录已保留，请重试。" if storage_progress["deleted"] else "删除失败，历史记录已保留，请重试。",
        })

    if not deleted:
        raise HTTPException(status_code=404, detail="历史记录不存在。")
    for task_id, task in list(GENERATION_TASKS.items()):
        if (task.get("user_id") == current_user.id and task.get("status") == "success"
                and isinstance(task.get("result"), dict)
                and task["result"].get("generation_id") == generation_id):
            GENERATION_TASKS.pop(task_id, None)
    return {"success": True, "generation_id": generation_id, "deleted_images": 4}


def _delete_generation_images(record: GenerationRecord, progress: dict[str, bool]) -> None:
    keys = (record.image_1_key, record.image_2_key, record.image_3_key, record.image_4_key)
    if not re.fullmatch(r"[0-9a-f]{32}", record.generation_id):
        raise ValueError("Unsafe generation ID.")
    if len(set(keys)) != 4:
        raise ValueError("Empty or duplicate image keys.")

    filenames: list[str] = []
    for index, key in enumerate(keys, start=1):
        match = re.fullmatch(
            rf"generated_images/{record.user_id}/{record.generation_id}/image_{index}(\.(?:jpg|png|webp|gif))",
            key,
        )
        if match is None:
            raise ValueError("Image key does not belong to this generation.")
        filenames.append(f"{record.generation_id}_{index}{match.group(1)}")

    # Match the legacy read path exactly. Resolve both directories and files so
    # a symlink cannot lead deletion outside this user's generated_images dir.
    raw_root = _generated_images_root()
    root = raw_root.resolve()
    if raw_root.is_symlink() or root.parent != _persistent_data_root().resolve():
        raise ValueError("Unsafe legacy image root.")
    raw_user_dir = _generated_images_user_dir(record.user_id)
    user_dir = raw_user_dir.resolve()
    if user_dir != root / str(record.user_id) or raw_user_dir.is_symlink():
        raise ValueError("Unsafe legacy image directory.")
    local_paths: list[Path] = []
    for name in filenames:
        candidate = user_dir / name
        if candidate.is_symlink():
            raise ValueError("Unsafe legacy image symlink.")
        path = candidate.resolve()
        if path.parent != user_dir:
            raise ValueError("Unsafe legacy image path.")
        local_paths.append(path)

    if is_tos_storage_enabled():
        try:
            storage = TosStorageClient()
            for key in keys:
                storage.delete_object_if_exists(key)
                progress["deleted"] = True
        except (TosStorageConfigError, TosStorageError) as exc:
            raise GenerationImageDeleteError(partial=progress["deleted"]) from exc

    for path in local_paths:
        try:
            if path.is_file():
                path.unlink()
                progress["deleted"] = True
            elif path.exists():
                raise OSError("Expected a generated image file.")
        except OSError as exc:
            raise GenerationImageDeleteError(partial=progress["deleted"]) from exc


@app.post("/api/generate")
async def generate(
    front_image: UploadFile | None = File(None),
    back_image: UploadFile | None = File(None),
    brand_mode: Literal['normal', 'baixiaot'] = Form('normal'),
    current_user: User = Depends(require_current_user),
) -> dict:
    _require_generation_allowed(current_user.id)

    front_data = await _read_image(front_image, "请上传服装正面图。")
    back_data = await _read_image(back_image, "请上传服装背面图。") if back_image else None

    context_stage, context_committed = None, False
    try:
        _require_sufficient_disk_space("sync", current_user.id)
        context_stage = _begin_context(current_user.id, front_data, back_data)
        result = await _generate_product_assets(front_data, back_data, brand_mode)

        if not _is_complete_generation_success(result):
            logger.warning("Generation result is incomplete; credits were not deducted.")
            raise RuntimeError("Four-image generation result is incomplete.")

        saved_image_urls = await _persist_generated_images(
            result["images"][:4],
            user_id=current_user.id,
            task_id="sync",
            brand_mode=brand_mode,
        )
        result["images"] = saved_image_urls
        for index, image_url in enumerate(saved_image_urls, start=1):
            result[f"data{index}"] = image_url

        await _register_context(context_stage, current_user.id, None, saved_image_urls, result)
        generation_record, updated_user = _create_successful_generation_history_and_decrement_credit(
            user_id=current_user.id,
            image_urls=saved_image_urls,
            marketing=result.get("marketing"),
        )

        context_committed = True
        _wake_contexts()
        _wake_inspections()
        result["user"] = public_user(updated_user)
        result["remaining_credits"] = updated_user.remaining_credits
        result["generation_id"] = generation_record.generation_id
        return result
    except BrandImageError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
    except DirectGenerationDisabledError as exc:
        raise HTTPException(status_code=503, detail="V2 直连调用未启用，请检查直连安全开关。") from exc
    except BrandModeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except InvalidBackImageError as exc:
        raise HTTPException(status_code=400, detail="商品背面图片无效，请重新上传有效的 JPG、PNG 或 WEBP 图片。") from exc
    except LowDiskSpaceError as exc:
        logger.warning("Low disk space blocked generation: %s", exc)
        raise HTTPException(status_code=503, detail="生成服务空间不足，请稍后重试。") from exc
    except ImagePersistenceError as exc:
        logger.warning("Generated image persistence failed: %s", exc)
        raise HTTPException(status_code=502, detail="图片保存失败，请稍后重试。") from exc
    except TimeoutError as exc:
        logger.warning("Generation timed out: %s", exc)
        raise HTTPException(
            status_code=504,
            detail="生成时间较长或请求超时，请稍后重试。",
        ) from exc
    except Exception as exc:
        logger.exception("Unexpected generation error")
        raise HTTPException(status_code=500, detail="生成失败，请稍后重试。") from exc
    finally:
        if not context_committed:
            _abandon_context(context_stage)


def _require_generation_allowed(user_id: int) -> User:
    user = get_user_by_id(user_id)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="请先登录后再使用。",
        )

    if user.status != "active":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="当前账号已暂停使用，请联系工作人员。",
        )

    expire_at = _parse_expire_at(user.expire_at)
    if expire_at is not None and expire_at <= datetime.now(BEIJING_TZ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="您的套餐已到期，请联系工作人员续费。",
        )

    if user.remaining_credits <= 0:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="生成额度已用完，请联系工作人员续费。",
        )

    return user


def _require_sufficient_disk_space(task_id: str, user_id: int) -> None:
    volume_path = _configured_disk_path()
    check_path = _nearest_existing_path(volume_path)
    threshold_mb = _min_free_disk_mb()

    try:
        usage = shutil.disk_usage(check_path)
    except OSError as exc:
        logger.warning(
            "Disk space check failed: task_id=%s user_id=%s volume_mount_path=%s "
            "disk_check_path=%s error_type=%s error=%r",
            task_id,
            user_id,
            volume_path,
            check_path,
            type(exc).__name__,
            exc,
        )
        return

    total_mb = usage.total // BYTES_PER_MB
    used_mb = usage.used // BYTES_PER_MB
    free_mb = usage.free // BYTES_PER_MB
    logger.info(
        "Disk space check: task_id=%s user_id=%s volume_mount_path=%s disk_check_path=%s disk_total_mb=%s "
        "disk_used_mb=%s disk_free_mb=%s threshold_mb=%s",
        task_id,
        user_id,
        volume_path,
        check_path,
        total_mb,
        used_mb,
        free_mb,
        threshold_mb,
    )

    if free_mb < threshold_mb:
        logger.warning(
            "LOW_DISK_SPACE: task_id=%s user_id=%s volume_mount_path=%s disk_check_path=%s disk_total_mb=%s "
            "disk_used_mb=%s disk_free_mb=%s threshold_mb=%s",
            task_id,
            user_id,
            volume_path,
            check_path,
            total_mb,
            used_mb,
            free_mb,
            threshold_mb,
        )
        raise LowDiskSpaceError("LOW_DISK_SPACE")


def _disk_check_path() -> Path:
    return _nearest_existing_path(_configured_disk_path())


def _configured_disk_path() -> Path:
    configured_path = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    return Path(configured_path) if configured_path else _persistent_data_root()


def _nearest_existing_path(path: Path) -> Path:
    current_path = path
    while not current_path.exists():
        parent = current_path.parent
        if parent == current_path:
            return Path.cwd()
        current_path = parent
    return current_path


def _min_free_disk_mb() -> int:
    raw_value = os.getenv("MIN_FREE_DISK_MB", "").strip()
    if not raw_value:
        return DEFAULT_MIN_FREE_DISK_MB
    try:
        return max(int(raw_value), 0)
    except ValueError:
        logger.warning("Invalid MIN_FREE_DISK_MB value=%r; using default=%s", raw_value, DEFAULT_MIN_FREE_DISK_MB)
        return DEFAULT_MIN_FREE_DISK_MB


def _is_admin_user(user: User) -> bool:
    return bool(user.is_admin)


async def _run_generate_task(
    task_id: str,
    user_id: int,
    front_data: GenerationImageInput,
    back_data: GenerationImageInput | None,
    brand_mode: str = 'normal',
) -> None:
    task = GENERATION_TASKS.get(task_id)
    if task is None:
        return

    task["status"] = "running"
    logger.info("Generation task started: task_id=%s user_id=%s", task_id, user_id)

    context_stage, context_committed = None, False
    try:
        _require_generation_allowed(user_id)
        _require_sufficient_disk_space(task_id, user_id)
        context_stage = _begin_context(user_id, front_data, back_data)

        result = await _generate_product_assets(front_data, back_data, brand_mode)

        if not _is_complete_generation_success(result):
            logger.warning("Generation task result is incomplete: task_id=%s", task_id)
            raise RuntimeError("Four-image generation result is incomplete.")

        saved_image_urls = await _persist_generated_images(
            result["images"][:4],
            user_id=user_id,
            task_id=task_id,
            brand_mode=brand_mode,
        )
        result["images"] = saved_image_urls
        for index, image_url in enumerate(saved_image_urls, start=1):
            result[f"data{index}"] = image_url

        await _register_context(context_stage, user_id, task_id, saved_image_urls, result)
        generation_record, updated_user = _create_successful_generation_history_and_decrement_credit(
            user_id=user_id,
            image_urls=saved_image_urls,
            marketing=result.get("marketing"),
        )

        context_committed = True
        _wake_contexts()
        _wake_inspections()
        result["user"] = public_user(updated_user)
        result["remaining_credits"] = updated_user.remaining_credits
        result["generation_id"] = generation_record.generation_id
        marketing = result.get("marketing")
        if isinstance(marketing, dict):
            result.update(marketing)

        task["status"] = "success"
        task["result"] = result
        task["detail"] = ""
        logger.info("Generation task succeeded: task_id=%s user_id=%s", task_id, user_id)
    except Exception as exc:
        task["status"] = "failed"
        task["detail"] = _generation_task_error_message(exc)
        task["result"] = None
        logger.warning(
            "Generation task failed: task_id=%s user_id=%s error_type=%s error=%r",
            task_id,
            user_id,
            type(exc).__name__,
            exc,
        )
    finally:
        if not context_committed:
            _abandon_context(context_stage)


async def _generate_product_assets(
    front_data: GenerationImageInput,
    back_data: GenerationImageInput | None,
    brand_mode: str = 'normal',
) -> dict:
    generation_result = await AI_ORCHESTRATOR.generate_product_assets(
        GenerationRequest(front_image=front_data, back_image=back_data, brand_mode=brand_mode)
    )
    result = _GenerationPayload(generation_result.to_api_response())
    try:
        result.context_snapshot = generation_result.provider_metadata.get('generation_context', {})
    except Exception:
        result.context_snapshot = {}
    return result


def _generation_task_error_message(exc: Exception) -> str:
    if isinstance(exc, BrandImageError):
        return str(exc)
    if isinstance(exc, DirectGenerationDisabledError):
        return "V2 直连调用未启用，请检查直连安全开关。"
    if isinstance(exc, BrandModeError):
        return str(exc)
    if isinstance(exc, InvalidBackImageError):
        return "商品背面图片无效，请重新上传有效的 JPG、PNG 或 WEBP 图片。"
    if isinstance(exc, HTTPException):
        detail = exc.detail
        return str(detail) if detail else "生成失败，请稍后重试。"
    if isinstance(exc, LowDiskSpaceError):
        return "生成服务空间不足，请稍后重试。"
    if isinstance(exc, ImagePersistenceError):
        return "图片保存失败，请稍后重试。"
    if isinstance(exc, TimeoutError):
        return "生成时间较长或请求超时，请稍后重试。"
    return "生成失败，请稍后重试。"


def _create_successful_generation_history_and_decrement_credit(
    *,
    user_id: int,
    image_urls: list[str],
    marketing: object,
) -> tuple[GenerationRecord, User]:
    generation_id, image_keys = _generation_image_keys_from_urls(user_id, image_urls)
    marketing_data = marketing if isinstance(marketing, dict) else {}
    try:
        return create_generation_record_and_decrement_credit(
            generation_id=generation_id,
            user_id=user_id,
            image_1_key=image_keys[0],
            image_2_key=image_keys[1],
            image_3_key=image_keys[2],
            image_4_key=image_keys[3],
            xiaohongshu_titles=_json_text(_marketing_value(marketing_data, "xiaohongshu_titles", "小红书标题")),
            xiaohongshu_content=_string_text(_marketing_value(marketing_data, "xiaohongshu_content", "小红书正文")),
            wechat_copy=_string_text(_marketing_value(marketing_data, "wechat_copy", "朋友圈文案")),
            marketing_json=_json_text(marketing_data),
        )
    except Exception as exc:
        logger.warning(
            "generation record create failed: generation_id=%s user_id=%s error_type=%s error=%r",
            generation_id,
            user_id,
            type(exc).__name__,
            exc,
        )
        _cleanup_generation_images_after_history_failure(
            user_id=user_id,
            generation_id=generation_id,
            image_keys=image_keys,
        )
        raise ImagePersistenceError("Generation history record create failed.") from exc


def _generation_image_keys_from_urls(user_id: int, image_urls: list[str]) -> tuple[str, list[str]]:
    if len(image_urls) < 4:
        raise ImagePersistenceError("Expected 4 generated image URLs before history persistence.")

    generation_id = ""
    image_keys_by_index: dict[int, str] = {}
    for image_url in image_urls[:4]:
        filename = _generated_image_filename_from_url(image_url)
        parsed = parse_tos_image_filename(filename)
        if parsed is None:
            raise ImagePersistenceError("Generated image URL could not be mapped to a history object key.")

        current_generation_id, image_index, extension = parsed
        if generation_id and current_generation_id != generation_id:
            raise ImagePersistenceError("Generated image URLs belong to different generations.")
        generation_id = current_generation_id
        image_keys_by_index[image_index] = build_tos_object_key(
            user_id,
            current_generation_id,
            image_index,
            extension,
        )

    if set(image_keys_by_index) != {1, 2, 3, 4}:
        raise ImagePersistenceError("Generated image URLs do not include image_1 through image_4.")

    return generation_id, [image_keys_by_index[index] for index in range(1, 5)]


def _generated_image_filename_from_url(image_url: str) -> str:
    parsed_url = urlparse(image_url)
    path = parsed_url.path or image_url
    filename = unquote(path.rsplit("/", 1)[-1])
    if not _is_safe_generated_image_filename(filename):
        raise ImagePersistenceError("Generated image URL filename is not safe for history persistence.")
    return filename


def _cleanup_generation_images_after_history_failure(
    *,
    user_id: int,
    generation_id: str,
    image_keys: list[str],
) -> None:
    if not is_tos_storage_enabled():
        return

    try:
        storage_client = TosStorageClient()
    except TosStorageConfigError as exc:
        logger.warning(
            "generation record create cleanup skipped: generation_id=%s user_id=%s error_type=%s error=%r",
            generation_id,
            user_id,
            type(exc).__name__,
            exc,
        )
        return

    _cleanup_partial_tos_uploads(
        storage_client,
        [(index, image_key) for index, image_key in enumerate(image_keys, start=1)],
        task_id="history-record-create",
        user_id=user_id,
        generation_id=generation_id,
    )


def _generation_record_to_api(record: GenerationRecord, *, include_detail: bool) -> dict:
    images = [
        _generated_image_url_from_key(record.image_1_key),
        _generated_image_url_from_key(record.image_2_key),
        _generated_image_url_from_key(record.image_3_key),
        _generated_image_url_from_key(record.image_4_key),
    ]
    generation = {
        "generation_id": record.generation_id,
        "created_at": record.created_at,
        "images": images,
    }
    if not include_detail:
        return generation

    marketing = _json_value(record.marketing_json, {})
    generation.update(
        {
            "status": record.status,
            "marketing": marketing if isinstance(marketing, dict) else {},
            "xiaohongshu_titles": _json_value(record.xiaohongshu_titles, []),
            "xiaohongshu_content": record.xiaohongshu_content,
            "wechat_copy": record.wechat_copy,
        }
    )
    return generation


def _generated_image_url_from_key(image_key: str) -> str:
    if image_key.startswith("/api/generated-images/"):
        return image_key

    parts = image_key.split("/")
    if len(parts) != 4 or parts[0] != "generated_images":
        return ""

    generation_id = parts[2]
    image_name = parts[3]
    stem, dot, extension = image_name.rpartition(".")
    if not dot or not stem.startswith("image_"):
        return ""

    image_index = stem.removeprefix("image_")
    filename = f"{generation_id}_{image_index}.{extension}"
    if not _is_safe_generated_image_filename(filename):
        return ""
    return f"/api/generated-images/{filename}"


def _marketing_value(marketing: dict, *keys: str) -> object:
    aliases: dict[str, tuple[str, ...]] = {
        "xiaohongshu_titles": (
            "xiaohongshu_titles",
            "xiaohongshu_title",
            "xhs_titles",
            "xhs_title",
            "小红书标题",
            "小红书标题列表",
        ),
        "xiaohongshu_content": (
            "xiaohongshu_content",
            "xhs_content",
            "小红书正文",
            "小红书文案",
        ),
        "wechat_copy": (
            "wechat_copy",
            "moments_copy",
            "朋友圈文案",
            "微信朋友圈文案",
        ),
    }
    for key in keys:
        for candidate in aliases.get(key, (key,)):
            value = marketing.get(candidate)
            if value not in (None, ""):
                return value
    return [] if "xiaohongshu_titles" in keys else ""


def _json_text(value: object) -> str:
    try:
        return json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return json.dumps(str(value), ensure_ascii=False)


def _json_value(value: str, fallback: object) -> object:
    try:
        return json.loads(value)
    except (TypeError, ValueError):
        return fallback


def _string_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return _json_text(value)


async def _persist_generated_images(source_urls: list[str], user_id: int, task_id: str, *, brand_mode: str = "normal") -> list[str]:
    if len(source_urls) < 4:
        raise ImagePersistenceError("Expected 4 generated image URLs before persistence.")

    prepared = {}
    if brand_mode == "baixiaot":
        # Complete image 4 before any upload/write/history/credit mutation.
        try:
            image_bytes, content_type = await _fetch_trusted_image(source_urls[3], "data4")
            prepared[4] = await asyncio.to_thread(compose_brand_image, image_bytes, content_type)
        except BrandImageError:
            raise
        except Exception:
            raise BrandImageError("品牌图4下载或合成失败，未保存成功结果。") from None
    options = {"prepared_images": prepared} if prepared else {}
    if is_tos_storage_enabled():
        return await _persist_generated_images_to_tos(source_urls, user_id, task_id, **options)
    return await _persist_generated_images_to_legacy_volume(source_urls, user_id, **options)


async def _persist_generated_images_to_tos(source_urls: list[str], user_id: int, task_id: str, *, prepared_images=None) -> list[str]:
    generation_id = uuid4().hex
    uploaded_objects: list[tuple[int, str]] = []
    saved_urls: list[str] = []
    storage_client: TosStorageClient | None = None

    try:
        storage_client = TosStorageClient()
        upload_items: list[TosUploadItem] = []
        for index, source_url in enumerate(source_urls[:4], start=1):
            image_name = f"data{index}"
            try:
                logger.info("%s resolve started", image_name)
                if prepared_images and index in prepared_images:
                    image_bytes, content_type = prepared_images[index]
                else:
                    image_bytes, content_type = await _fetch_trusted_image(source_url, image_name)
            except Exception as exc:
                logger.warning(
                    "%s download failed: task_id=%s user_id=%s generation_id=%s "
                    "error_type=%s error=%r",
                    image_name,
                    task_id,
                    user_id,
                    generation_id,
                    type(exc).__name__,
                    exc,
                )
                raise ImagePersistenceError(f"{image_name} download failed.") from exc

            logger.info(
                "%s downloaded: task_id=%s user_id=%s generation_id=%s content_type=%s bytes=%s",
                image_name,
                task_id,
                user_id,
                generation_id,
                content_type,
                len(image_bytes),
            )

            extension = GENERATED_IMAGE_EXTENSIONS.get(content_type)
            if not extension:
                raise ImagePersistenceError(f"{image_name} unsupported content type: {content_type}")

            _verify_generated_image_bytes(
                image_bytes,
                image_name=image_name,
                expected_content_type=content_type,
                task_id=task_id,
                user_id=user_id,
                generation_id=generation_id,
            )

            object_key = build_tos_object_key(user_id, generation_id, index, extension)
            filename = f"{generation_id}_{index}{extension}"
            upload_items.append(
                TosUploadItem(
                    image_index=index,
                    image_name=image_name,
                    image_bytes=image_bytes,
                    content_type=content_type,
                    object_key=object_key,
                    filename=filename,
                )
            )

        upload_batch = _upload_tos_images_in_parallel(
            upload_items,
            task_id=task_id,
            user_id=user_id,
            generation_id=generation_id,
        )
        upload_results = upload_batch.results
        uploaded_objects = [
            (result.image_index, result.object_key)
            for result in upload_results
            if result.success
        ]
        failed_results = [result for result in upload_results if not result.success]
        if failed_results:
            failure_summary = [
                {
                    "image_index": result.image_index,
                    "object_key": result.object_key,
                    "elapsed_seconds": round(result.elapsed_seconds, 3),
                    "error_type": result.error_type,
                    "error_message": result.error_message,
                }
                for result in failed_results
            ]
            logger.warning(
                "TOS parallel upload batch failed: task_id=%s user_id=%s generation_id=%s "
                "image_count=%s failed_count=%s success_count=%s batch_elapsed_seconds=%.3f "
                "max_single_upload_seconds=%.3f failures=%s",
                task_id,
                user_id,
                generation_id,
                len(upload_items),
                len(failed_results),
                len(uploaded_objects),
                upload_batch.elapsed_seconds,
                upload_batch.max_single_upload_seconds,
                failure_summary,
            )
            raise ImagePersistenceError("Generated image TOS upload batch failed.")

        saved_urls = [
            f"/api/generated-images/{result.filename}"
            for result in sorted(upload_results, key=lambda item: item.image_index)
        ]
        logger.info(
            "TOS parallel upload batch success: task_id=%s user_id=%s generation_id=%s "
            "image_count=%s batch_elapsed_seconds=%.3f max_single_upload_seconds=%.3f",
            task_id,
            user_id,
            generation_id,
            len(upload_items),
            upload_batch.elapsed_seconds,
            upload_batch.max_single_upload_seconds,
        )
    except Exception as exc:
        _cleanup_partial_tos_uploads(
            storage_client,
            uploaded_objects,
            task_id=task_id,
            user_id=user_id,
            generation_id=generation_id,
        )
        if isinstance(exc, ImagePersistenceError):
            raise
        logger.warning(
            "Generated image TOS persistence failed: task_id=%s user_id=%s generation_id=%s "
            "error_type=%s error=%r",
            task_id,
            user_id,
            generation_id,
            type(exc).__name__,
            exc,
        )
        raise ImagePersistenceError("Generated image TOS persistence failed.") from exc

    if len(saved_urls) != 4:
        _cleanup_partial_tos_uploads(
            storage_client,
            uploaded_objects,
            task_id=task_id,
            user_id=user_id,
            generation_id=generation_id,
        )
        raise ImagePersistenceError("Not all generated images were uploaded to TOS.")

    return saved_urls


def _upload_tos_images_in_parallel(
    upload_items: list[TosUploadItem],
    *,
    task_id: str,
    user_id: int,
    generation_id: str,
) -> TosUploadBatchResult:
    logger.info(
        "TOS parallel upload batch started: task_id=%s user_id=%s generation_id=%s image_count=%s "
        "tos_upload_workers=%s",
        task_id,
        user_id,
        generation_id,
        len(upload_items),
        TOS_PARALLEL_UPLOAD_WORKERS,
    )

    batch_started_at = time.perf_counter()
    upload_results: list[TosUploadResult] = []
    with ThreadPoolExecutor(max_workers=TOS_PARALLEL_UPLOAD_WORKERS) as executor:
        future_to_item = {
            executor.submit(
                _upload_single_tos_image,
                item,
                task_id=task_id,
                user_id=user_id,
                generation_id=generation_id,
            ): item
            for item in upload_items
        }
        for future in as_completed(future_to_item):
            item = future_to_item[future]
            try:
                upload_results.append(future.result())
            except Exception as exc:
                elapsed_seconds = time.perf_counter() - batch_started_at
                logger.warning(
                    "TOS upload failed: task_id=%s user_id=%s generation_id=%s "
                    "object_key=%s image_index=%s elapsed_seconds=%.3f error_type=%s error_message=%s",
                    task_id,
                    user_id,
                    generation_id,
                    item.object_key,
                    item.image_index,
                    elapsed_seconds,
                    type(exc).__name__,
                    str(exc),
                )
                upload_results.append(
                    TosUploadResult(
                        image_index=item.image_index,
                        object_key=item.object_key,
                        filename=item.filename,
                        success=False,
                        elapsed_seconds=elapsed_seconds,
                        error_type=type(exc).__name__,
                        error_message=str(exc),
                    )
                )

    batch_elapsed_seconds = time.perf_counter() - batch_started_at
    max_single_upload_seconds = max((result.elapsed_seconds for result in upload_results), default=0.0)
    return TosUploadBatchResult(
        results=upload_results,
        elapsed_seconds=batch_elapsed_seconds,
        max_single_upload_seconds=max_single_upload_seconds,
    )


def _upload_single_tos_image(
    upload_item: TosUploadItem,
    *,
    task_id: str,
    user_id: int,
    generation_id: str,
) -> TosUploadResult:
    logger.info(
        "TOS upload started: task_id=%s user_id=%s generation_id=%s object_key=%s image_index=%s",
        task_id,
        user_id,
        generation_id,
        upload_item.object_key,
        upload_item.image_index,
    )
    started_at = time.perf_counter()
    try:
        TosStorageClient().put_image(upload_item.object_key, upload_item.image_bytes, upload_item.content_type)
    except Exception as exc:
        elapsed_seconds = time.perf_counter() - started_at
        logger.warning(
            "TOS upload failed: task_id=%s user_id=%s generation_id=%s "
            "object_key=%s image_index=%s elapsed_seconds=%.3f error_type=%s error_message=%s",
            task_id,
            user_id,
            generation_id,
            upload_item.object_key,
            upload_item.image_index,
            elapsed_seconds,
            type(exc).__name__,
            str(exc),
        )
        return TosUploadResult(
            image_index=upload_item.image_index,
            object_key=upload_item.object_key,
            filename=upload_item.filename,
            success=False,
            elapsed_seconds=elapsed_seconds,
            error_type=type(exc).__name__,
            error_message=str(exc),
        )

    elapsed_seconds = time.perf_counter() - started_at
    logger.info(
        "TOS upload success: task_id=%s user_id=%s generation_id=%s "
        "object_key=%s image_index=%s elapsed_seconds=%.3f",
        task_id,
        user_id,
        generation_id,
        upload_item.object_key,
        upload_item.image_index,
        elapsed_seconds,
    )
    return TosUploadResult(
        image_index=upload_item.image_index,
        object_key=upload_item.object_key,
        filename=upload_item.filename,
        success=True,
        elapsed_seconds=elapsed_seconds,
    )


async def _persist_generated_images_to_legacy_volume(source_urls: list[str], user_id: int, *, prepared_images=None) -> list[str]:
    user_dir = _generated_images_user_dir(user_id)
    generation_id = uuid4().hex
    saved_paths: list[Path] = []
    saved_urls: list[str] = []

    try:
        user_dir.mkdir(parents=True, exist_ok=True)
        for index, source_url in enumerate(source_urls[:4], start=1):
            image_name = f"data{index}"
            try:
                logger.info("%s resolve started", image_name)
                if prepared_images and index in prepared_images:
                    image_bytes, content_type = prepared_images[index]
                else:
                    image_bytes, content_type = await _fetch_trusted_image(source_url, image_name)
            except Exception as exc:
                logger.warning(
                    "%s download failed: error_type=%s error=%r",
                    image_name,
                    type(exc).__name__,
                    exc,
                )
                raise ImagePersistenceError(f"{image_name} download failed.") from exc

            logger.info(
                "%s downloaded: content_type=%s bytes=%s",
                image_name,
                content_type,
                len(image_bytes),
            )

            extension = GENERATED_IMAGE_EXTENSIONS.get(content_type)
            if not extension:
                raise ImagePersistenceError(f"{image_name} unsupported content type: {content_type}")

            filename = f"{generation_id}_{index}{extension}"
            image_path = user_dir / filename
            try:
                image_path.write_bytes(image_bytes)
            except OSError as exc:
                logger.warning(
                    "%s save failed: path=%s error_type=%s error=%r",
                    image_name,
                    image_path,
                    type(exc).__name__,
                    exc,
                )
                raise ImagePersistenceError(f"{image_name} save failed.") from exc

            _verify_persisted_generated_image(image_path, image_name, content_type)
            saved_paths.append(image_path)
            saved_urls.append(f"/api/generated-images/{filename}")
            logger.info("%s saved: path=%s", image_name, image_path)
    except Exception as exc:
        _cleanup_incomplete_generated_images(saved_paths)
        if isinstance(exc, ImagePersistenceError):
            raise
        logger.warning(
            "Generated image save failed: user_id=%s error_type=%s error=%r",
            user_id,
            type(exc).__name__,
            exc,
        )
        raise ImagePersistenceError("Generated image save failed.") from exc

    if len(saved_urls) != 4:
        _cleanup_incomplete_generated_images(saved_paths)
        raise ImagePersistenceError("Not all generated images were saved.")

    return saved_urls


def _generated_images_root() -> Path:
    return _persistent_data_root() / "generated_images"


def _persistent_data_root() -> Path:
    volume_mount_path = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if volume_mount_path:
        return Path(volume_mount_path)
    return BASE_DIR / "storage"


def _generated_images_user_dir(user_id: int) -> Path:
    return _generated_images_root() / str(user_id)


def _is_safe_generated_image_filename(filename: str) -> bool:
    return bool(re.fullmatch(r"[0-9a-f]{32}_[1-4]\.(?:jpg|png|webp|gif)", filename))


def _content_type_from_generated_filename(filename: str) -> str:
    return {
        ".jpg": "image/jpeg",
        ".png": "image/png",
        ".webp": "image/webp",
        ".gif": "image/gif",
    }.get(Path(filename).suffix.lower(), "")


def _verify_generated_image_bytes(
    image_bytes: bytes,
    *,
    image_name: str,
    expected_content_type: str,
    task_id: str,
    user_id: int,
    generation_id: str,
) -> None:
    try:
        with Image.open(io.BytesIO(image_bytes)) as img:
            format_name = img.format
            img.verify()
        logger.info(
            "%s image verify success: task_id=%s user_id=%s generation_id=%s "
            "format=%s expected_content_type=%s size=%s",
            image_name,
            task_id,
            user_id,
            generation_id,
            format_name,
            expected_content_type,
            len(image_bytes),
        )
    except (OSError, UnidentifiedImageError) as exc:
        logger.warning(
            "%s image verify failed: task_id=%s user_id=%s generation_id=%s "
            "expected_content_type=%s error_type=%s error=%r",
            image_name,
            task_id,
            user_id,
            generation_id,
            expected_content_type,
            type(exc).__name__,
            exc,
        )
        raise ImagePersistenceError(f"{image_name} image verify failed.") from exc


def _verify_persisted_generated_image(path: Path, image_name: str, expected_content_type: str) -> None:
    try:
        with Image.open(path) as img:
            format_name = img.format
            img.verify()
        logger.info(
            "%s image verify success: path=%s format=%s expected_content_type=%s size=%s",
            image_name,
            path,
            format_name,
            expected_content_type,
            path.stat().st_size,
        )
    except (OSError, UnidentifiedImageError) as exc:
        logger.warning(
            "%s image verify failed: path=%s expected_content_type=%s error_type=%s error=%r",
            image_name,
            path,
            expected_content_type,
            type(exc).__name__,
            exc,
        )
        raise ImagePersistenceError(f"{image_name} image verify failed.") from exc


def _cleanup_incomplete_generated_images(paths: list[Path]) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(
                "Failed to cleanup incomplete generated image: path=%s error_type=%s error=%r",
                path,
                type(exc).__name__,
                exc,
            )


def _cleanup_partial_tos_uploads(
    storage_client: TosStorageClient | None,
    uploaded_objects: list[tuple[int, str]],
    *,
    task_id: str,
    user_id: int,
    generation_id: str,
) -> None:
    if not uploaded_objects:
        return

    logger.info(
        "TOS partial cleanup started: task_id=%s user_id=%s generation_id=%s object_count=%s",
        task_id,
        user_id,
        generation_id,
        len(uploaded_objects),
    )

    if storage_client is None:
        logger.warning(
            "TOS partial cleanup failed: task_id=%s user_id=%s generation_id=%s reason=missing_client",
            task_id,
            user_id,
            generation_id,
        )
        return

    cleanup_failed = False
    for image_index, object_key in uploaded_objects:
        try:
            storage_client.delete_object(object_key)
            logger.info(
                "TOS partial cleanup success: task_id=%s user_id=%s generation_id=%s "
                "object_key=%s image_index=%s",
                task_id,
                user_id,
                generation_id,
                object_key,
                image_index,
            )
        except TosStorageError as exc:
            cleanup_failed = True
            logger.warning(
                "TOS partial cleanup failed: task_id=%s user_id=%s generation_id=%s "
                "object_key=%s image_index=%s error_type=%s error=%r",
                task_id,
                user_id,
                generation_id,
                object_key,
                image_index,
                type(exc).__name__,
                exc,
            )

    if not cleanup_failed:
        logger.info(
            "TOS partial cleanup success: task_id=%s user_id=%s generation_id=%s object_count=%s",
            task_id,
            user_id,
            generation_id,
            len(uploaded_objects),
        )


async def _fetch_trusted_image(source_url: str, image_name: str) -> tuple[bytes, str]:
    _validate_image_proxy_url(source_url)
    timeout = httpx.Timeout(IMAGE_PROXY_TIMEOUT_SECONDS)
    async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
        response = await _get_with_trusted_redirects(client, source_url)
        _raise_for_bad_proxy_status(response)
        _raise_for_large_proxy_response(response)

        content_type = _detect_image_content_type(response)
        if content_type:
            logger.info(
                "Image proxy loaded direct image: image=%s url=%s content_type=%s",
                image_name,
                _safe_url_for_log(str(response.url)),
                content_type,
            )
            return response.content, content_type

        final_url = _extract_trusted_image_url_from_html(response.text)
        if not final_url:
            raise ImageProxyError(
                "Legacy image link did not return an image or a trusted byteimg.com URL. "
                f"status_code={response.status_code} "
                f"content_type={response.headers.get('content-type', '')}"
            )

        logger.info(
            "Image proxy resolved legacy HTML: image=%s source=%s final=%s",
            image_name,
            _safe_url_for_log(source_url),
            _safe_url_for_log(final_url),
        )
        final_response = await _get_with_trusted_redirects(client, final_url)
        _raise_for_bad_proxy_status(final_response)
        _raise_for_large_proxy_response(final_response)

        final_content_type = _detect_image_content_type(final_response)
        if not final_content_type:
            raise ImageProxyError(
                "Resolved byteimg.com URL did not return an image. "
                f"status_code={final_response.status_code} "
                f"content_type={final_response.headers.get('content-type', '')} "
                f"final_host={urlparse(str(final_response.url)).hostname}"
            )
        return final_response.content, final_content_type


async def _get_with_trusted_redirects(client: httpx.AsyncClient, url: str) -> httpx.Response:
    current_url = url
    for _ in range(IMAGE_PROXY_MAX_REDIRECTS + 1):
        _validate_image_proxy_url(current_url)
        try:
            response = await client.get(current_url, headers=IMAGE_PROXY_HEADERS)
        except httpx.HTTPError as exc:
            raise ImageProxyError(f"Image download transport failed ({type(exc).__name__}).") from None
        if not response.is_redirect:
            return response

        redirect_url = response.headers.get("location")
        if not redirect_url:
            raise ImageProxyError("Image redirect response did not include Location header.")

        next_url = str(response.url.join(redirect_url))
        _validate_image_proxy_url(next_url)
        logger.info(
            "Image proxy redirect: status_code=%s content_type=%s from=%s to=%s",
            response.status_code,
            response.headers.get("content-type", ""),
            _safe_url_for_log(str(response.url)),
            _safe_url_for_log(next_url),
        )
        current_url = next_url

    raise ImageProxyError("Image redirect chain is too long.")


def _validate_image_proxy_url(value: str) -> None:
    try:
        parsed = urlparse(value.strip())
        port = parsed.port
    except ValueError as exc:
        raise ImageProxyError("Image URL is invalid.", status.HTTP_400_BAD_REQUEST) from exc

    if parsed.scheme != "https" or not parsed.hostname:
        raise ImageProxyError("Image URL must be an HTTPS URL.", status.HTTP_400_BAD_REQUEST)
    if parsed.username or parsed.password:
        raise ImageProxyError("Image URL must not include credentials.", status.HTTP_400_BAD_REQUEST)
    if port not in (None, 443):
        raise ImageProxyError("Image URL port is not allowed.", status.HTTP_400_BAD_REQUEST)

    hostname = parsed.hostname.lower()
    # Exact Ark result hosts only. No wildcard bypass.
    direct_hosts = {h.strip().lower() for h in os.getenv('SEEDREAM_IMAGE_HOSTS', '').split(',') if h.strip()}
    if hostname in direct_hosts:
        return
    if hostname in IMAGE_PROXY_SOURCE_HOSTS or _is_byteimg_host(hostname):
        return

    raise ImageProxyError("Image URL host is not allowed.", status.HTTP_400_BAD_REQUEST)


def _is_byteimg_host(hostname: str | None) -> bool:
    if not hostname:
        return False
    normalized = hostname.lower()
    return normalized == IMAGE_PROXY_FINAL_HOST or normalized.endswith(IMAGE_PROXY_FINAL_HOST_SUFFIX)


def _raise_for_bad_proxy_status(response: httpx.Response) -> None:
    if response.status_code >= 400:
        raise ImageProxyError(
            f"Image URL returned HTTP {response.status_code}. "
            f"content_type={response.headers.get('content-type', '')} "
            f"final_host={urlparse(str(response.url)).hostname}"
        )


def _raise_for_large_proxy_response(response: httpx.Response) -> None:
    if len(response.content) > IMAGE_PROXY_MAX_BYTES:
        raise ImageProxyError("Image response is too large.", status.HTTP_413_REQUEST_ENTITY_TOO_LARGE)


def _detect_image_content_type(response: httpx.Response) -> str:
    content_type = response.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type in IMAGE_PROXY_CONTENT_TYPES:
        return content_type

    content = response.content
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        return "image/webp"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    return ""


def _extract_trusted_image_url_from_html(value: str) -> str:
    normalized = _decode_html_link_text(value)
    for text in (normalized, unquote(normalized)):
        for candidate in re.findall(r"https://[^\s\"'<>]+", text):
            image_url = candidate.rstrip(").,;")
            try:
                _validate_image_proxy_url(image_url)
            except ImageProxyError:
                continue
            if _is_byteimg_host(urlparse(image_url).hostname):
                return image_url
    return ""


def _decode_html_link_text(value: str) -> str:
    normalized = html.unescape(value).replace("\\/", "/")
    return re.sub(
        r"\\u([0-9a-fA-F]{4})",
        lambda match: chr(int(match.group(1), 16)),
        normalized,
    )


def _safe_url_for_log(value: str) -> str:
    try:
        parsed = urlparse(value)
    except ValueError:
        return "<invalid-url>"
    if not parsed.hostname:
        return "<invalid-url>"
    return f"{parsed.scheme}://{parsed.hostname}/[redacted]"


def _beijing_input_to_utc_text(value: str) -> str:
    normalized_value = value.strip()
    if not normalized_value:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="请输入套餐到期时间。",
        )

    try:
        parsed = datetime.fromisoformat(normalized_value)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="套餐到期时间格式不正确。",
        ) from exc

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=BEIJING_TZ)
    else:
        parsed = parsed.astimezone(BEIJING_TZ)

    return (
        parsed.astimezone(timezone.utc)
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def _parse_expire_at(value: str | None) -> datetime | None:
    if not value:
        return None

    normalized_value = value.strip()
    if normalized_value.endswith("Z"):
        normalized_value = normalized_value[:-1] + "+00:00"

    try:
        parsed = datetime.fromisoformat(normalized_value)
    except ValueError:
        logger.warning("Invalid expire_at value: %s", value)
        return datetime.min.replace(tzinfo=timezone.utc)

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(BEIJING_TZ)


def _is_complete_generation_success(result: dict) -> bool:
    images = result.get("images")
    marketing = result.get("marketing")
    return (
        result.get("success") is True
        and isinstance(images, list)
        and len([image for image in images if image]) >= 4
        and isinstance(marketing, dict)
        and any(value not in (None, "", []) for value in marketing.values())
    )


async def _read_image(file: UploadFile | None, missing_message: str) -> GenerationImageInput:
    if not file or not file.filename:
        raise HTTPException(status_code=400, detail=missing_message)

    if file.content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(status_code=400, detail="文件格式错误，请上传 JPG、JPEG、PNG 或 WEBP 图片。")

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail=missing_message)

    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="图片文件过大，请上传 15MB 以内的图片。")

    return GenerationImageInput(
        filename=file.filename,
        content_type=file.content_type or "application/octet-stream",
        data=data,
    )


class _GenerationPayload(dict):
    """Internal snapshot is an attribute, never a public API dictionary key."""
    context_snapshot = None


def _begin_context(user_id, front, back):
    try:
        return CONTEXT_SERVICE.begin(user_id, front, back) if CONTEXT_SERVICE else None
    except Exception:
        logger.warning('Original staging unavailable: user_id=%s', user_id)
        return None


async def _register_context(stage_id, user_id, task_id, urls, result):
    if not stage_id or CONTEXT_SERVICE is None:
        return
    try:
        generation_id, _ = _generation_image_keys_from_urls(user_id, urls)
        await asyncio.to_thread(CONTEXT_SERVICE.register, stage_id, generation_id, user_id,
                                task_id, getattr(result, 'context_snapshot', None) or {})
    except Exception:
        logger.warning('Original context registration failed: user_id=%s', user_id)
        _abandon_context(stage_id)


def _wake_contexts():
    if CONTEXT_SERVICE:
        CONTEXT_SERVICE.wake.set()


def _abandon_context(stage_id):
    if stage_id and CONTEXT_SERVICE:
        try:
            CONTEXT_SERVICE.abandon(stage_id)
        except Exception:
            logger.warning('Original staging cleanup deferred.')


@app.get('/api/generations/{generation_id}/originals/{role}')
def original_image(generation_id: str, role: str, current_user: User = Depends(require_current_user)):
    if CONTEXT_SERVICE is None:
        raise HTTPException(status_code=503, detail='原图读取暂不可用。')
    try:
        content, mime = CONTEXT_SERVICE.read_original(generation_id, current_user.id, role)
        return Response(content, media_type=mime, headers={'Cache-Control': 'private, no-store'})
    except (ValueError, FileNotFoundError):
        raise HTTPException(status_code=404, detail='原图不存在或尚未保存。') from None
    except Exception:
        raise HTTPException(status_code=502, detail='原图读取失败，请稍后重试。') from None
