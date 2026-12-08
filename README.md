# claudebot

![Python 3.14+](https://img.shields.io/badge/python-3.14%2B-3776AB?logo=python&logoColor=white)
![aiogram 3.30+](https://img.shields.io/badge/aiogram-3.30%2B-26A5E4?logo=telegram&logoColor=white)
![claude-agent-sdk](https://img.shields.io/badge/claude--agent--sdk-0.2.126%2B-D97757)
![ruff](https://img.shields.io/badge/linter-ruff-D7FF64?logo=ruff&logoColor=black)
![mypy strict](https://img.shields.io/badge/typecheck-mypy%20strict-blue)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Private 1:1 Telegram bot wrapping Claude Code (`claude-agent-sdk`) with admin-gated access, resumable per-project sessions, per-project tool & approval controls, and live-streamed replies.

## Features

- **Admin-gated 1:1 access:** Private chats only. New users run `/start` and wait while admins approve or deny via inline buttons (with a 300s notification cooldown) or commands.
- **Resumable per-project sessions:** Independent Claude Code conversation history per `(user, project)` stored in SQLite (WAL mode) — targeting either the user's personal sandbox (`<WORKDIR_ROOT>/<telegram_id>/`) or an admin-configured named project.
- **Per-project tool picker & approval modes:** Inline `/tools` checkboxes toggle `Read`, `Write`, `Edit`, and opt-in `Bash` (off by default); `/mode auto|manual` switches between immediate edits and interactive per-call **Allow / Deny** prompts (120s deny-by-default timeout).
- **Live streaming & rich output:** Streams replies via Telegram Bot API `sendRichMessageDraft` (throttled every ~1.2s with a 15s keepalive), finalized with `sendRichMessage` and automatic plain-text chunked fallback.
- **Changed-file delivery:** Appends relative changed paths (`Changed: ...`, up to 20 shown) and uploads confirmed modified files inside `cwd` as Telegram documents (up to 10 files per turn, 50 MiB max each).
- **Self-service data wipe & remote ops:** Users can erase their stored messages, sessions, and personal sandbox with `/wipe`; admins can update `WORKDIR_ROOT`/`PROJECTS` and restart the bot in place via `/set` and `/restart`.

## Prerequisites

- **Python 3.14+** and [uv](https://docs.astral.sh/uv/)
- **Claude Code CLI (`claude`)** installed on `PATH` and either already logged in or configured with `ANTHROPIC_API_KEY` (validated eagerly at startup by `validate_claude_cli()`)
- A Telegram bot token from [@BotFather](https://t.me/BotFather) and at least one numeric Telegram user ID for `ADMIN_IDS`

## Quick Start

### Install with an AI Agent

Paste this prompt into Claude Code, Cursor, Codex, or another coding agent:

```text
Install this project: https://github.com/abbaslv/claudebot

Clone the repository, install dependencies with `uv sync`, verify the `claude` CLI is installed and authenticated, copy `.env.example` to `.env`, ask me for my `BOT_TOKEN` and `ADMIN_IDS` (plus any optional `PROJECTS`), run `uv run pytest` to verify the setup, and start the bot with `uv run python main.py`.
```

### Manual Setup

1. Clone the repository:

   ```sh
   git clone https://github.com/abbaslv/claudebot.git && cd claudebot
   ```

2. Install dependencies:

   ```sh
   uv sync
   ```

3. Create `.env` from [`.env.example`](.env.example) and set `BOT_TOKEN` and `ADMIN_IDS`:

   ```sh
   cp .env.example .env
   ```

4. Ensure the `claude` CLI is authenticated on the host (or set `ANTHROPIC_API_KEY` in `.env` or your environment).

5. Start the bot:

   ```sh
   uv run python main.py
   ```

Missing or invalid required variables — or a missing `claude` binary on `PATH` — fail loudly at startup (see [`core/config.py`](core/config.py)).

## Configuration

| Variable | Required | Default | Remotely settable (`/set`) | Description |
| --- | --- | --- | --- | --- |
| `BOT_TOKEN` | Yes | — | No | Telegram bot token from `@BotFather`. |
| `ADMIN_IDS` | Yes | — | No | Comma-separated positive numeric Telegram user IDs allowed to approve/deny users and run admin commands. |
| `ANTHROPIC_API_KEY` | No | *(uses local `claude` CLI auth)* | No | Optional Anthropic API key forwarded to the Claude subprocess when not already set in the process environment. |
| `WORKDIR_ROOT` | No | `workdir` | Yes | Directory where per-user personal sandboxes (`<WORKDIR_ROOT>/<telegram_id>/`) are created. |
| `DB_PATH` | No | `claudebot.sqlite3` | No | SQLite database file path (runs in WAL mode with foreign keys enabled). |
| `PROJECTS` | No | *(empty)* | Yes | Comma-separated named project allowlist (`name:path,name2:path2`). Names allow `[A-Za-z0-9_-]+` (`personal` is reserved); every path must already exist and be a directory. |

`.env` in the repo root is read via `python-dotenv`'s `dotenv_values` without mutating `os.environ`, and real process environment variables take precedence over `.env`.

## Usage & Commands

New users send `/start` to submit an access request. Once an admin approves them, any plain-text message is sent to Claude Code in their active project (`personal` sandbox by default), streaming the reply live and attaching any confirmed changed files.

### User Commands

| Command | Description |
| --- | --- |
| `/start` | Request access (new users), check status, or view active project, tools, edit mode, and privacy notice (approved users). |
| `/help` | List available commands (also displays admin commands for admins). |
| `/new` | Reset the Claude session ID for the active project (files on disk remain untouched). |
| `/projects` | List `personal` and all configured named projects, marking the active project. |
| `/use <name>` | Switch the active project (`personal` or a configured project name). |
| `/tools` | Open an inline checkbox keyboard to toggle `Read`, `Write`, `Edit`, and `Bash` for the active project. |
| `/mode auto\|manual` | Set approval mode for the active project (`auto` default; `manual` prompts Allow/Deny per tool call with a 120s timeout). |
| `/wipe` | Permanently delete your stored chat history, Claude session IDs, and personal sandbox (inline confirmation; shared named projects are untouched). |

### Admin Commands

| Command | Description |
| --- | --- |
| `/users [pending\|allowed\|denied]` | List known users, optionally filtered by status. |
| `/allow <telegram_id>` | Approve a user and notify them. |
| `/revoke <telegram_id>` | Revoke an existing user's access (`denied`) and notify them. |
| `/deny <telegram_id>` | Deny a user's access request and notify them. |
| `/set <key> <value>` | Validate and write `WORKDIR_ROOT` or `PROJECTS` to `.env`, then restart in place. Run `/set PROJECTS` with no value to clear named projects. |
| `/restart` | Gracefully stop polling, acknowledge the current update offset, and re-exec the process in place (`os.execv`) to reload `.env`. |

### Tools, Approval Modes & File Delivery

- **Tools:** New `(user, project)` sessions default to `Read`, `Write`, `Edit`. `Bash` defaults **off** and must be opted into per `(user, project)` via `/tools`. Network tools (`WebFetch`, `WebSearch`) are hard-disabled via `disallowed_tools` and never offered.
- **Modes:** `auto` uses `acceptEdits` for path-based tools and automatically permits `Bash` only when `Bash` is enabled for that session. `manual` switches to `permission_mode="default"` and sends inline **Allow / Deny** buttons to Telegram for each tool call (denying automatically after 120s if unanswered).
- **Changed-file tracking:** Confirmed `Write`/`Edit` results (excluding denied or failed tool calls) are reported at the end of the reply. When `Bash` is enabled, a bounded mtime scan (up to 20,000 files, skipping `.git`, `.venv`, `node_modules`, caches, and symlinks) detects files created or modified by shell commands. Up to 10 confirmed files inside `cwd` (max 50 MiB each) are uploaded as Telegram documents.

## Architecture

```mermaid
flowchart LR
    TG["Telegram Private Chat"] --> MW["AccessMiddleware (bot/middlewares.py)"]
    MW --> Handlers["Command & Chat Handlers (bot/handlers/*)"]
    Handlers --> Approval["Approval Bridge (bot/approval.py)"]
    Handlers --> DB["SQLite Layer (core/db.py)"]
    Handlers --> Assistant["Claude Wrapper (core/assistant.py)"]
    Approval --> Assistant
    Assistant --> SDK["ClaudeSDKClient (claude CLI)"]
    SDK --> Target["Personal Sandbox or Named Project Dir"]
```

`core/` contains zero Telegram imports so configuration, SQLite persistence, and Claude SDK orchestration stay decoupled from the `aiogram` transport layer in `bot/`.

```text
.
├── main.py                  # Entry point
├── core/
│   ├── config.py            # Eager .env / env validation & PROJECTS parsing
│   ├── db.py                # Async SQLite (aiosqlite) schema, migrations, queries
│   └── assistant.py         # ClaudeSDKClient wrapper, CWD guard hook, file-change tracking
├── bot/
│   ├── app.py               # Bot/Dispatcher setup, command registration, os.execv restart
│   ├── middlewares.py       # Outer AccessMiddleware (private chat + allow-list gate)
│   ├── approval.py          # Manual-mode can_use_tool Telegram Allow/Deny bridge
│   ├── locks.py             # Per-user asyncio locks
│   ├── keyboards.py         # Admin approval inline keyboards
│   └── handlers/            # start, chat, projects, session, settings, wipe, admin, ops
├── tests/                   # pytest + pytest-asyncio unit test suite
└── scratch/                 # Manual live-CLI verification spikes
```

## Security & Privacy

- **Access control:** Outer `AccessMiddleware` drops non-private chats and blocks every update except `/start` for non-allowed users. Admin callbacks and commands re-check `from_user.id` against `ADMIN_IDS` server-side, and chat turns re-check user status after acquiring the per-user lock.
- **Filesystem confinement (`Read` / `Write` / `Edit`):** Enforced by a `PreToolUse` hook in [`core/assistant.py`](core/assistant.py), manual-mode path checks in [`bot/approval.py`](bot/approval.py), and upload path checks in [`bot/handlers/chat.py`](bot/handlers/chat.py), resolving symlinks and relative paths against `cwd`.
- **Bash risk:** Unlike path-based tools, shell commands cannot be reliably confined to `cwd` — any enabled `Bash` command runs with the host user's permissions. `Bash` is **off by default** and displays a warning in `/tools`. In `auto` mode, enabled `Bash` commands execute without extra prompting; use `/mode manual` for per-command Allow/Deny confirmation, and only approve trusted users.
- **Secret & host config isolation:** `.env` values are loaded without mutating `os.environ`, `BOT_TOKEN` and `ADMIN_IDS` are scrubbed from Claude subprocesses, and Claude runs with `setting_sources=[]` and `strict_mcp_config=True` so host `~/.claude/settings.json`, `CLAUDE.md`, hooks, and MCP configs do not leak into bot sessions. `BOT_TOKEN` and `ADMIN_IDS` cannot be changed via `/set`.
- **Privacy & audit logging:** `/start` notifies users that messages are forwarded to Anthropic's Claude API. Info-level audit logs record metadata and truncated 40-character previews rather than full prompt or reply bodies. Users can remove their stored messages, sessions, and personal sandbox anytime via `/wipe`.

## Development & Testing

Run the test suite, linter, formatter check, and strict typechecker:

```sh
uv run pytest
uv run ruff check .
uv run ruff format --check .
uv run mypy .
```

To clear local cache and build directories:

```sh
./clean.sh
```

`scratch/spike_*.py` contains standalone scripts that exercise the real `claude` CLI directly (for example `PYTHONPATH=. uv run python scratch/spike_phase1.py`). They are excluded from `pytest` and intended for manual verification after SDK or CLI upgrades.

## Operational Notes & Limitations

- **Private 1:1 chats & plain text only:** Group/channel messages and non-text inputs are ignored or rejected.
- **Single-process SQLite concurrency:** Per-user locks serialize a user's own turns, `/new`, `/tools`, and `/wipe`, but two different allowed users targeting the same named project can edit files concurrently.
- **In-place restart assumptions:** `/restart` and `/set` use `os.execv` to replace the current process under the same PID. If you run the bot under a process supervisor or wrapper script, verify it handles in-place `execv` cleanly.

## License

Released under the [MIT License](LICENSE).
