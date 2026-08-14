import base64
import hashlib
import hmac
import json
import os
import secrets
import time
from typing import Any

from fastapi import HTTPException, Request, Response, status

from .database import User, get_user_by_id


PASSWORD_SCHEME = "pbkdf2_sha256"
PASSWORD_ITERATIONS = int(os.getenv("PASSWORD_HASH_ITERATIONS", "600000"))
SESSION_COOKIE_NAME = "fashion_ai_session"
SESSION_MAX_AGE_SECONDS = int(os.getenv("SESSION_MAX_AGE_SECONDS", str(7 * 24 * 60 * 60)))
DEV_SESSION_SECRET = secrets.token_urlsafe(32)


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(value: str) -> bytes:
    padding = "=" * (-len(value) % 4)
    return base64.urlsafe_b64decode((value + padding).encode("ascii"))


def _session_secret() -> bytes:
    configured_secret = os.getenv("SESSION_SECRET_KEY", "").strip()
    if configured_secret:
        return configured_secret.encode("utf-8")
    if _is_production():
        raise RuntimeError("SESSION_SECRET_KEY must be configured in production.")
    return DEV_SESSION_SECRET.encode("utf-8")


def _is_production() -> bool:
    return os.getenv("APP_ENV", "").strip().lower() == "production"


def validate_auth_settings() -> None:
    if _is_production() and not os.getenv("SESSION_SECRET_KEY", "").strip():
        raise RuntimeError("SESSION_SECRET_KEY must be configured in production.")


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        PASSWORD_ITERATIONS,
    )
    return f"{PASSWORD_SCHEME}${PASSWORD_ITERATIONS}${_b64encode(salt)}${_b64encode(digest)}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        scheme, iterations_text, salt_text, digest_text = stored_hash.split("$", 3)
        iterations = int(iterations_text)
        salt = _b64decode(salt_text)
        expected_digest = _b64decode(digest_text)
    except (ValueError, TypeError):
        return False

    if scheme != PASSWORD_SCHEME:
        return False

    actual_digest = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode("utf-8"),
        salt,
        iterations,
    )
    return hmac.compare_digest(actual_digest, expected_digest)


def create_session_token(user: User) -> str:
    payload = {
        "user_id": user.id,
        "exp": int(time.time()) + SESSION_MAX_AGE_SECONDS,
    }
    payload_json = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    payload_text = _b64encode(payload_json)
    signature = hmac.new(
        _session_secret(),
        payload_text.encode("ascii"),
        hashlib.sha256,
    ).digest()
    return f"{payload_text}.{_b64encode(signature)}"


def read_session_token(token: str | None) -> dict[str, Any] | None:
    if not token or "." not in token:
        return None

    payload_text, signature_text = token.rsplit(".", 1)
    expected_signature = hmac.new(
        _session_secret(),
        payload_text.encode("ascii"),
        hashlib.sha256,
    ).digest()

    try:
        provided_signature = _b64decode(signature_text)
    except (ValueError, TypeError):
        return None

    if not hmac.compare_digest(provided_signature, expected_signature):
        return None

    try:
        payload = json.loads(_b64decode(payload_text).decode("utf-8"))
    except (ValueError, TypeError, json.JSONDecodeError):
        return None

    if not isinstance(payload, dict):
        return None

    expires_at = payload.get("exp")
    if not isinstance(expires_at, int) or expires_at < int(time.time()):
        return None

    return payload


def set_login_cookie(response: Response, user: User) -> None:
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=create_session_token(user),
        max_age=SESSION_MAX_AGE_SECONDS,
        httponly=True,
        samesite="lax",
        secure=os.getenv("SESSION_COOKIE_SECURE", "").lower() == "true",
        path="/",
    )


def clear_login_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def get_current_user_optional(request: Request) -> User | None:
    payload = read_session_token(request.cookies.get(SESSION_COOKIE_NAME))
    if payload is None:
        return None

    user_id = payload.get("user_id")
    if not isinstance(user_id, int):
        return None

    return get_user_by_id(user_id)


def require_current_user(request: Request) -> User:
    user = get_current_user_optional(request)
    if user is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="请先登录后再使用。",
        )
    return user


def public_user(user: User) -> dict[str, Any]:
    return {
        "id": user.id,
        "username": user.username,
        "remaining_credits": user.remaining_credits,
        "plan": user.plan,
        "expire_at": user.expire_at,
        "status": user.status,
        "is_admin": user.is_admin,
    }
