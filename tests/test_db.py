import asyncio
import sqlite3
from collections.abc import AsyncIterator

import aiosqlite
import pytest

from core import db


@pytest.fixture
async def conn() -> AsyncIterator[aiosqlite.Connection]:
    async with aiosqlite.connect(":memory:") as conn:
        await db.init_db(conn)
        yield conn


@pytest.mark.asyncio
async def test_new_user_is_pending(conn: aiosqlite.Connection) -> None:
    user = await db.upsert_pending_user(conn, 123, "alice", is_admin=False)
    assert user.status == "pending"
    assert user.is_admin is False


@pytest.mark.asyncio
async def test_admin_is_auto_allowed(conn: aiosqlite.Connection) -> None:
    user = await db.upsert_pending_user(conn, 999, "root", is_admin=True)
    assert user.status == "allowed"
    assert user.is_admin is True


@pytest.mark.asyncio
async def test_resending_start_does_not_reset_status(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=False)
    await db.set_user_status(conn, 123, "denied")

    user = await db.upsert_pending_user(conn, 123, "alice", is_admin=False)

    assert user.status == "denied"


@pytest.mark.asyncio
async def test_promoting_existing_pending_user_to_admin(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=False)

    user = await db.upsert_pending_user(conn, 123, "alice", is_admin=True)

    assert user.status == "allowed"
    assert user.is_admin is True


@pytest.mark.asyncio
async def test_promoting_existing_denied_user_to_admin(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=False)
    await db.set_user_status(conn, 123, "denied")

    user = await db.upsert_pending_user(conn, 123, "alice", is_admin=True)

    assert user.status == "allowed"
    assert user.is_admin is True


@pytest.mark.asyncio
async def test_already_admin_resending_start_is_a_noop(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)

    user = await db.upsert_pending_user(conn, 123, "alice", is_admin=True)

    assert user.status == "allowed"
    assert user.is_admin is True


@pytest.mark.asyncio
async def test_status_transitions(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=False)

    await db.set_user_status(conn, 123, "allowed")
    user = await db.get_user(conn, 123)
    assert user is not None
    assert user.status == "allowed"

    await db.set_user_status(conn, 123, "denied")
    user = await db.get_user(conn, 123)
    assert user is not None
    assert user.status == "denied"


@pytest.mark.asyncio
async def test_list_users_filters_by_status(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 1, "a", is_admin=False)
    await db.upsert_pending_user(conn, 2, "b", is_admin=False)
    await db.set_user_status(conn, 2, "allowed")

    pending = await db.list_users(conn, status="pending")
    allowed = await db.list_users(conn, status="allowed")

    assert [u.telegram_id for u in pending] == [1]
    assert [u.telegram_id for u in allowed] == [2]


@pytest.mark.asyncio
async def test_get_user_missing_returns_none(conn: aiosqlite.Connection) -> None:
    assert await db.get_user(conn, 404) is None


@pytest.mark.asyncio
async def test_ensure_session_creates_once(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)

    first = await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)
    second = await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)

    assert first == second
    assert first.claude_session_id is None
    assert first.project == db.PERSONAL_PROJECT


@pytest.mark.asyncio
async def test_set_claude_session_id_persists(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)
    await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)

    await db.set_claude_session_id(conn, 123, db.PERSONAL_PROJECT, "abc-session")

    session = await db.get_session(conn, 123, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.claude_session_id == "abc-session"


@pytest.mark.asyncio
async def test_reset_session_clears_id_keeps_project(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)
    await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)
    await db.set_claude_session_id(conn, 123, db.PERSONAL_PROJECT, "abc-session")

    await db.reset_session(conn, 123, db.PERSONAL_PROJECT)

    session = await db.get_session(conn, 123, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.claude_session_id is None
    assert session.project == db.PERSONAL_PROJECT


@pytest.mark.asyncio
async def test_different_projects_have_independent_sessions(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)
    await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)
    await db.ensure_session(conn, 123, "work")

    await db.set_claude_session_id(conn, 123, db.PERSONAL_PROJECT, "personal-session")
    await db.set_claude_session_id(conn, 123, "work", "work-session")

    personal = await db.get_session(conn, 123, db.PERSONAL_PROJECT)
    work = await db.get_session(conn, 123, "work")
    assert personal is not None and personal.claude_session_id == "personal-session"
    assert work is not None and work.claude_session_id == "work-session"


@pytest.mark.asyncio
async def test_set_current_project(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)

    await db.set_current_project(conn, 123, "work")

    user = await db.get_user(conn, 123)
    assert user is not None
    assert user.current_project == "work"


@pytest.mark.asyncio
async def test_new_session_defaults_to_all_tools_and_auto_mode(
    conn: aiosqlite.Connection,
) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)

    session = await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)

    assert session.tools == ("Read", "Write", "Edit")
    assert session.edit_mode == "auto"


@pytest.mark.asyncio
async def test_set_session_tools(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)
    await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)

    await db.set_session_tools(conn, 123, db.PERSONAL_PROJECT, ["Read"])

    session = await db.get_session(conn, 123, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.tools == ("Read",)


@pytest.mark.asyncio
async def test_set_session_edit_mode(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)
    await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)

    await db.set_session_edit_mode(conn, 123, db.PERSONAL_PROJECT, "manual")

    session = await db.get_session(conn, 123, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.edit_mode == "manual"


@pytest.mark.asyncio
async def test_tools_and_edit_mode_independent_per_project(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)
    await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)
    await db.ensure_session(conn, 123, "work")

    await db.set_session_tools(conn, 123, "work", ["Read", "Edit"])
    await db.set_session_edit_mode(conn, 123, "work", "manual")

    personal = await db.get_session(conn, 123, db.PERSONAL_PROJECT)
    work = await db.get_session(conn, 123, "work")
    assert personal is not None
    assert personal.tools == ("Read", "Write", "Edit")
    assert personal.edit_mode == "auto"
    assert work is not None
    assert work.tools == ("Read", "Edit")
    assert work.edit_mode == "manual"


@pytest.mark.asyncio
async def test_migration_adds_missing_columns_to_pre_v3_db(conn: aiosqlite.Connection) -> None:
    """Simulates a real v2-era DB (has current_project + the
    (telegram_id, project) sessions PK, but not tools/edit_mode) upgrading
    in place — this is exactly the scenario that bit the live claudebot.sqlite3
    file locally."""
    await conn.execute("DROP TABLE sessions")
    await conn.execute(
        "CREATE TABLE sessions ("
        "telegram_id INTEGER NOT NULL, project TEXT NOT NULL, "
        "claude_session_id TEXT, updated_at TEXT NOT NULL, "
        "PRIMARY KEY (telegram_id, project))"
    )
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)
    await conn.execute(
        "INSERT INTO sessions (telegram_id, project, claude_session_id, updated_at) "
        "VALUES (123, 'personal', NULL, '2026-01-01')"
    )
    await conn.commit()

    await db.init_db(conn)  # re-run migration against the "old" table

    session = await db.get_session(conn, 123, db.PERSONAL_PROJECT)
    assert session is not None
    assert session.tools == ("Read", "Write", "Edit")
    assert session.edit_mode == "auto"


@pytest.mark.asyncio
async def test_add_message_and_multiple_roles(conn: aiosqlite.Connection) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)

    await db.add_message(conn, 123, "user", "hello")
    await db.add_message(conn, 123, "assistant", "hi there")

    async with conn.execute(
        "SELECT role, text FROM messages WHERE telegram_id = ? ORDER BY id", (123,)
    ) as cursor:
        rows = await cursor.fetchall()

    assert [tuple(row) for row in rows] == [("user", "hello"), ("assistant", "hi there")]


@pytest.mark.asyncio
async def test_wipe_user_data_deletes_messages_sessions_and_clears_project(
    conn: aiosqlite.Connection,
) -> None:
    await db.upsert_pending_user(conn, 123, "alice", is_admin=False)
    await db.set_user_status(conn, 123, "allowed")
    await db.set_current_project(conn, 123, "work")
    await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)
    await db.ensure_session(conn, 123, "work")
    await db.add_message(conn, 123, "user", "secret")
    await db.add_message(conn, 123, "assistant", "reply")

    # Another user whose data must be untouched.
    await db.upsert_pending_user(conn, 456, "bob", is_admin=False)
    await db.ensure_session(conn, 456, db.PERSONAL_PROJECT)
    await db.add_message(conn, 456, "user", "keep me")

    deleted_msgs, deleted_sessions = await db.wipe_user_data(conn, 123)

    assert deleted_msgs == 2
    assert deleted_sessions == 2
    user = await db.get_user(conn, 123)
    assert user is not None
    assert user.status == "allowed"
    assert user.current_project is None
    assert await db.get_session(conn, 123, db.PERSONAL_PROJECT) is None
    assert await db.get_session(conn, 123, "work") is None

    # Bob's data remains intact.
    assert await db.get_session(conn, 456, db.PERSONAL_PROJECT) is not None
    async with conn.execute("SELECT text FROM messages WHERE telegram_id = ?", (456,)) as cur:
        assert [row[0] for row in await cur.fetchall()] == ["keep me"]


@pytest.mark.asyncio
async def test_set_user_status_returns_rowcount_bool(conn: aiosqlite.Connection) -> None:
    assert await db.set_user_status(conn, 99999, "allowed") is False
    await db.upsert_pending_user(conn, 123, "alice", is_admin=False)
    assert await db.set_user_status(conn, 123, "allowed") is True


@pytest.mark.asyncio
async def test_concurrent_upserts_and_ensure_session_do_not_collide(
    conn: aiosqlite.Connection,
) -> None:
    users = await asyncio.gather(
        *(db.upsert_pending_user(conn, 123, "alice", is_admin=False) for _ in range(5))
    )
    assert all(u.telegram_id == 123 for u in users)

    sessions = await asyncio.gather(
        *(db.ensure_session(conn, 123, db.PERSONAL_PROJECT) for _ in range(5))
    )
    assert all(s.project == db.PERSONAL_PROJECT for s in sessions)


@pytest.mark.asyncio
async def test_migrated_edit_mode_enforces_check_and_user_syncs_fields(
    conn: aiosqlite.Connection,
) -> None:
    await conn.execute("DROP TABLE sessions")
    await conn.execute(
        "CREATE TABLE sessions ("
        "telegram_id INTEGER NOT NULL, project TEXT NOT NULL, "
        "claude_session_id TEXT, updated_at TEXT NOT NULL, "
        "PRIMARY KEY (telegram_id, project))"
    )
    await db.init_db(conn)
    await db.upsert_pending_user(conn, 123, "alice", is_admin=True)
    await db.ensure_session(conn, 123, db.PERSONAL_PROJECT)

    with pytest.raises(sqlite3.IntegrityError):
        await conn.execute("UPDATE sessions SET edit_mode = 'invalid' WHERE telegram_id = 123")

    demoted = await db.upsert_pending_user(conn, 123, "alice_renamed", is_admin=False)
    assert demoted.username == "alice_renamed"
    assert demoted.is_admin is False
