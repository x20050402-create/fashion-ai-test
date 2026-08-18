import asyncio
import html
import logging
import os
import re
from sqlite3 import IntegrityError
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote, urlparse
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, HTTPException, Query, Request, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from PIL import Image, UnidentifiedImageError
from pydantic import BaseModel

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
from .coze_client import (
    CozeConfigError,
    CozeUploadError,
    CozeWorkflowError,
    UploadedFileData,
    run_workflow,
    upload_file,
)
from .database import (
    User,
    adjust_user_credits,
    create_user,
    delete_user,
    decrement_remaining_credit,
    get_user_by_id,
    get_user_by_username,
    init_db,
    list_users,
    set_user_expire_at,
    set_user_password_hash,
    set_user_status,
)


load_dotenv()
logging.basicConfig(level=logging.INFO)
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
IMAGE_PROXY_HEADERS = {
    "Accept": "image/avif,image/webp,image/apng,image/svg+xml,image/*,*/*;q=0.8",
    "User-Agent": "Mozilla/5.0 (compatible; AIClothingImageProxy/1.0)",
}
GENERATION_POLL_STATUSES = {"pending", "running", "success", "failed"}
GENERATION_TASKS: dict[str, dict] = {}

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


@app.on_event("startup")
async def startup() -> None:
    validate_auth_settings()
    init_db()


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
async def generated_image(
    filename: str,
    current_user: User = Depends(require_current_user),
) -> FileResponse:
    if not _is_safe_generated_image_filename(filename):
        logger.info(
            "Serving generated image rejected: filename=%s user_id=%s status=404 reason=unsafe_filename",
            filename,
            current_user.id,
        )
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="图片不存在。")

    user_dir = _generated_images_user_dir(current_user.id)
    image_path = (user_dir / filename).resolve()
    expected_parent = user_dir.resolve()
    exists = image_path.is_file()
    if image_path.parent != expected_parent or not exists:
        logger.info(
            "Serving generated image:\nfilename=%s\npath=%s\nexists=%s\nfile_size=0\ncontent_type=\ncontent_length=0\nuser_id=%s\nstatus=404",
            filename,
            image_path,
            exists,
            current_user.id,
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
            current_user.id,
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
        current_user.id,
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
    asyncio.create_task(_run_generate_task(task_id, current_user.id, front_data, back_data))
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


@app.post("/api/generate")
async def generate(
    front_image: UploadFile | None = File(None),
    back_image: UploadFile | None = File(None),
    current_user: User = Depends(require_current_user),
) -> dict:
    _require_generation_allowed(current_user.id)

    front_data = await _read_image(front_image, "请上传服装正面图。")
    back_data = await _read_image(back_image, "请上传服装背面图。") if back_image else None

    try:
        front_file_id = await upload_file(front_data, image_name="front_image")
        back_file_id = (
            await upload_file(back_data, image_name="back_image")
            if back_data
            else front_file_id
        )
        result = await run_workflow(front_file_id, back_file_id)

        if not _is_complete_generation_success(result):
            logger.warning("Generation result is incomplete; credits were not deducted.")
            raise CozeWorkflowError("Coze workflow result is incomplete.")

        saved_image_urls = await _persist_generated_images(
            result["images"][:4],
            user_id=current_user.id,
        )
        result["images"] = saved_image_urls
        for index, image_url in enumerate(saved_image_urls, start=1):
            result[f"data{index}"] = image_url

        updated_user = decrement_remaining_credit(current_user.id)
        if updated_user is None:
            logger.warning("Credit deduction failed for user_id=%s", current_user.id)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="生成已完成，但额度扣减失败，请联系工作人员核对。",
            )

        result["user"] = public_user(updated_user)
        result["remaining_credits"] = updated_user.remaining_credits
        return result
    except CozeUploadError as exc:
        logger.warning("Image upload failed: %s", exc)
        raise HTTPException(status_code=502, detail="图片上传失败，请稍后重试。") from exc
    except CozeWorkflowError as exc:
        logger.warning("Workflow generation failed: %s", exc)
        raise HTTPException(status_code=502, detail="AI生成失败，请稍后重试。") from exc
    except ImagePersistenceError as exc:
        logger.warning("Generated image persistence failed: %s", exc)
        raise HTTPException(status_code=502, detail="图片保存失败，请稍后重试。") from exc
    except TimeoutError as exc:
        logger.warning("Generation timed out: %s", exc)
        raise HTTPException(
            status_code=504,
            detail="生成时间较长或请求超时，请稍后重试。",
        ) from exc
    except CozeConfigError as exc:
        logger.error("Coze configuration is incomplete: %s", exc)
        raise HTTPException(status_code=500, detail="服务端配置不完整，请检查环境变量。") from exc
    except Exception as exc:
        logger.exception("Unexpected generation error")
        raise HTTPException(status_code=500, detail="生成失败，请稍后重试。") from exc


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


def _is_admin_user(user: User) -> bool:
    return bool(user.is_admin)


async def _run_generate_task(
    task_id: str,
    user_id: int,
    front_data: UploadedFileData,
    back_data: UploadedFileData | None,
) -> None:
    task = GENERATION_TASKS.get(task_id)
    if task is None:
        return

    task["status"] = "running"
    logger.info("Generation task started: task_id=%s user_id=%s", task_id, user_id)

    try:
        _require_generation_allowed(user_id)

        front_file_id = await upload_file(front_data, image_name="front_image")
        back_file_id = (
            await upload_file(back_data, image_name="back_image")
            if back_data
            else front_file_id
        )
        result = await run_workflow(front_file_id, back_file_id)

        if not _is_complete_generation_success(result):
            logger.warning("Generation task result is incomplete: task_id=%s", task_id)
            raise CozeWorkflowError("Coze workflow result is incomplete.")

        saved_image_urls = await _persist_generated_images(
            result["images"][:4],
            user_id=user_id,
        )
        result["images"] = saved_image_urls
        for index, image_url in enumerate(saved_image_urls, start=1):
            result[f"data{index}"] = image_url

        updated_user = decrement_remaining_credit(user_id)
        if updated_user is None:
            logger.warning("Generation task credit deduction failed: task_id=%s user_id=%s", task_id, user_id)
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="生成已完成，但额度扣减失败，请联系工作人员核对。",
            )

        result["user"] = public_user(updated_user)
        result["remaining_credits"] = updated_user.remaining_credits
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


def _generation_task_error_message(exc: Exception) -> str:
    if isinstance(exc, HTTPException):
        detail = exc.detail
        return str(detail) if detail else "生成失败，请稍后重试。"
    if isinstance(exc, ImagePersistenceError):
        return "图片保存失败，请稍后重试。"
    if isinstance(exc, TimeoutError):
        return "生成时间较长或请求超时，请稍后重试。"
    if isinstance(exc, CozeUploadError):
        return "图片上传失败，请稍后重试。"
    if isinstance(exc, CozeWorkflowError):
        return "AI生成失败，请稍后重试。"
    if isinstance(exc, CozeConfigError):
        return "服务端配置不完整，请检查环境变量。"
    return "生成失败，请稍后重试。"


async def _persist_generated_images(source_urls: list[str], user_id: int) -> list[str]:
    if len(source_urls) < 4:
        raise ImagePersistenceError("Expected 4 generated image URLs before persistence.")

    user_dir = _generated_images_user_dir(user_id)
    task_id = uuid4().hex
    saved_paths: list[Path] = []
    saved_urls: list[str] = []

    try:
        user_dir.mkdir(parents=True, exist_ok=True)
        for index, source_url in enumerate(source_urls[:4], start=1):
            image_name = f"data{index}"
            try:
                logger.info("%s resolve started", image_name)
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

            filename = f"{task_id}_{index}{extension}"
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
    volume_mount_path = os.getenv("RAILWAY_VOLUME_MOUNT_PATH", "").strip()
    if volume_mount_path:
        return Path(volume_mount_path) / "generated_images"
    return BASE_DIR / "storage" / "generated_images"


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
                "Coze image link did not return an image or a trusted byteimg.com URL. "
                f"status_code={response.status_code} "
                f"content_type={response.headers.get('content-type', '')}"
            )

        logger.info(
            "Image proxy resolved Coze HTML: image=%s source=%s final=%s",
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
        response = await client.get(current_url, headers=IMAGE_PROXY_HEADERS)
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
    return f"{parsed.scheme}://{parsed.hostname}{parsed.path}"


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


async def _read_image(file: UploadFile | None, missing_message: str) -> UploadedFileData:
    if not file or not file.filename:
        raise HTTPException(status_code=400, detail=missing_message)

    if file.content_type not in ALLOWED_CONTENT_TYPES:
        raise HTTPException(status_code=400, detail="文件格式错误，请上传 JPG、JPEG、PNG 或 WEBP 图片。")

    data = await file.read()
    if not data:
        raise HTTPException(status_code=400, detail=missing_message)

    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=400, detail="图片文件过大，请上传 15MB 以内的图片。")

    return UploadedFileData(
        filename=file.filename,
        content_type=file.content_type or "application/octet-stream",
        data=data,
    )
