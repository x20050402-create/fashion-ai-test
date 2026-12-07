import os
import sqlite3
import json
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable


def _init_contexts(connection):
    connection.execute("""CREATE TABLE IF NOT EXISTS generation_contexts (
        generation_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL, task_id TEXT UNIQUE,
        status TEXT NOT NULL CHECK(status IN ('PENDING','UPLOADING','COMPLETED','PARTIAL','ERROR','DELETING','DELETE_ERROR')),
        front_object_key TEXT, back_object_key TEXT,
        front_mime TEXT, back_mime TEXT, front_format TEXT, back_format TEXT,
        front_bytes INTEGER, back_bytes INTEGER, front_sha256 TEXT, back_sha256 TEXT,
        front_state TEXT NOT NULL, back_state TEXT NOT NULL,
        fashion_analysis_json TEXT, qwen_plan_json TEXT, executed_prompts_json TEXT, selection_json TEXT,
        snapshot_schema_version INTEGER NOT NULL DEFAULT 1, gemini_model TEXT, qwen_model TEXT,
        stage_id TEXT NOT NULL UNIQUE, spool_ready_at TEXT,
        retry_count INTEGER NOT NULL DEFAULT 0, next_retry_at REAL NOT NULL DEFAULT 0,
        last_error_code TEXT, worker_epoch TEXT, heartbeat_at TEXT,
        state_version INTEGER NOT NULL DEFAULT 0, upload_attempt_id TEXT,
        delete_requested_at TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
    )""")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_context_work ON generation_contexts(status,next_retry_at)")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_context_user ON generation_contexts(user_id,status)")


@contextmanager
def context_connection():
    # Separate short transactions: never hold the SQLite writer across storage I/O.
    connection = get_connection()
    try:
        connection.execute('PRAGMA busy_timeout=100')
        with connection:
            yield connection
    finally:
        connection.close()


def get_generation_context(generation_id):
    with context_connection() as c:
        row = c.execute('SELECT * FROM generation_contexts WHERE generation_id=?', (generation_id,)).fetchone()
        return dict(row) if row else None


def get_context_for_stage(stage_id):
    # The UNIQUE stage_id is also the durable binding before a manifest exists.
    with context_connection() as c:
        row = c.execute('SELECT * FROM generation_contexts WHERE stage_id=?', (stage_id,)).fetchone()
        return dict(row) if row else None


def get_context_for_user(generation_id, user_id):
    with context_connection() as c:
        row = c.execute("""SELECT x.* FROM generation_contexts x
            JOIN generations g ON g.generation_id=x.generation_id AND g.user_id=x.user_id
            JOIN users u ON u.id=x.user_id
            WHERE x.generation_id=? AND x.user_id=? AND g.status='success'""", (generation_id,user_id)).fetchone()
        return dict(row) if row else None


def list_generation_contexts():
    with context_connection() as c:
        return [dict(r) for r in c.execute('SELECT * FROM generation_contexts ORDER BY created_at')]


def register_generation_context(generation_id, user_id, task_id, manifest, snapshot, ready):
    from .image_storage import build_original_object_key
    data = dict(generation_id=generation_id, user_id=user_id, task_id=task_id,
                stage_id=manifest['stage_id'], status='PENDING' if ready else 'ERROR',
                spool_ready_at=utc_now_text() if ready else None,
                last_error_code=None if ready else 'SPOOL_WAIT_TIMEOUT',
                created_at=utc_now_text(), updated_at=utc_now_text())
    for role in ('front','back'):
        meta = manifest['images'].get(role)
        data[role+'_state'] = 'PENDING' if meta else 'NOT_PROVIDED'
        if meta:
            for field in ('mime','format','bytes','sha256'):
                data[role+'_'+field] = meta[field]
            data[role+'_object_key'] = build_original_object_key(user_id,generation_id,role,meta['format'])
    for name in ('fashion_analysis','qwen_plan','executed_prompts','selection'):
        value = snapshot.get(name)
        data[name+'_json'] = json.dumps(value,ensure_ascii=False) if value is not None else None
    for name in ('gemini_model','qwen_model'):
        value = snapshot.get(name)
        data[name] = value if isinstance(value,str) else None
    with context_connection() as c:
        c.execute('BEGIN IMMEDIATE')
        if not c.execute('SELECT 1 FROM users WHERE id=?',(user_id,)).fetchone():
            raise GenerationDeleteConflict('Account no longer exists.')
        c.execute('INSERT INTO generation_contexts ('+','.join(data)+') VALUES ('+','.join('?' for _ in data)+')',tuple(data.values()))
    return get_generation_context(generation_id)


_CONTEXT_MUTABLE = {'status','front_state','back_state','spool_ready_at','retry_count','next_retry_at',
                    'last_error_code','worker_epoch','heartbeat_at','upload_attempt_id','delete_requested_at'}


def update_generation_context(row, **changes):
    # Snapshot columns are intentionally excluded. Stale attempts cannot publish state.
    if not changes or set(changes) - _CONTEXT_MUTABLE:
        raise ValueError('Invalid context state update.')
    changes['updated_at'] = utc_now_text()
    with context_connection() as c:
        cursor = c.execute('UPDATE generation_contexts SET '+','.join(k+'=?' for k in changes)+
            ',state_version=state_version+1 WHERE generation_id=? AND state_version=? AND status=? '
            'AND upload_attempt_id IS ?', (*changes.values(),row['generation_id'],row['state_version'],
                                          row['status'],row['upload_attempt_id']))
        if cursor.rowcount != 1:
            raise GenerationDeleteConflict('Context state changed.')
    return get_generation_context(row['generation_id'])


def discard_uncommitted_context(row):
    with context_connection() as c:
        c.execute('BEGIN IMMEDIATE')
        if c.execute('SELECT 1 FROM generations WHERE generation_id=?',(row['generation_id'],)).fetchone():
            raise GenerationDeleteConflict('History already exists.')
        c.execute('DELETE FROM generation_contexts WHERE generation_id=? AND state_version=?',
                  (row['generation_id'],row['state_version']))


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
        _init_contexts(connection)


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
    *, context_attempt: str | None = None,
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

        # Optional inspection tombstone commits before storage I/O. This blocks
        # discovery/publication even for legacy history without an original context.
        from .inspection.repository import mark_history_deleting
        if not mark_history_deleting(connection, generation.generation_id, generation.user_id, current.id):
            return False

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
        context = connection.execute("SELECT * FROM generation_contexts WHERE generation_id=?",
                                     (generation.generation_id,)).fetchone()
        if context is not None:
            if (context['status'] != 'DELETING' or context['upload_attempt_id'] != context_attempt
                    or context['user_id'] != generation.user_id):
                raise GenerationDeleteConflict("Context deletion ownership changed.")
            connection.execute("DELETE FROM generation_contexts WHERE generation_id=?", (generation.generation_id,))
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
        connection.execute("BEGIN IMMEDIATE")
        if connection.execute(
            "SELECT 1 FROM generations WHERE user_id=? UNION ALL SELECT 1 FROM generation_contexts WHERE user_id=? LIMIT 1",
            (user_id, user_id),
        ).fetchone():
            raise GenerationDeleteConflict("Delete generation history before deleting this account.")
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
