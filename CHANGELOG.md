# Changelog

All notable changes to Gemini Hands are documented in this file. The project
follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/). Dates are
UTC.

## [v1.0] - 2026-12-08

First open-source release. Read **and write** tools over Streamable HTTP.

### Added

- **`search_text`** (read-only): literal substring search over text files
  under an allowed root; returns `path:line: snippet`, skips binary /
  sensitive / ignored directories, capped at 500 hits.
- **`batch_edit_files`** (write): JSON array of `{path, old_text, new_text}`
  single-occurrence replacements. Each edit requires `old_text` to occur
  exactly once in the target file, else that file's edit fails with no partial
  write. Every target file is backed up to
  `<root>/.gemini-hands-backups/<UTC timestamp>/` before writing; if the root
  is a git repo, a `git stash create` checkpoint hash is recorded (never
  applied).
- **`run_command`** (write): run one shell command with `cwd` inside an allowed
  root. Serialized by a global single-command lock; timeout clamped to
  `[1, 300]` seconds (kills the whole process group on expiry); output capped
  at ~16 KB.
- **`GEMINI_HANDS_ALLOWED_HOSTS`** env var: comma-separated exact public
  hostnames added to the server's DNS-rebinding and origin allow-lists, so a
  public tunnel URL works as the MCP endpoint.
- **`.env.example`** documenting `GEMINI_HANDS_ALLOWED_ROOTS` and
  `GEMINI_HANDS_ALLOWED_HOSTS`.

### Changed

- Server now exposes **5 tools** (was 2 read-only).
- `run_server.sh` and `run_server_win.ps1` read the tunnel hostname from the
  environment instead of a hardcoded value; both pass through
  `GEMINI_HANDS_ALLOWED_ROOTS` and `GEMINI_HANDS_ALLOWED_HOSTS`.
- `requirements.txt` pins `mcp>=2,<3`.

### Security

- Write tools inherit the same deny-by-default rails as the read tools:
  allowed-roots only, sensitive-file blocking (`.env*`, `*.pem`, `*.key`,
  `*secret*`, `*credentials*`), backups + git checkpoint before writes,
  run-command lock / timeout / output cap, and a JSONL audit log.

## [mcp 2.x port] - 2026-12-08

Migration from the mcp 1.x SDK to mcp 2.x.

### Changed

- `FastMCP` renamed to `MCPServer` (`from mcp.server.mcpserver import
  MCPServer`).
- `host` / `port` / `streamable_http_path` moved from the constructor into
  `run(transport="streamable-http", ...)`.
- Tool annotation wire keys updated: `readOnlyHint` → `read_only_hint`,
  `destructiveHint` → `destructive_hint` (both spellings accepted by the
  installed mcp 2.3.0 / mcp-types 2.3.0).
- `requirements.txt` pins `mcp>=2,<3`; the venv is rebuilt as `venv2`.

## [smoke] - 2026-12-08

The original read-only smoke build.

### Added

- **`list_tree`** (read-only): directory tree under an allowed root; ignores
  `.git`, `node_modules`, `.venv`, `__pycache__`; caps depth and entry count.
- **`read_file`** (read-only): line-range text read; caps at 400 lines and
  ~32 KB with a truncation marker.
- **`GEMINI_HANDS_ALLOWED_ROOTS`** env var: comma-separated absolute allowed
  roots; default is the bundled `sample_project`.
- **Sensitive-file blocking** for `.env*`, `*.pem`, `*.key`, `*secret*`,
  `*credentials*`.
- **JSONL audit log** to `logs/audit.jsonl`.
- **`scripts/smoke_test.py`** read-only smoke test -> `smoke_results.txt`.
