import logging
from sqlite3 import IntegrityError
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv
from fastapi import Depends, FastAPI, File, HTTPException, Request, UploadFile, status
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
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
    return FileResponse(FRONTEND_DIR / "admin.html")


@app.get("/api/health")
async def health() -> dict[str, bool | str]:
    return {"success": True, "status": "ok"}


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
