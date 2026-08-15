import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any


BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = BASE_DIR / "data"
DEFAULT_DB_PATH = DATA_DIR / "app.db"


def get_database_path() -> Path:
    configured_path = os.getenv("APP_DATABASE_PATH", "").strip()
    return Path(configured_path) if configured_path else DEFAULT_DB_PATH


@dataclass(frozen=True)
class User:
    id: int
    username: str
    password_hash: str
    remaining_credits: int
    plan: str
    expire_at: str | None
    status: str
    is_admin: bool
    created_at: str
    updated_at: str


def utc_now_text() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def default_expire_at(days: int = 30) -> str:
    return (
        (datetime.now(timezone.utc) + timedelta(days=days))
        .replace(microsecond=0)
        .isoformat()
        .replace("+00:00", "Z")
    )


def get_connection() -> sqlite3.Connection:
    db_path = get_database_path()
    db_path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    return connection


def init_db() -> None:
    with get_connection() as connection:
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                remaining_credits INTEGER NOT NULL DEFAULT 0,
                plan TEXT NOT NULL DEFAULT 'trial',
                expire_at TEXT,
                status TEXT NOT NULL DEFAULT 'active',
                is_admin INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_users_username ON users(username)"
        )


def row_to_user(row: sqlite3.Row | None) -> User | None:
    if row is None:
        return None

    data: dict[str, Any] = dict(row)
    return User(
        id=int(data["id"]),
        username=str(data["username"]),
        password_hash=str(data["password_hash"]),
        remaining_credits=int(data["remaining_credits"]),
        plan=str(data["plan"]),
        expire_at=data["expire_at"],
        status=str(data["status"]),
        is_admin=bool(data["is_admin"]),
        created_at=str(data["created_at"]),
        updated_at=str(data["updated_at"]),
    )


def get_user_by_username(username: str) -> User | None:
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM users WHERE username = ?",
            (username,),
        ).fetchone()
    return row_to_user(row)


def get_user_by_id(user_id: int) -> User | None:
    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return row_to_user(row)


def list_users() -> list[User]:
    with get_connection() as connection:
        rows = connection.execute(
            "SELECT * FROM users ORDER BY id ASC",
        ).fetchall()
    return [user for row in rows if (user := row_to_user(row)) is not None]


def delete_user(user_id: int) -> bool:
    with get_connection() as connection:
        cursor = connection.execute(
            "DELETE FROM users WHERE id = ?",
            (user_id,),
        )
    return cursor.rowcount == 1


def decrement_remaining_credit(user_id: int) -> User | None:
    now = utc_now_text()
    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE users
            SET remaining_credits = remaining_credits - 1,
                updated_at = ?
            WHERE id = ?
              AND remaining_credits > 0
            """,
            (now, user_id),
        )
        if cursor.rowcount != 1:
            return None

        row = connection.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return row_to_user(row)


def set_user_password_hash(user_id: int, password_hash: str) -> User | None:
    now = utc_now_text()
    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE users
            SET password_hash = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (password_hash, now, user_id),
        )
        if cursor.rowcount != 1:
            return None

        row = connection.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return row_to_user(row)


def adjust_user_credits(user_id: int, amount: int) -> User | None:
    now = utc_now_text()
    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE users
            SET remaining_credits = max(remaining_credits + ?, 0),
                updated_at = ?
            WHERE id = ?
            """,
            (amount, now, user_id),
        )
        if cursor.rowcount != 1:
            return None

        row = connection.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return row_to_user(row)


def set_user_expire_at(user_id: int, expire_at: str) -> User | None:
    now = utc_now_text()
    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE users
            SET expire_at = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (expire_at, now, user_id),
        )
        if cursor.rowcount != 1:
            return None

        row = connection.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return row_to_user(row)


def set_user_status(user_id: int, user_status: str) -> User | None:
    now = utc_now_text()
    with get_connection() as connection:
        cursor = connection.execute(
            """
            UPDATE users
            SET status = ?,
                updated_at = ?
            WHERE id = ?
            """,
            (user_status, now, user_id),
        )
        if cursor.rowcount != 1:
            return None

        row = connection.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()
    return row_to_user(row)


def create_user(
    *,
    username: str,
    password_hash: str,
    remaining_credits: int = 30,
    plan: str = "trial",
    expire_at: str | None = None,
    status: str = "active",
    is_admin: bool = False,
) -> User:
    now = utc_now_text()
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO users (
                username,
                password_hash,
                remaining_credits,
                plan,
                expire_at,
                status,
                is_admin,
                created_at,
                updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                username,
                password_hash,
                remaining_credits,
                plan,
                expire_at,
                status,
                1 if is_admin else 0,
                now,
                now,
            ),
        )
        user_id = int(cursor.lastrowid)

    user = get_user_by_id(user_id)
    if user is None:
        raise RuntimeError("Created user could not be loaded.")
    return user
