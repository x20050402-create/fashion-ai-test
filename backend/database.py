import os
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable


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


@dataclass(frozen=True)
class GenerationRecord:
    id: int
    generation_id: str
    user_id: int
    created_at: str
    status: str
    image_1_key: str
    image_2_key: str
    image_3_key: str
    image_4_key: str
    xiaohongshu_titles: str
    xiaohongshu_content: str
    wechat_copy: str
    marketing_json: str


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
        connection.execute(
            """
            CREATE TABLE IF NOT EXISTS generations (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                generation_id TEXT NOT NULL UNIQUE,
                user_id INTEGER NOT NULL,
                created_at TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'success',
                image_1_key TEXT NOT NULL,
                image_2_key TEXT NOT NULL,
                image_3_key TEXT NOT NULL,
                image_4_key TEXT NOT NULL,
                xiaohongshu_titles TEXT NOT NULL DEFAULT '[]',
                xiaohongshu_content TEXT NOT NULL DEFAULT '',
                wechat_copy TEXT NOT NULL DEFAULT '',
                marketing_json TEXT NOT NULL DEFAULT '{}',
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
            """
        )
        connection.execute(
            "CREATE INDEX IF NOT EXISTS idx_generations_user_created ON generations(user_id, created_at DESC)"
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


def row_to_generation(row: sqlite3.Row | None) -> GenerationRecord | None:
    if row is None:
        return None

    data: dict[str, Any] = dict(row)
    return GenerationRecord(
        id=int(data["id"]),
        generation_id=str(data["generation_id"]),
        user_id=int(data["user_id"]),
        created_at=str(data["created_at"]),
        status=str(data["status"]),
        image_1_key=str(data["image_1_key"]),
        image_2_key=str(data["image_2_key"]),
        image_3_key=str(data["image_3_key"]),
        image_4_key=str(data["image_4_key"]),
        xiaohongshu_titles=str(data["xiaohongshu_titles"]),
        xiaohongshu_content=str(data["xiaohongshu_content"]),
        wechat_copy=str(data["wechat_copy"]),
        marketing_json=str(data["marketing_json"]),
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


def list_generations_for_user(user_id: int, limit: int = 30) -> list[GenerationRecord]:
    safe_limit = min(max(int(limit), 1), 50)
    with get_connection() as connection:
        rows = connection.execute(
            """
            SELECT *
            FROM generations
            WHERE user_id = ?
              AND status = 'success'
            ORDER BY created_at DESC, id DESC
            LIMIT ?
            """,
            (user_id, safe_limit),
        ).fetchall()
    return [generation for row in rows if (generation := row_to_generation(row)) is not None]


def get_generation_for_user(generation_id: str, user_id: int) -> GenerationRecord | None:
    with get_connection() as connection:
        row = connection.execute(
            """
            SELECT *
            FROM generations
            WHERE generation_id = ?
              AND user_id = ?
              AND status = 'success'
            """,
            (generation_id, user_id),
        ).fetchone()
    return row_to_generation(row)


class GenerationDeleteConflict(RuntimeError):
    """The history row changed after it was selected for deletion."""


def delete_generation_for_user(
    generation: GenerationRecord,
    delete_images: Callable[[GenerationRecord], None],
) -> bool:
    """Verify ownership around storage deletion; hold the write lock only for SQL."""
    def matches(current: GenerationRecord | None) -> bool:
        return current is not None and current.status == "success" and current.id == generation.id and (
            current.image_1_key,
            current.image_2_key,
            current.image_3_key,
            current.image_4_key,
        ) == (
            generation.image_1_key,
            generation.image_2_key,
            generation.image_3_key,
            generation.image_4_key,
        )

    with get_connection() as connection:
        row = connection.execute(
            "SELECT * FROM generations WHERE generation_id = ? AND user_id = ?",
            (generation.generation_id, generation.user_id),
        ).fetchone()
        current = row_to_generation(row)
        if current is None:
            return False
        if not matches(current):
            raise GenerationDeleteConflict("Generation status or image keys changed.")

    delete_images(current)

    with get_connection() as connection:
        connection.execute("BEGIN IMMEDIATE")
        row = connection.execute(
            "SELECT * FROM generations WHERE generation_id = ? AND user_id = ?",
            (generation.generation_id, generation.user_id),
        ).fetchone()
        current = row_to_generation(row)
        if current is None:
            return False
        if not matches(current):
            raise GenerationDeleteConflict("Generation status or image keys changed.")
        cursor = connection.execute(
            """
            DELETE FROM generations
            WHERE id = ? AND generation_id = ? AND user_id = ? AND status = 'success'
              AND image_1_key = ? AND image_2_key = ?
              AND image_3_key = ? AND image_4_key = ?
            """,
            (
                current.id, current.generation_id, current.user_id,
                current.image_1_key, current.image_2_key,
                current.image_3_key, current.image_4_key,
            ),
        )
        if cursor.rowcount != 1:
            raise GenerationDeleteConflict("Generation deletion affected an unexpected number of rows.")
    return True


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


def create_generation_record(
    *,
    generation_id: str,
    user_id: int,
    image_1_key: str,
    image_2_key: str,
    image_3_key: str,
    image_4_key: str,
    xiaohongshu_titles: str,
    xiaohongshu_content: str,
    wechat_copy: str,
    marketing_json: str,
    status: str = "success",
) -> GenerationRecord:
    now = utc_now_text()
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO generations (
                generation_id,
                user_id,
                created_at,
                status,
                image_1_key,
                image_2_key,
                image_3_key,
                image_4_key,
                xiaohongshu_titles,
                xiaohongshu_content,
                wechat_copy,
                marketing_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                generation_id,
                user_id,
                now,
                status,
                image_1_key,
                image_2_key,
                image_3_key,
                image_4_key,
                xiaohongshu_titles,
                xiaohongshu_content,
                wechat_copy,
                marketing_json,
            ),
        )
        row = connection.execute(
            "SELECT * FROM generations WHERE id = ?",
            (int(cursor.lastrowid),),
        ).fetchone()

    generation = row_to_generation(row)
    if generation is None:
        raise RuntimeError("Created generation record could not be loaded.")
    return generation


def create_generation_record_and_decrement_credit(
    *,
    generation_id: str,
    user_id: int,
    image_1_key: str,
    image_2_key: str,
    image_3_key: str,
    image_4_key: str,
    xiaohongshu_titles: str,
    xiaohongshu_content: str,
    wechat_copy: str,
    marketing_json: str,
    status: str = "success",
) -> tuple[GenerationRecord, User]:
    now = utc_now_text()
    with get_connection() as connection:
        cursor = connection.execute(
            """
            INSERT INTO generations (
                generation_id,
                user_id,
                created_at,
                status,
                image_1_key,
                image_2_key,
                image_3_key,
                image_4_key,
                xiaohongshu_titles,
                xiaohongshu_content,
                wechat_copy,
                marketing_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                generation_id,
                user_id,
                now,
                status,
                image_1_key,
                image_2_key,
                image_3_key,
                image_4_key,
                xiaohongshu_titles,
                xiaohongshu_content,
                wechat_copy,
                marketing_json,
            ),
        )
        generation_row = connection.execute(
            "SELECT * FROM generations WHERE id = ?",
            (int(cursor.lastrowid),),
        ).fetchone()
        credit_cursor = connection.execute(
            """
            UPDATE users
            SET remaining_credits = remaining_credits - 1,
                updated_at = ?
            WHERE id = ?
              AND remaining_credits > 0
            """,
            (now, user_id),
        )
        if credit_cursor.rowcount != 1:
            raise RuntimeError("Credit deduction failed.")

        user_row = connection.execute(
            "SELECT * FROM users WHERE id = ?",
            (user_id,),
        ).fetchone()

    generation = row_to_generation(generation_row)
    user = row_to_user(user_row)
    if generation is None:
        raise RuntimeError("Created generation record could not be loaded.")
    if user is None:
        raise RuntimeError("Updated user could not be loaded.")
    return generation, user
