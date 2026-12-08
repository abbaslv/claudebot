"""SQLite data layer: users, sessions, messages. No Telegram imports here."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Literal

import aiosqlite

UserStatus = Literal["pending", "allowed", "denied"]
MessageRole = Literal["user", "assistant"]
# Bash is opt-in, never on by default (see PLAN.md v4 decision log): unlike
# Read/Write/Edit, a shell command has no path to check against cwd, so
# there's no equivalent of the "denied outside cwd" boundary Write/Edit get
# for free. A new session's default tools below deliberately exclude it.
SelectableTool = Literal["Read", "Write", "Edit", "Bash"]
EditMode = Literal["auto", "manual"]
DEFAULT_TOOLS: tuple[SelectableTool, ...] = ("Read", "Write", "Edit")
SELECTABLE_TOOLS: tuple[SelectableTool, ...] = ("Read", "Write", "Edit", "Bash")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    telegram_id INTEGER PRIMARY KEY,
    username TEXT,
    status TEXT NOT NULL CHECK (status IN ('pending', 'allowed', 'denied')),
    is_admin INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    current_project TEXT
);

-- project is "personal" (the implicit per-user sandbox) or a name from the
-- admin-configured PROJECTS allowlist. No path is stored here — a
-- project's filesystem path always comes from live config, so an admin
-- changing a project's path can never leave a row pointing at a stale one.
-- tools: comma-separated subset of SELECTABLE_TOOLS. edit_mode: "auto"
-- (acceptEdits, current default) or "manual" (Claude asks before each
-- Write/Edit via the can_use_tool bridge in bot/approval.py).
CREATE TABLE IF NOT EXISTS sessions (
    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
    project TEXT NOT NULL,
    claude_session_id TEXT,
    updated_at TEXT NOT NULL,
    tools TEXT NOT NULL DEFAULT 'Read,Write,Edit',
    edit_mode TEXT NOT NULL DEFAULT 'auto' CHECK (edit_mode IN ('auto', 'manual')),
    PRIMARY KEY (telegram_id, project)
);

CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    telegram_id INTEGER NOT NULL REFERENCES users(telegram_id),
    role TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    text TEXT NOT NULL,
    ts TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_messages_telegram_id ON messages(telegram_id);
"""

PERSONAL_PROJECT = "personal"


@dataclass(frozen=True)
class User:
    telegram_id: int
    username: str | None
    status: UserStatus
    is_admin: bool
    created_at: str
    current_project: str | None


@dataclass(frozen=True)
class Session:
    telegram_id: int
    project: str
    claude_session_id: str | None
    updated_at: str
    tools: tuple[str, ...]
    edit_mode: EditMode


def current_project_of(user: User) -> str:
    return user.current_project or PERSONAL_PROJECT


def _now() -> str:
    return datetime.now(UTC).isoformat()


# Columns added after the initial CREATE TABLE — CREATE TABLE IF NOT EXISTS
# is a no-op against an existing table, so an already-deployed DB needs
# these added explicitly. (table, column, ddl-fragment-after-column-name)
# Additive only: a structural change (the v2 sessions PK move away from
# telegram_id-alone) isn't coverable by ALTER TABLE ADD COLUMN and needs a
# one-off manual fix (rename the old file aside, let init_db recreate it).
_COLUMN_MIGRATIONS = (
    ("users", "current_project", "TEXT"),
    ("sessions", "tools", "TEXT NOT NULL DEFAULT 'Read,Write,Edit'"),
    (
        "sessions",
        "edit_mode",
        "TEXT NOT NULL DEFAULT 'auto' CHECK (edit_mode IN ('auto', 'manual'))",
    ),
)


async def init_db(conn: aiosqlite.Connection) -> None:
    await conn.execute("PRAGMA foreign_keys = ON")
    await conn.execute("PRAGMA journal_mode = WAL")
    await conn.executescript(_SCHEMA)
    await _migrate_columns(conn)
    await conn.commit()


async def _migrate_columns(conn: aiosqlite.Connection) -> None:
    for table, column, ddl in _COLUMN_MIGRATIONS:
        async with conn.execute(f"PRAGMA table_info({table})") as cursor:
            existing = {row[1] async for row in cursor}
        if column not in existing:
            await conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")


def _row_to_user(row: aiosqlite.Row) -> User:
    return User(
        telegram_id=row["telegram_id"],
        username=row["username"],
        status=row["status"],
        is_admin=bool(row["is_admin"]),
        created_at=row["created_at"],
        current_project=row["current_project"],
    )


def _row_to_session(row: aiosqlite.Row) -> Session:
    return Session(
        telegram_id=row["telegram_id"],
        project=row["project"],
        claude_session_id=row["claude_session_id"],
        updated_at=row["updated_at"],
        tools=tuple(t for t in row["tools"].split(",") if t),
        edit_mode=row["edit_mode"],
    )


async def get_user(conn: aiosqlite.Connection, telegram_id: int) -> User | None:
    conn.row_factory = aiosqlite.Row
    async with conn.execute("SELECT * FROM users WHERE telegram_id = ?", (telegram_id,)) as cursor:
        row = await cursor.fetchone()
    return _row_to_user(row) if row is not None else None


async def upsert_pending_user(
    conn: aiosqlite.Connection,
    telegram_id: int,
    username: str | None,
    is_admin: bool,
) -> User:
    """Create the user as pending if new; admins are auto-allowed. Leaves an
    already-known non-admin user's status untouched (re-sending /start must
    not reset a denied or allowed user back to pending), while keeping username
    and is_admin in sync with Telegram/config."""
    status: UserStatus = "allowed" if is_admin else "pending"
    now = _now()
    await conn.execute(
        "INSERT OR IGNORE INTO users (telegram_id, username, status, is_admin, created_at) "
        "VALUES (?, ?, ?, ?, ?)",
        (telegram_id, username, status, int(is_admin), now),
    )
    if is_admin:
        await conn.execute(
            "UPDATE users SET username = ?, is_admin = 1, status = 'allowed' WHERE telegram_id = ?",
            (username, telegram_id),
        )
    else:
        await conn.execute(
            "UPDATE users SET username = ?, is_admin = 0 WHERE telegram_id = ?",
            (username, telegram_id),
        )
    await conn.commit()
    user = await get_user(conn, telegram_id)
    if user is None:
        raise RuntimeError(f"user {telegram_id} missing after upsert")
    return user


async def set_user_status(conn: aiosqlite.Connection, telegram_id: int, status: UserStatus) -> bool:
    async with conn.execute(
        "UPDATE users SET status = ? WHERE telegram_id = ?", (status, telegram_id)
    ) as cursor:
        updated = cursor.rowcount > 0
    await conn.commit()
    return updated


async def list_users(conn: aiosqlite.Connection, status: UserStatus | None = None) -> list[User]:
    conn.row_factory = aiosqlite.Row
    params: tuple[str, ...]
    if status is None:
        query, params = "SELECT * FROM users ORDER BY created_at", ()
    else:
        query = "SELECT * FROM users WHERE status = ? ORDER BY created_at"
        params = (status,)
    async with conn.execute(query, params) as cursor:
        rows = await cursor.fetchall()
    return [_row_to_user(row) for row in rows]


async def get_session(conn: aiosqlite.Connection, telegram_id: int, project: str) -> Session | None:
    conn.row_factory = aiosqlite.Row
    async with conn.execute(
        "SELECT * FROM sessions WHERE telegram_id = ? AND project = ?", (telegram_id, project)
    ) as cursor:
        row = await cursor.fetchone()
    return _row_to_session(row) if row is not None else None


async def ensure_session(conn: aiosqlite.Connection, telegram_id: int, project: str) -> Session:
    """Get the user's session row for this project, creating an empty one
    (no claude_session_id yet) if this is their first message in it. Each
    (telegram_id, project) pair resumes independently."""
    await conn.execute(
        "INSERT OR IGNORE INTO sessions (telegram_id, project, claude_session_id, updated_at) "
        "VALUES (?, ?, NULL, ?)",
        (telegram_id, project, _now()),
    )
    await conn.commit()
    session = await get_session(conn, telegram_id, project)
    if session is None:
        raise RuntimeError(f"session ({telegram_id}, {project!r}) missing after ensure")
    return session


async def set_claude_session_id(
    conn: aiosqlite.Connection, telegram_id: int, project: str, claude_session_id: str
) -> None:
    await conn.execute(
        "UPDATE sessions SET claude_session_id = ?, updated_at = ? "
        "WHERE telegram_id = ? AND project = ?",
        (claude_session_id, _now(), telegram_id, project),
    )
    await conn.commit()


async def reset_session(conn: aiosqlite.Connection, telegram_id: int, project: str) -> None:
    """Used by /new: drop the Claude session id for the current project only."""
    await conn.execute(
        "UPDATE sessions SET claude_session_id = NULL, updated_at = ? "
        "WHERE telegram_id = ? AND project = ?",
        (_now(), telegram_id, project),
    )
    await conn.commit()


async def set_session_tools(
    conn: aiosqlite.Connection, telegram_id: int, project: str, tools: Sequence[str]
) -> None:
    await conn.execute(
        "UPDATE sessions SET tools = ?, updated_at = ? WHERE telegram_id = ? AND project = ?",
        (",".join(tools), _now(), telegram_id, project),
    )
    await conn.commit()


async def set_session_edit_mode(
    conn: aiosqlite.Connection, telegram_id: int, project: str, edit_mode: EditMode
) -> None:
    await conn.execute(
        "UPDATE sessions SET edit_mode = ?, updated_at = ? WHERE telegram_id = ? AND project = ?",
        (edit_mode, _now(), telegram_id, project),
    )
    await conn.commit()


async def set_current_project(conn: aiosqlite.Connection, telegram_id: int, project: str) -> None:
    await conn.execute(
        "UPDATE users SET current_project = ? WHERE telegram_id = ?", (project, telegram_id)
    )
    await conn.commit()


async def add_message(
    conn: aiosqlite.Connection, telegram_id: int, role: MessageRole, text: str
) -> None:
    await conn.execute(
        "INSERT INTO messages (telegram_id, role, text, ts) VALUES (?, ?, ?, ?)",
        (telegram_id, role, text, _now()),
    )
    await conn.commit()


async def wipe_user_data(conn: aiosqlite.Connection, telegram_id: int) -> tuple[int, int]:
    """Delete all stored messages and per-project sessions for ``telegram_id``,
    and clear their current_project pointer while preserving their users row."""
    async with conn.execute("DELETE FROM messages WHERE telegram_id = ?", (telegram_id,)) as cur:
        deleted_messages = cur.rowcount if cur.rowcount >= 0 else 0
    async with conn.execute("DELETE FROM sessions WHERE telegram_id = ?", (telegram_id,)) as cur:
        deleted_sessions = cur.rowcount if cur.rowcount >= 0 else 0
    await conn.execute(
        "UPDATE users SET current_project = NULL WHERE telegram_id = ?", (telegram_id,)
    )
    await conn.commit()
    return deleted_messages, deleted_sessions
