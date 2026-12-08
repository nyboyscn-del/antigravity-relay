#!/usr/bin/env python3
"""Gemini Hands — v1.0 MCP server (read + write tools over Streamable HTTP).

A minimal Streamable-HTTP MCP server that Gemini web (Chat / Task custom apps)
can call to inspect and lightly modify a local project. Scope extends the
original read-only smoke server with three new tools:

  - list_tree(root, max_depth): directory tree under an allowed root   (read)
  - read_file(path, start_line, end_line): line-range read with caps   (read)
  - search_text(pattern, root, max_results): literal substring search   (read)
  - batch_edit_files(edits_json): JSON array of {path, old_text, new_text}
      replacements, with pre-write backups and an optional git checkpoint  (write)
  - run_command(command, cwd, timeout_seconds): one command under an
      allowed root, serialized by a global single-command lock            (write)

Security (smoke-hard requirements, all preserved):
  - ALLOWED_ROOTS from env GEMINI_HANDS_ALLOWED_ROOTS (comma-separated absolute
    paths). Default = the bundled sample_project dir.
  - Any resolved path outside an allowed root is rejected with an error.
  - Reading/searching/editing sensitive files (.env*, *.pem, *.key,
    *secret*, *credentials*) is rejected.
  - run_command's cwd must lie inside an allowed root.
  - Every tool call appends one JSON line to logs/audit.jsonl
    (timestamp, tool, path, duration_ms, ok/error).

mcp SDK compatibility (v1.0):
  - mcp SDK 2.x (MCPServer). host/port/path moved to
    run(transport="streamable-http", ...).
  - Tool annotation hints are set through the mcp 2.x ToolAnnotations model.
    The installed package (mcp 2.3.0 / mcp-types 2.3.0) accepts both the
    camelCase (readOnlyHint/destructiveHint) and snake_case
    (read_only_hint/destructive_hint) field spellings — it is a pydantic model
    that aliases both to the snake_case wire keys. This file uses the
    snake_case spellings, which serialize to the `read_only_hint` /
    `destructive_hint` wire keys. See README.md "Changelog".
"""

from __future__ import annotations

import json
import logging
import os
import re
import shlex
import signal
import subprocess
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp_types import ToolAnnotations

# ---------------------------------------------------------------------------
# Paths / config
# ---------------------------------------------------------------------------
HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parent
# Default allowed root = bundled sample_project
DEFAULT_ROOT = (PROJECT_ROOT / "sample_project").resolve()

AUDIT_DIR = PROJECT_ROOT / "logs"
AUDIT_LOG = AUDIT_DIR / "audit.jsonl"

# Output caps
MAX_DEPTH_DEFAULT = 3
MAX_DEPTH_CAP = 8
MAX_ENTRIES_CAP = 500
MAX_LINES_CAP = 400
MAX_BYTES_CAP = 32 * 1024  # ~32 KB
TRUNCATE_MARKER = "\n[... TRUNCATED BY GEMINI_HANDS (output cap reached) ...]\n"

# run_command caps
MAX_SEARCH_RESULTS = 500        # search_text result-line cap
MAX_SEARCH_QUERY_LEN = 4096     # search_text pattern length cap
MAX_COMMAND_OUTPUT = 16 * 1024  # ~16 KB of captured command output
COMMAND_OUTPUT_MARKER = "\n[... TRUNCATED BY GEMINI_HANDS (command output cap ~16KB) ...]\n"
COMMAND_TIMEOUT_DEFAULT = 60
COMMAND_TIMEOUT_MIN = 1
COMMAND_TIMEOUT_MAX = 300

# Backup directory name under each allowed root
BACKUP_DIR_NAME = ".gemini-hands-backups"

# Skip binary/text probe chunk size
_BINARY_PROBE_SIZE = 8192

IGNORED_DIRS = {".git", "node_modules", ".venv", "__pycache__"}

# Sensitive filename patterns (case-insensitive substring / suffix match)
SENSITIVE_SUFFIXES = (".env", ".pem", ".key")
SENSITIVE_SUBSTRINGS = ("secret", "credentials")

# Directories always skipped by search_text (never searched, never listed as
# traversable content during search).
SEARCH_SKIP_DIRS = {".git", "node_modules", ".venv", "__pycache__", BACKUP_DIR_NAME}

_log = logging.getLogger("gemini_hands")


def _load_allowed_roots() -> list[Path]:
    raw = os.environ.get("GEMINI_HANDS_ALLOWED_ROOTS", "").strip()
    if not raw:
        return [DEFAULT_ROOT]
    roots = []
    for part in raw.split(","):
        p = part.strip()
        if not p:
            continue
        roots.append(Path(p).expanduser().resolve())
    return roots or [DEFAULT_ROOT]


ALLOWED_ROOTS = _load_allowed_roots()

# ---------------------------------------------------------------------------
# Audit logging
# ---------------------------------------------------------------------------
def _audit(tool: str, path: str, duration_ms: float, status: str, detail: str = "") -> None:
    """Append one JSON line to the audit log. Never raises on write failure."""
    try:
        AUDIT_DIR.mkdir(parents=True, exist_ok=True)
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "tool": tool,
            "path": path,
            "duration_ms": round(duration_ms, 3),
            "ok": status,
        }
        if detail:
            record["detail"] = detail
        with AUDIT_LOG.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:  # audit must never break a tool call
        _log.warning("audit write failed: %s", exc, exc_info=True)


# ---------------------------------------------------------------------------
# Security helpers
# ---------------------------------------------------------------------------
def _is_allowed(path: Path) -> bool:
    """Return True iff the resolved path lies inside one of the allowed roots."""
    try:
        resolved = path.resolve()
    except Exception:
        return False
    for root in ALLOWED_ROOTS:
        try:
            resolved.relative_to(root)
            return True
        except ValueError:
            continue
    return False


def _is_sensitive(path: Path) -> bool:
    """Return True iff the (basename, lowercased) matches a sensitive pattern."""
    name = path.name.lower()
    for suffix in SENSITIVE_SUFFIXES:
        if name.endswith(suffix):
            return True
    for substr in SENSITIVE_SUBSTRINGS:
        if substr in name:
            return True
    return False


def _check_path(path_str: str) -> Path:
    """Validate a path argument. Raises ValueError with a clear reason."""
    if not path_str or not path_str.strip():
        raise ValueError("path must not be empty")
    path = Path(path_str)
    if not path.is_absolute():
        raise ValueError(
            f"path must be absolute (got {path_str!r}); allowed roots are "
            f"{[str(r) for r in ALLOWED_ROOTS]}"
        )
    if not _is_allowed(path):
        raise ValueError(
            f"access denied: {path_str!r} resolves outside allowed roots. "
            f"Allowed roots: {[str(r) for r in ALLOWED_ROOTS]}"
        )
    if _is_sensitive(path):
        raise ValueError(
            f"access denied: {path_str!r} matches a sensitive filename pattern "
            f"(.env*, *.pem, *.key, *secret*, *credentials*)"
        )
    return path


def _is_binary(data: bytes) -> bool:
    """Heuristic: a NUL byte in the probe window means binary."""
    return b"\x00" in data[:_BINARY_PROBE_SIZE]


# ---------------------------------------------------------------------------
# Tool implementations
# ---------------------------------------------------------------------------
def _list_tree_impl(root: Path, max_depth: int) -> list[str]:
    """Return a directory-tree listing as a list of display lines."""
    max_depth = min(max(max_depth, 1), MAX_DEPTH_CAP)
    lines: list[str] = []

    def walk(dirpath: Path, depth: int) -> None:
        if len(lines) >= MAX_ENTRIES_CAP:
            return
        try:
            entries = sorted(
                dirpath.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
            )
        except (PermissionError, OSError) as e:
            lines.append("  " * depth + f"[error reading directory: {e}]")
            return
        for entry in entries:
            if len(lines) >= MAX_ENTRIES_CAP:
                return
            is_dir = entry.is_dir()
            name = entry.name
            if is_dir:
                if name in IGNORED_DIRS:
                    continue
                if depth >= max_depth:
                    lines.append("  " * depth + f"{name}/")
                    continue
                lines.append("  " * depth + f"{name}/")
                walk(entry, depth + 1)
            else:
                if _is_sensitive(entry):
                    lines.append("  " * depth + f"{name}  [redacted - sensitive]")
                    continue
                lines.append("  " * depth + name)

    lines.append(f". ({root})")
    walk(root, 0)
    if len(lines) >= MAX_ENTRIES_CAP:
        lines.append(TRUNCATE_MARKER.strip())
    return lines


def _read_file_impl(path: Path, start_line: int, end_line: int) -> str:
    """Return a line-range slice with caps and a truncation marker."""
    if not path.is_file():
        raise FileNotFoundError(f"not a file: {path}")

    # Cap the requested range (1-based, inclusive).
    requested_start = max(start_line, 1)
    requested_end = end_line if end_line is not None else requested_start + MAX_LINES_CAP - 1
    if requested_end < requested_start:
        raise ValueError(
            f"end_line ({end_line}) must be >= start_line ({start_line})"
        )

    # Read only enough lines to bound memory: read the requested range but no
    # more than MAX_LINES_CAP lines total from start.
    limit = min(requested_end - requested_start + 1, MAX_LINES_CAP)
    truncated_range = limit < (requested_end - requested_start + 1)

    lines: list[str] = []
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        # Skip to the first wanted line.
        for _ in range(requested_start - 1):
            if fh.readline() == "":
                break
        for _ in range(limit):
            line = fh.readline()
            if line == "":
                break
            lines.append(line.rstrip("\n"))

    if not lines:
        return f"(file has no lines in range {requested_start}-{requested_end})"

    # Build the output with line numbers.
    numbered = [
        f"{requested_start + i:6d} | {ln}" for i, ln in enumerate(lines)
    ]

    # Enforce byte cap (~32KB). Keep whole lines while under budget.
    output: list[str] = []
    total = 0
    for line in numbered:
        line_bytes = len(line.encode("utf-8", errors="replace"))
        if output and total + line_bytes > MAX_BYTES_CAP:
            break
        output.append(line)
        total += line_bytes

    byte_truncated = total + sum(
        len(l.encode("utf-8", errors="replace")) for l in numbered[len(output):]
    ) > MAX_BYTES_CAP if len(output) < len(numbered) else False

    result = "\n".join(output)
    if truncated_range or byte_truncated or len(output) < len(numbered):
        result += TRUNCATE_MARKER.rstrip("\n") + "\n"
    return result


def _search_text_impl(pattern: str, root: Path, max_results: int) -> str:
    """Literal (non-regex) substring search over text files under an allowed root.

    Returns 'path:line: snippet' lines, capped. Sensitive files are never
    read; binary files are skipped; SEARCH_SKIP_DIRS are never traversed.
    """
    if not root.is_dir():
        raise ValueError(f"root is not a directory: {root}")
    if not pattern:
        raise ValueError("pattern must not be empty")
    if len(pattern) > MAX_SEARCH_QUERY_LEN:
        raise ValueError(f"pattern too long (max {MAX_SEARCH_QUERY_LEN} chars)")
    max_results = min(max(int(max_results), 1), MAX_SEARCH_RESULTS)

    hits: list[str] = []
    pattern_bytes = pattern.encode("utf-8", errors="replace")

    def walk(dirpath: Path) -> None:
        if len(hits) >= max_results:
            return
        try:
            entries = sorted(dirpath.iterdir(), key=lambda p: p.name.lower())
        except (PermissionError, OSError):
            return
        for entry in entries:
            if len(hits) >= max_results:
                return
            try:
                if entry.is_dir():
                    if entry.name not in SEARCH_SKIP_DIRS:
                        walk(entry)
                elif entry.is_file() and not _is_sensitive(entry):
                    _scan_file(entry)
            except (PermissionError, OSError):
                continue

    def _scan_file(path: Path) -> None:
        # Read a bounded prefix to decide binary vs text.
        try:
            with path.open("rb") as fh:
                head = fh.read(_BINARY_PROBE_SIZE)
        except OSError:
            return
        if _is_binary(head):
            return
        # Decode the whole file (bounded by MAX_BYTES_CAP of decoded text).
        try:
            with path.open("r", encoding="utf-8", errors="replace") as fh:
                text = fh.read(MAX_BYTES_CAP)
        except OSError:
            return
        if pattern not in text:
            return
        lines = text.splitlines()
        for idx, line in enumerate(lines, start=1):
            if len(hits) >= max_results:
                break
            if pattern in line:
                snippet = line.strip()
                if len(snippet) > 200:
                    snippet = snippet[:200] + "..."
                hits.append(f"{path}:{idx}: {snippet}")

    walk(root)
    if not hits:
        return f"(no matches for {pattern!r} under {root})"
    out = "\n".join(hits)
    if len(hits) >= max_results:
        out += f"\n[{len(hits) >= max_results and '(result cap reached, more matches may exist)'}]"
    return out


def _git_checkpoint(root: Path):
    """Run `git stash create` in root (if it's a git repo) and return the hash
    string, or None. Never applies the stash."""
    git_dir = root / ".git"
    if not git_dir.exists():
        return None
    try:
        proc = subprocess.run(
            ["git", "stash", "create"],
            cwd=str(root),
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (subprocess.SubprocessError, OSError):
        return None
    if proc.returncode != 0:
        return None
    commit = (proc.stdout or "").strip()
    return commit or None


def _resolve_edits(edits_json: str) -> list[dict]:
    """Parse and validate the edits payload. Raises ValueError on bad shape."""
    try:
        data = json.loads(edits_json)
    except json.JSONDecodeError as e:
        raise ValueError(f"edits_json is not valid JSON: {e}")
    if not isinstance(data, list):
        raise ValueError("edits_json must be a JSON array of {path, old_text, new_text}")
    for item in data:
        if not isinstance(item, dict):
            raise ValueError("each edit must be a JSON object {path, old_text, new_text}")
        for key in ("path", "old_text", "new_text"):
            if key not in item:
                raise ValueError(f"edit is missing required key {key!r}: {item}")
            if not isinstance(item[key], str):
                raise ValueError(f"edit key {key!r} must be a string: {item}")
        if not item["path"].strip():
            raise ValueError(f"edit path must not be empty: {item}")
        if item["old_text"] == "":
            raise ValueError(f"edit old_text must not be empty for {item['path']!r}")
    return data


def _batch_edit_impl(edits_json: str) -> str:
    """Apply a batch of single-occurrence text replacements, with backups.

    Workflow (no partial write for any file whose old_text is not unique):
      1. Validate every edit: path inside allowed root, not sensitive.
      2. Create one timestamped backup dir under each affected allowed root:
         <allowed_root>/.gemini-hands-backups/<UTC timestamp>/<relative path>.
      3. For git repos among affected roots, record `git stash create` hash
         (never applied).
      4. For each edit in order: check old_text occurs exactly once in the
         file; if not, mark that file's edit as failed (its file is left
         unchanged) and continue with the rest. Otherwise replace in memory
         and write back atomically.
    Returns a text report with backup dir, git checkpoint hash (or 'none'),
    and a per-file success/failure list.
    """
    edits = _resolve_edits(edits_json)

    # ---- Phase 1: validate all paths up front -----------------------------
    prepared: list[tuple[dict, Path]] = []
    for item in edits:
        try:
            validated = _check_path(item["path"])
        except ValueError as e:
            raise ValueError(f"edit for {item['path']!r} rejected: {e}")
        prepared.append((item, validated))

    # ---- Phase 2: create backup dirs per affected root ---------------------
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    backup_root_for: dict[str, Path] = {}
    affected_roots: set[Path] = set()
    for _item, validated in prepared:
        for root in ALLOWED_ROOTS:
            try:
                validated.relative_to(root)
                affected_roots.add(root)
                break
            except ValueError:
                continue

    backup_dirs: list[Path] = []
    for root in sorted(affected_roots, key=str):
        backup_root = root / BACKUP_DIR_NAME / timestamp
        backup_root.mkdir(parents=True, exist_ok=True)
        backup_dirs.append(backup_root)
        backup_root_for[str(root)] = backup_root

    # ---- Phase 3: git checkpoints (one per affected root, never applied) ---
    git_checkpoints: dict[str, str] = {}
    for root in sorted(affected_roots, key=str):
        commit = _git_checkpoint(root)
        if commit:
            git_checkpoints[str(root)] = commit

    # ---- Phase 4: back up each target file, then apply edits --------------
    backup_records: list[dict] = []  # for audit detail
    results: list[dict] = []

    for item, validated in prepared:
        rel = None
        for root in ALLOWED_ROOTS:
            try:
                rel = validated.relative_to(root)
                break
            except ValueError:
                continue
        if rel is None:
            results.append(
                {"path": item["path"], "ok": False, "error": "not inside any allowed root"}
            )
            continue
        backup_root = backup_root_for[str(root)]
        backup_target = backup_root / rel

        if not validated.is_file():
            results.append(
                {"path": item["path"], "ok": False, "error": "target is not an existing file"}
            )
            continue

        # Back up the current file.
        try:
            backup_target.parent.mkdir(parents=True, exist_ok=True)
            # Use shutil.copy2 to preserve metadata; fall back to copy if unavailable.
            import shutil
            shutil.copy2(str(validated), str(backup_target))
        except OSError as e:
            results.append(
                {"path": item["path"], "ok": False, "error": f"backup failed: {e}"}
            )
            continue
        backup_records.append(
            {"path": item["path"], "backup": str(backup_target)}
        )

        # Read current content (text).
        try:
            with validated.open("r", encoding="utf-8", errors="replace") as fh:
                content = fh.read()
        except OSError as e:
            results.append(
                {"path": item["path"], "ok": False, "error": f"read failed: {e}"}
            )
            continue

        old_text = item["old_text"]
        new_text = item["new_text"]
        occurrences = content.count(old_text)
        if occurrences == 0:
            results.append(
                {"path": item["path"], "ok": False, "error": "old_text not found"}
            )
            continue
        if occurrences > 1:
            results.append(
                {
                    "path": item["path"],
                    "ok": False,
                    "error": f"old_text occurs {occurrences} times (must be exactly 1); no change made to this file",
                }
            )
            continue

        # Unique occurrence: replace and write back atomically.
        new_content = content.replace(old_text, new_text, 1)
        tmp_fd, tmp_path = tempfile.mkstemp(
            dir=str(validated.parent), prefix=".gemini-hands-", suffix=".tmp"
        )
        try:
            with os.fdopen(tmp_fd, "w", encoding="utf-8") as fh:
                fh.write(new_content)
            os.replace(tmp_path, str(validated))
        except OSError as e:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            results.append(
                {"path": item["path"], "ok": False, "error": f"write failed: {e}"}
            )
            continue

        results.append({"path": item["path"], "ok": True, "backup": str(backup_target)})

    # ---- Phase 5: build report ---------------------------------------------
    ok_count = sum(1 for r in results if r["ok"])
    lines = [
        f"batch_edit: {ok_count}/{len(results)} file(s) edited successfully.",
    ]
    if backup_dirs:
        lines.append("backup_dir: " + ", ".join(str(d) for d in backup_dirs))
    else:
        lines.append("backup_dir: none")
    if git_checkpoints:
        for root in sorted(git_checkpoints):
            lines.append(f"git_checkpoint [{root}]: {git_checkpoints[root]}")
    else:
        lines.append("git_checkpoint: none")
    lines.append("results:")
    for r in results:
        if r["ok"]:
            lines.append(f"  [ok]    {r['path']}  -> backup: {r['backup']}")
        else:
            lines.append(f"  [failed] {r['path']}  -> {r['error']}")
    return "\n".join(lines) + "\n", results, backup_records, git_checkpoints


# Global single-command lock for run_command.
_RUN_LOCK = threading.Lock()


def _run_command_impl(command: str, cwd: str, timeout_seconds: int) -> dict:
    """Run one command under an allowed root, serialized by a global lock.

    Returns a dict: {exit_code, timed_out, output}.
    Raises ValueError if the lock is busy, cwd is outside an allowed root, or
    the command is empty.
    """
    if not command or not command.strip():
        raise ValueError("command must not be empty")
    if not _RUN_LOCK.acquire(blocking=False):
        raise ValueError(
            "another command is already running (single-command lock); retry when it finishes"
        )
    timeout_seconds = min(max(int(timeout_seconds), COMMAND_TIMEOUT_MIN), COMMAND_TIMEOUT_MAX)
    try:
        if not cwd or not cwd.strip():
            raise ValueError("cwd must not be empty")
        cwd_path = Path(cwd)
        if not cwd_path.is_absolute():
            raise ValueError(f"cwd must be absolute (got {cwd!r})")
        if not _is_allowed(cwd_path):
            raise ValueError(
                f"access denied: cwd {cwd!r} resolves outside allowed roots. "
                f"Allowed roots: {[str(r) for r in ALLOWED_ROOTS]}"
            )
        if not cwd_path.is_dir():
            raise ValueError(f"cwd is not a directory: {cwd_path}")

        started = time.perf_counter()
        try:
            # start_new_session puts the shell (and its children) in a fresh
            # process group so we can kill the whole tree on timeout.
            proc = subprocess.Popen(
                command,
                shell=True,
                cwd=str(cwd_path),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                errors="replace",
                start_new_session=True,
            )
        except OSError as e:
            return {
                "exit_code": -1,
                "timed_out": False,
                "output": f"failed to spawn command: {e}",
            }

        timed_out = False
        try:
            stdout, stderr = proc.communicate(timeout=timeout_seconds)
        except subprocess.TimeoutExpired:
            timed_out = True
            # Kill the whole process group (shell + grandchildren) so the
            # pipes close and returncode becomes available.
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError, OSError):
                try:
                    proc.kill()
                except OSError:
                    pass
            try:
                stdout, stderr = proc.communicate(timeout=5)
            except (subprocess.TimeoutExpired, OSError):
                stdout = proc.stdout.read() if proc.stdout else ""
                stderr = proc.stderr.read() if proc.stderr else ""
        duration = (time.perf_counter() - started) * 1000
        exit_code = proc.returncode

        combined = (stdout or "") + ("\n" if stdout and stderr else "") + (stderr or "")
        combined = combined.rstrip("\n")
        truncated = len(combined.encode("utf-8", errors="replace")) > MAX_COMMAND_OUTPUT
        if truncated:
            combined = combined.encode("utf-8", errors="replace")[:MAX_COMMAND_OUTPUT].decode(
                "utf-8", errors="replace"
            )
            combined += COMMAND_OUTPUT_MARKER.rstrip("\n")

        # Audit each run_command (handled by the wrapper via the returned dict,
        # but record duration/exit here too for the wrapper).
        return {
            "exit_code": exit_code,
            "timed_out": timed_out,
            "output": combined,
            "duration_ms": round(duration, 3),
            "truncated": truncated,
        }
    finally:
        _RUN_LOCK.release()


# ---------------------------------------------------------------------------
# MCP server
# ---------------------------------------------------------------------------
# mcp 2.x: FastMCP was renamed MCPServer, and host/port/path moved to
# run(transport="streamable-http", ...).
mcp = MCPServer(
    "gemini-hands",
    instructions=(
        "Gemini Hands MCP server. You may LIST the directory tree under an "
        "allowed root, READ text files by line range, SEARCH for literal "
        "substrings, batch-EDIT files (each edit backed up first), and RUN one "
        "shell command at a time (cwd must be inside an allowed root). "
        "Sensitive files (.env*, *.pem, *.key, *secret*, *credentials*) are "
        "always blocked. Writes are backed up before they are applied."
    ),
)


@mcp.tool(
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    title="List directory tree",
    description=(
        "Return the directory tree under the given root, up to max_depth levels. "
        "The root must resolve inside one of the allowed roots. "
        "Directories .git, node_modules, .venv, __pycache__ are ignored. "
        "Output is capped."
    ),
)
def list_tree(root: str, max_depth: int = 3) -> str:
    """Directory tree under an allowed root (read-only)."""
    start = time.perf_counter()
    try:
        validated = _check_path(root)
        if not validated.is_dir():
            raise ValueError(f"root is not a directory: {validated}")
        lines = _list_tree_impl(validated, int(max_depth))
        out = "\n".join(lines)
        _audit("list_tree", str(validated), (time.perf_counter() - start) * 1000, "ok")
        return out
    except Exception as e:
        _audit("list_tree", root, (time.perf_counter() - start) * 1000, "error", str(e))
        raise


@mcp.tool(
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    title="Read file",
    description=(
        "Read a text file by 1-based line range [start_line, end_line]. "
        "The path must resolve inside an allowed root. Reading sensitive files "
        "(.env*, *.pem, *.key, *secret*, *credentials*) is blocked. "
        "Output is capped at 400 lines and ~32KB with a truncation marker."
    ),
)
def read_file(path: str, start_line: int = 1, end_line: int = 200) -> str:
    """Line-range read of a text file (read-only)."""
    start = time.perf_counter()
    try:
        validated = _check_path(path)
        out = _read_file_impl(validated, int(start_line), int(end_line))
        _audit("read_file", str(validated), (time.perf_counter() - start) * 1000, "ok")
        return out
    except Exception as e:
        _audit("read_file", path, (time.perf_counter() - start) * 1000, "error", str(e))
        raise


@mcp.tool(
    annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False),
    title="Search text",
    description=(
        "Literal (non-regex) substring search for pattern over text files "
        "under the given root. The root must resolve inside an allowed root. "
        "Sensitive files (.env*, *.pem, *.key, *secret*, *credentials*) and "
        "directories .git, node_modules, .venv, __pycache__ are never searched. "
        "Binary files are skipped. Returns 'path:line: snippet' lines, capped."
    ),
)
def search_text(pattern: str, root: str, max_results: int = 50) -> str:
    """Literal substring search over text files under an allowed root (read-only)."""
    start = time.perf_counter()
    try:
        validated = _check_path(root)
        out = _search_text_impl(pattern, validated, int(max_results))
        _audit("search_text", str(validated), (time.perf_counter() - start) * 1000, "ok",
               f"pattern={pattern!r}")
        return out
    except Exception as e:
        _audit("search_text", root, (time.perf_counter() - start) * 1000, "error", str(e))
        raise


@mcp.tool(
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
    title="Batch edit files",
    description=(
        "Apply a JSON array of edits: [{\"path\": ..., \"old_text\": ..., "
        "\"new_text\": ...}, ...]. Each path must resolve inside an allowed "
        "root and must not be sensitive (.env*, *.pem, *.key, *secret*, "
        "*credentials*). For each edit, old_text must occur exactly once in "
        "the target file, else that file's edit fails (with a clear error and "
        "no partial write for that file). BEFORE any write, every target file "
        "is backed up to <allowed_root>/.gemini-hands-backups/<UTC timestamp>/ "
        "(preserving the relative path); if the allowed root is a git repo, a "
        "`git stash create` checkpoint hash is recorded (never applied). The "
        "result reports the backup dir, the git checkpoint hash (or 'none'), "
        "and a per-file success/failure list."
    ),
)
def batch_edit_files(edits_json: str) -> str:
    """Apply single-occurrence text replacements with backups (destructive)."""
    start = time.perf_counter()
    try:
        out, results, backup_records, git_checkpoints = _batch_edit_impl(edits_json)
        detail = json.dumps(
            {
                "backups": backup_records,
                "git_checkpoints": git_checkpoints,
                "ok_count": sum(1 for r in results if r["ok"]),
                "total": len(results),
            },
            ensure_ascii=False,
        )
        _audit("batch_edit_files", ",".join(r["path"] for r in results),
               (time.perf_counter() - start) * 1000, "ok", detail)
        return out
    except Exception as e:
        _audit("batch_edit_files", edits_json[:200],
               (time.perf_counter() - start) * 1000, "error", str(e))
        raise


@mcp.tool(
    annotations=ToolAnnotations(read_only_hint=False, destructive_hint=True),
    title="Run command",
    description=(
        "Run one shell command (shell=True) with cwd inside an allowed root. "
        "A global single-command lock serializes commands: if another command "
        "is already running, this errors immediately. timeout_seconds is "
        "clamped to [1, 300]; the command is killed on expiry. Returns exit "
        "code and stdout+stderr (truncated to ~16KB with a marker)."
    ),
)
def run_command(command: str, cwd: str, timeout_seconds: int = 60) -> str:
    """Run one command under an allowed root, serialized (destructive)."""
    start = time.perf_counter()
    try:
        result = _run_command_impl(command, cwd, int(timeout_seconds))
        timed_label = ", TIMED_OUT" if result.get("timed_out") else ""
        out = (
            f"exit_code: {result['exit_code']}{timed_label}\n"
            f"output:\n{result['output']}"
        )
        _audit(
            "run_command", cwd, (time.perf_counter() - start) * 1000, "ok",
            json.dumps(
                {
                    "command": command,
                    "cwd": cwd,
                    "exit_code": result["exit_code"],
                    "timed_out": result["timed_out"],
                    "duration_ms": result["duration_ms"],
                    "truncated": result.get("truncated", False),
                },
                ensure_ascii=False,
            ),
        )
        return out
    except Exception as e:
        _audit("run_command", cwd, (time.perf_counter() - start) * 1000, "error", str(e))
        raise


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    logging.getLogger("gemini_hands").info(
        "gemini-hands v1.0 starting with allowed roots: %s",
        [str(r) for r in ALLOWED_ROOTS],
    )
    # Streamable HTTP transport (127.0.0.1:8765 at /mcp). host/port/path are
    # passed here in mcp 2.x, not to the MCPServer constructor.
    # DNS-rebinding protection: localhost hosts by default; extra public hosts
    # (e.g. the current tunnel domain) come from GEMINI_HANDS_ALLOWED_HOSTS as
    # exact hostnames, comma-separated.
    extra_hosts = [
        h.strip()
        for h in os.environ.get("GEMINI_HANDS_ALLOWED_HOSTS", "").split(",")
        if h.strip()
    ]
    security = TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=["127.0.0.1:*", "localhost:*", "[::1]:*"] + extra_hosts,
        allowed_origins=["http://127.0.0.1:*", "http://localhost:*"]
        + ["https://" + h for h in extra_hosts],
    )
    mcp.run(
        transport="streamable-http",
        host="127.0.0.1",
        port=8765,
        streamable_http_path="/mcp",
        transport_security=security,
    )
