"""Startup configuration, validated eagerly so missing env vars fail loudly."""

import os
import re
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import dotenv_values

# Resolved relative to this file, not the process cwd, so `/set` and
# `/restart` always find the same .env regardless of how/where the bot was
# launched (systemd WorkingDirectory, a plain shell, etc.).
PROJECT_ROOT = Path(__file__).resolve().parent.parent
ENV_PATH = PROJECT_ROOT / ".env"

# "personal" is the implicit per-user sandbox (workdir_root/<telegram_id>/)
# and is never a valid name for an admin-configured project.
RESERVED_PROJECT_NAME = "personal"
_PROJECT_NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# Keys `/set` is allowed to write. BOT_TOKEN/ADMIN_IDS are deliberately
# excluded — see PLAN.md v2 decision log (remote-editable secrets would let
# a compromised admin account rotate itself into permanent control).
SETTABLE_KEYS = frozenset({"WORKDIR_ROOT", "PROJECTS"})


class ConfigError(RuntimeError):
    """Raised when required configuration is missing or malformed."""


@dataclass(frozen=True)
class Config:
    bot_token: str
    admin_ids: frozenset[int]
    workdir_root: Path
    db_path: Path
    projects: dict[str, Path] = field(default_factory=dict)
    anthropic_api_key: str | None = None

    def is_admin(self, telegram_id: int) -> bool:
        return telegram_id in self.admin_ids


def _load_env_map() -> dict[str, str]:
    """Read ENV_PATH without mutating os.environ so .env secrets never leak into
    child processes and /restart reloads edited .env values. Real process env
    vars still take precedence over .env."""
    merged: dict[str, str] = {}
    if ENV_PATH.is_file():
        for key, value in dotenv_values(ENV_PATH).items():
            if value is not None:
                merged[key] = value
    merged.update(os.environ)
    return merged


def _require(env: Mapping[str, str], name: str) -> str:
    value = env.get(name)
    if not value:
        raise ConfigError(f"missing required environment variable: {name}")
    return value


def _resolve_path(raw: str) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = PROJECT_ROOT / path
    return path.resolve()


def validate_workdir_root(raw: str) -> Path:
    """Validate and ensure WORKDIR_ROOT exists and is a writable directory."""
    stripped = raw.strip()
    if not stripped:
        raise ConfigError("WORKDIR_ROOT must not be empty")
    path = _resolve_path(stripped)
    if path.exists() and not path.is_dir():
        raise ConfigError(f"WORKDIR_ROOT is not a directory: {path}")
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise ConfigError(f"cannot create WORKDIR_ROOT {path}: {exc}") from exc
    if not os.access(path, os.W_OK):
        raise ConfigError(f"WORKDIR_ROOT is not writable: {path}")
    return path


def _parse_admin_ids(raw: str) -> frozenset[int]:
    ids = set[int]()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            uid = int(part)
        except ValueError as exc:
            raise ConfigError(f"ADMIN_IDS entry is not an integer telegram id: {part!r}") from exc
        if uid <= 0:
            raise ConfigError(f"ADMIN_IDS entry must be a positive telegram id: {part!r}")
        ids.add(uid)
    if not ids:
        raise ConfigError("ADMIN_IDS must contain at least one telegram id")
    return frozenset(ids)


def parse_projects(raw: str) -> dict[str, Path]:
    """Parse PROJECTS="name:path,name2:path2". Every path must already exist
    and be a directory — a typo'd path fails at startup/`/set` time, not the
    first time a user tries to `/use` it."""
    projects: dict[str, Path] = {}
    for entry in raw.split(","):
        entry = entry.strip()
        if not entry:
            continue
        if ":" not in entry:
            raise ConfigError(f"PROJECTS entry missing ':' separator: {entry!r}")
        name, _, path_str = entry.partition(":")
        name = name.strip()
        if not _PROJECT_NAME_RE.match(name):
            raise ConfigError(
                f"PROJECTS name must be letters/digits/underscore/hyphen only: {name!r}"
            )
        if name == RESERVED_PROJECT_NAME:
            raise ConfigError(f"PROJECTS name {name!r} is reserved for the personal sandbox")
        if name in projects:
            raise ConfigError(f"duplicate PROJECTS name: {name!r}")
        raw_path = path_str.strip()
        if not raw_path:
            raise ConfigError(f"PROJECTS path for {name!r} is empty")
        path = _resolve_path(raw_path)
        if not path.is_dir():
            raise ConfigError(f"PROJECTS path for {name!r} is not a directory: {path}")
        projects[name] = path
    return projects


def load_config() -> Config:
    env = _load_env_map()

    bot_token = _require(env, "BOT_TOKEN")
    admin_ids = _parse_admin_ids(_require(env, "ADMIN_IDS"))

    workdir_root = _resolve_path((env.get("WORKDIR_ROOT") or "").strip() or "workdir")
    workdir_root.mkdir(parents=True, exist_ok=True)

    db_path = _resolve_path((env.get("DB_PATH") or "").strip() or "claudebot.sqlite3")
    db_path.parent.mkdir(parents=True, exist_ok=True)

    projects = parse_projects(env.get("PROJECTS", ""))
    anthropic_api_key = (env.get("ANTHROPIC_API_KEY") or "").strip() or None

    return Config(
        bot_token=bot_token,
        admin_ids=admin_ids,
        workdir_root=workdir_root,
        db_path=db_path,
        projects=projects,
        anthropic_api_key=anthropic_api_key,
    )


def validate_claude_cli() -> None:
    """Fail loudly at startup if the `claude` CLI binary is missing from PATH."""
    if shutil.which("claude") is None:
        raise ConfigError(
            "claude CLI not found on PATH — install Claude Code CLI before starting the bot"
        )
