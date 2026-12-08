import os
from pathlib import Path

import pytest

from core.config import (
    PROJECT_ROOT,
    ConfigError,
    _parse_admin_ids,
    load_config,
    parse_projects,
    validate_claude_cli,
)


@pytest.fixture(autouse=True)
def _no_real_dotenv(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """These tests assert on missing/present env vars directly; a real .env
    file on the developer's machine (e.g. one they created for local runs)
    must never backfill what a test just deleted. Point ENV_PATH at an
    empty tmp_path instead of the real project .env."""
    monkeypatch.setattr("core.config.ENV_PATH", tmp_path / ".env")


def test_missing_bot_token_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.setenv("ADMIN_IDS", "1")
    with pytest.raises(ConfigError, match="BOT_TOKEN"):
        load_config()


def test_missing_admin_ids_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    with pytest.raises(ConfigError, match="ADMIN_IDS"):
        load_config()


def test_non_integer_admin_id_raises() -> None:
    with pytest.raises(ConfigError, match="not an integer"):
        _parse_admin_ids("123, abc")


@pytest.mark.parametrize("raw", ["0", "-5", "--5", "²"])
def test_non_positive_or_malformed_admin_id_raises(raw: str) -> None:
    with pytest.raises(ConfigError):
        _parse_admin_ids(raw)


def test_parses_multiple_admin_ids() -> None:
    assert _parse_admin_ids("111, 222,333") == frozenset({111, 222, 333})


def test_load_config_success(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.setenv("ADMIN_IDS", "111")
    monkeypatch.setenv("WORKDIR_ROOT", str(tmp_path) + "/workdir")
    monkeypatch.setenv("DB_PATH", str(tmp_path) + "/db.sqlite3")

    config = load_config()

    assert config.bot_token == "123:abc"
    assert config.is_admin(111)
    assert not config.is_admin(222)


def test_dotenv_does_not_mutate_os_environ_and_real_env_wins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.delenv("BOT_TOKEN", raising=False)
    monkeypatch.delenv("ADMIN_IDS", raising=False)
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"BOT_TOKEN=from-dotenv\nADMIN_IDS=111\nWORKDIR_ROOT={tmp_path}/wd\nDB_PATH={tmp_path}/db.sqlite3\n"
    )
    monkeypatch.setattr("core.config.ENV_PATH", env_file)

    config = load_config()
    assert config.bot_token == "from-dotenv"
    assert "BOT_TOKEN" not in os.environ
    assert "ADMIN_IDS" not in os.environ

    monkeypatch.setenv("BOT_TOKEN", "from-os-env")
    config2 = load_config()
    assert config2.bot_token == "from-os-env"


def test_dotenv_reload_picks_up_modified_and_deleted_keys(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from dotenv import set_key, unset_key

    for key in ("BOT_TOKEN", "ADMIN_IDS", "WORKDIR_ROOT", "DB_PATH", "PROJECTS"):
        monkeypatch.delenv(key, raising=False)

    wd1 = tmp_path / "wd1"
    wd2 = tmp_path / "wd2"
    proj1 = tmp_path / "proj1"
    proj1.mkdir()
    env_file = tmp_path / ".env"
    env_file.write_text(
        f"BOT_TOKEN=123:tok\nADMIN_IDS=111\nWORKDIR_ROOT={wd1}\n"
        f"DB_PATH={tmp_path}/db.sqlite3\nPROJECTS=p1:{proj1}\n"
    )
    monkeypatch.setattr("core.config.ENV_PATH", env_file)

    first = load_config()
    assert first.workdir_root == wd1.resolve()
    assert first.projects == {"p1": proj1.resolve()}

    set_key(env_file, "WORKDIR_ROOT", str(wd2))
    unset_key(env_file, "PROJECTS")

    second = load_config()
    assert second.workdir_root == wd2.resolve()
    assert second.projects == {}


def test_parse_projects_validation(tmp_path: Path) -> None:
    proj = tmp_path / "proj"
    proj.mkdir()
    assert parse_projects(f"work:{proj}") == {"work": proj.resolve()}

    for bad in (
        "missing_colon",
        "bad name:/tmp",
        f"personal:{proj}",
        "empty_path:",
        f"missing:{tmp_path / 'does_not_exist'}",
        f"dup:{proj},dup:{proj}",
    ):
        with pytest.raises(ConfigError):
            parse_projects(bad)


def test_relative_and_empty_paths_resolve_against_project_root(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("BOT_TOKEN", "123:abc")
    monkeypatch.setenv("ADMIN_IDS", "111")
    monkeypatch.setenv("WORKDIR_ROOT", "")
    monkeypatch.setenv("DB_PATH", "")
    monkeypatch.chdir(tmp_path)

    # Point PROJECT_ROOT at tmp_path so we don't touch the real repo's workdir/DB.
    monkeypatch.setattr("core.config.PROJECT_ROOT", tmp_path)
    cfg = load_config()

    assert cfg.workdir_root == (tmp_path / "workdir").resolve()
    assert cfg.db_path == (tmp_path / "claudebot.sqlite3").resolve()
    assert PROJECT_ROOT.is_dir()


def test_validate_claude_cli_checks_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("core.config.shutil.which", lambda name: None)
    with pytest.raises(ConfigError, match="claude CLI"):
        validate_claude_cli()

    monkeypatch.setattr("core.config.shutil.which", lambda name: "/usr/local/bin/claude")
    validate_claude_cli()
