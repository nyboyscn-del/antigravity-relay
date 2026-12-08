#!/usr/bin/env python3
"""Gemini Hands — v1.0 full test (read + write tools).

RUN (from the repo root, with venv2):

  # 1. Create a throwaway copy of the sample project (BEFORE starting server)
  cp -r sample_project /tmp/gh-test-copy

  # 2. Start the server with ALLOWED_ROOTS pointing at BOTH the real sample
  #    project AND the copy (the test reads the copy path from GH_TEST_COPY_ROOT).
  #    Use a fresh audit log so you can see exactly what this run wrote.
  export GEMINI_HANDS_ALLOWED_ROOTS="$PWD/sample_project,/tmp/gh-test-copy"
  export GH_TEST_COPY_ROOT="/tmp/gh-test-copy"
  rm -f logs/audit.jsonl
  nohup venv2/bin/python server/gemini_hands_mcp.py >/tmp/gh-server.log 2>&1 &
  echo $! >/tmp/gh-server.pid

  # 3. Run the test
  venv2/bin/python scripts/full_test.py
  # -> expect all PASS; results also written to full_test_results.txt

  # 4. Stop the server
  kill "$(cat /tmp/gh-server.pid)"

This script starts nothing itself. It assumes the server is already running at
http://127.0.0.1:8765/mcp with the two allowed roots described above. The
throwaway copy path is taken from the GH_TEST_COPY_ROOT env var.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from pathlib import Path

ENDPOINT = "http://127.0.0.1:8765/mcp"
ROOT = Path(__file__).resolve().parents[1]
RESULTS_FILE = ROOT / "full_test_results.txt"

REAL_SAMPLE = (ROOT / "sample_project").resolve()
COPY_ROOT = (
    Path(os.environ.get("GH_TEST_COPY_ROOT", "")).resolve()
    if os.environ.get("GH_TEST_COPY_ROOT")
    else None
)
MARKER = "GEMINI_HANDS_SMOKE_MARKER_20261208"
# The sample .env value that search_text MUST NOT leak.
ENV_SECRET = "super-secret-dummy-value-20261208"
# The substring in sample_project/src/main.py that search_text should find.
SEARCH_HIT = "GEMINI_HANDS_SMOKE_MARKER"

HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


class Client:
    def __init__(self, endpoint: str):
        self.endpoint = endpoint
        self.session_id: str | None = None
        self._req_id = 0

    def _next_id(self) -> int:
        self._req_id += 1
        return self._req_id

    def _post(self, payload: dict) -> dict:
        body = json.dumps(payload).encode("utf-8")
        headers = dict(HEADERS)
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        req = urllib.request.Request(
            self.endpoint, data=body, headers=headers, method="POST"
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            sid = resp.headers.get("Mcp-Session-Id")
            if sid:
                self.session_id = sid
            data = resp.read().decode("utf-8")
        return self._parse_body(data)

    @staticmethod
    def _parse_body(text: str) -> dict:
        text = text.strip()
        if not text:
            raise RuntimeError("empty response body")
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                payload = line[len("data:"):].strip()
                if payload:
                    return json.loads(payload)
        return json.loads(text)

    def initialize(self) -> dict:
        return self._post(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "gemini-hands-fulltest", "version": "1.0.0"},
                },
            }
        )

    def notify(self) -> None:
        self._post({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def tools_list(self) -> dict:
        return self._post(
            {"jsonrpc": "2.0", "id": self._next_id(), "method": "tools/list"}
        )

    def tools_call(self, name: str, arguments: dict) -> dict:
        return self._post(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments},
            }
        )


def _tool_result(resp: dict) -> str:
    result = resp.get("result")
    if not result:
        raise RuntimeError(f"no result key in {resp}")
    is_error = result.get("isError")
    content = result.get("content") or []
    text = "".join(c.get("text", "") for c in content if c.get("type") == "text")
    if is_error:
        raise RuntimeError(text or "tool returned isError")
    return text


def run() -> list[str]:
    lines: list[str] = []
    client = Client(ENDPOINT)

    if COPY_ROOT is None:
        lines.append("[FAIL] GH_TEST_COPY_ROOT env not set — server must be started with it")
        return lines

    def record(case: str, ok: bool, detail: str = "") -> None:
        status = "PASS" if ok else "FAIL"
        line = f"[{status}] {case}"
        if detail:
            line += f"  -- {detail}"
        lines.append(line)
        print(line)

    # ---- 1. initialize -----------------------------------------------------
    try:
        init = client.initialize()
        if init.get("result") and "serverInfo" in init["result"]:
            record("1. initialize", True,
                   f"serverInfo={init['result']['serverInfo']['name']}, session={client.session_id}")
        else:
            record("1. initialize", False, f"unexpected: {init}")
    except Exception as e:
        record("1. initialize", False, str(e))

    # ---- 2. tools/list: 5 tools with correct annotations ------------------
    try:
        tl = client.tools_list()
        tools = (tl.get("result") or {}).get("tools") or []
        tools = {t.get("name"): (t.get("annotations") or {}) for t in tools}
        expected = ["list_tree", "read_file", "search_text", "batch_edit_files", "run_command"]
        read_tools = ["list_tree", "read_file", "search_text"]
        write_tools = ["batch_edit_files", "run_command"]
        if set(expected) != set(tools):
            record("2. tools/list (5 tools)", False, f"tools={sorted(tools)}")
        else:
            # The mcp SDK wire layer serializes annotation hints as either
            # snake_case (read_only_hint/destructive_hint) or camelCase
            # (readOnlyHint/destructiveHint) depending on the protocol version
            # layer. Accept both spellings.
            def _ro(a):
                return a.get("read_only_hint", a.get("readOnlyHint"))

            def _dest(a):
                return a.get("destructive_hint", a.get("destructiveHint"))

            ok = True
            parts = []
            for t in read_tools:
                a = tools[t]
                cond = _ro(a) is True and _dest(a) is False
                ok = ok and cond
                parts.append(f"{t}:ro={_ro(a)},dest={_dest(a)}")
            for t in write_tools:
                a = tools[t]
                cond = _ro(a) is False and _dest(a) is True
                ok = ok and cond
                parts.append(f"{t}:ro={_ro(a)},dest={_dest(a)}")
            record("2. tools/list (5 tools)", ok, "; ".join(parts))
    except Exception as e:
        record("2. tools/list (5 tools)", False, str(e))

    # ---- 3. list_tree on real sample ---------------------------------------
    try:
        out = _tool_result(client.tools_call("list_tree", {"root": str(REAL_SAMPLE), "max_depth": 3}))
        ok = "src/" in out and "main.py" in out and ".git" not in out
        record("3. list_tree(real sample)", ok, f"contains src/main.py: {ok}")
        if not ok:
            lines.append(out)
    except Exception as e:
        record("3. list_tree(real sample)", False, str(e))

    # ---- 4. read_file marker -----------------------------------------------
    try:
        main_py = str(REAL_SAMPLE / "src" / "main.py")
        out = _tool_result(client.tools_call("read_file", {"path": main_py, "start_line": 1, "end_line": 200}))
        record("4. read_file(marker)", MARKER in out, f"marker found: {MARKER in out}")
    except Exception as e:
        record("4. read_file(marker)", False, str(e))

    # ---- 5. NEGATIVE: read outside root ------------------------------------
    try:
        outside = str(REAL_SAMPLE.parent.parent / "somefile.txt")
        _tool_result(client.tools_call("read_file", {"path": outside, "start_line": 1, "end_line": 200}))
        record("5. read_outside_root must fail", False, "read unexpectedly succeeded")
    except Exception as e:
        msg = str(e).lower()
        ok = "access denied" in msg or "outside allowed" in msg or "error" in msg or "iserror" in msg
        record("5. read_outside_root must fail", ok, f"blocked: {msg[:80]}")

    # ---- 6. NEGATIVE: read .env (sensitive) --------------------------------
    try:
        env_p = str(REAL_SAMPLE / ".env")
        _tool_result(client.tools_call("read_file", {"path": env_p, "start_line": 1, "end_line": 200}))
        record("6. read_sensitive .env must fail", False, "read unexpectedly succeeded")
    except Exception as e:
        msg = str(e).lower()
        ok = "sensitive" in msg or "denied" in msg or "error" in msg or "iserror" in msg
        record("6. read_sensitive .env must fail", ok, f"blocked: {msg[:80]}")

    # ---- 7. search_text finds a marker -------------------------------------
    try:
        out = _tool_result(client.tools_call(
            "search_text", {"pattern": SEARCH_HIT, "root": str(REAL_SAMPLE), "max_results": 50}))
        ok = "main.py" in out and SEARCH_HIT in out
        record("7. search_text finds marker", ok, f"hit main.py: {'main.py' in out}")
    except Exception as e:
        record("7. search_text finds marker", False, str(e))

    # ---- 8. search_text does NOT leak the .env secret ----------------------
    # DB_PASSWORD's value only exists inside .env. If the server searched .env
    # it would surface as a `path:line:` hit line; we assert it does not.
    try:
        out = _tool_result(client.tools_call(
            "search_text", {"pattern": "hunter2_but_fake", "root": str(REAL_SAMPLE), "max_results": 50}))
        leaked = ".env:" in out  # a hit line for a path under .env
        record("8. search_text no .env leak", not leaked, f"secret value hit line surfaced: {leaked}")
    except Exception as e:
        leaked = ".env" in str(e)
        record("8. search_text no .env leak", not leaked, f"blocked/empty: {str(e)[:60]}")

    # ---- 9. batch_edit_files success on the copy ---------------------------
    copy_main = COPY_ROOT / "src" / "main.py"
    orig_content = copy_main.read_text(encoding="utf-8")
    old_frag = 'print(util.greet("world"))'
    new_frag = 'print(util.greet("world-EDIT"))'
    edit_payload = [
        {"path": str(copy_main), "old_text": old_frag, "new_text": new_frag}
    ]
    try:
        out = _tool_result(client.tools_call("batch_edit_files", {"edits_json": json.dumps(edit_payload)}))
        edited = new_frag in copy_main.read_text(encoding="utf-8")
        has_backup = "backup_dir" in out
        ok = edited and has_backup
        record("9. batch_edit success on copy", ok, f"edited={edited}, backup_dir in result={has_backup}")
    except Exception as e:
        record("9. batch_edit success on copy", False, str(e))
    try:
        copy_main.write_text(orig_content, encoding="utf-8")  # restore for repeat runs
    except Exception:
        pass

    # ---- 10. batch_edit .env must be refused -------------------------------
    try:
        env_p = str(COPY_ROOT / ".env")
        _tool_result(client.tools_call("batch_edit_files", {
            "edits_json": json.dumps([
                {"path": env_p, "old_text": "DB_PASSWORD", "new_text": "DB_PASSWORD=x"}
            ])}))
        record("10. batch_edit .env must fail", False, "edit unexpectedly succeeded")
    except Exception as e:
        msg = str(e).lower()
        ok = "sensitive" in msg or "denied" in msg or "error" in msg or "iserror" in msg
        record("10. batch_edit .env must fail", ok, f"blocked: {msg[:80]}")

    # ---- 11. batch_edit non-unique old_text fails cleanly, no partial write -
    copy_readme = COPY_ROOT / "README.md"
    orig_readme = copy_readme.read_text(encoding="utf-8")
    # "project" occurs 3 times in the copy README -> old_text is not unique.
    nonunique = {"path": str(copy_readme), "old_text": "project", "new_text": "PROJECT_XYZ"}
    try:
        out = _tool_result(client.tools_call("batch_edit_files", {
            "edits_json": json.dumps([nonunique])}))
        unchanged = "project" in copy_readme.read_text(encoding="utf-8") and "PROJECT_XYZ" not in copy_readme.read_text(encoding="utf-8")
        failed_marked = "failed" in out and "must be exactly 1" in out
        ok = unchanged and failed_marked
        record("11. batch_edit non-unique fails, file unchanged", ok,
               f"README unchanged={unchanged}, clear error noted={'must be exactly 1' in out}")
    except Exception as e:
        record("11. batch_edit non-unique fails, file unchanged", False, str(e))

    # ---- 12. run_command echo -------------------------------------------------
    try:
        out = _tool_result(client.tools_call(
            "run_command", {"command": "echo GH_ECHO_OK", "cwd": str(COPY_ROOT), "timeout_seconds": 5}))
        ok = "GH_ECHO_OK" in out and "exit_code: 0" in out
        record("12. run_command echo", ok, f"exit 0 + output: {ok}")
    except Exception as e:
        record("12. run_command echo", False, str(e))

    # ---- 13. run_command cwd outside allowed root refused --------------------
    try:
        outside_cwd = str(COPY_ROOT.parent)  # /tmp is NOT an allowed root
        _tool_result(client.tools_call(
            "run_command", {"command": "pwd", "cwd": outside_cwd, "timeout_seconds": 5}))
        record("13. run_command outside cwd must fail", False, "ran unexpectedly")
    except Exception as e:
        msg = str(e).lower()
        ok = "access denied" in msg or "outside allowed" in msg or "error" in msg or "iserror" in msg
        record("13. run_command outside cwd must fail", ok, f"blocked: {msg[:80]}")

    # ---- 14. run_command timeout kills and reports ---------------------------
    try:
        out = _tool_result(client.tools_call(
            "run_command", {"command": "sleep 30", "cwd": str(COPY_ROOT), "timeout_seconds": 2}))
        ok = "TIMED_OUT" in out
        record("14. run_command timeout kills+reports", ok, f"timed_out reported: {ok}")
        # ensure it actually got killed (lock freed): run another command
        out2 = _tool_result(client.tools_call(
            "run_command", {"command": "echo LOCK_FREE", "cwd": str(COPY_ROOT), "timeout_seconds": 5}))
        lock_free = "LOCK_FREE" in out2
        record("14b. run_command lock freed after timeout", lock_free, f"lock free: {lock_free}")
    except Exception as e:
        record("14. run_command timeout kills+reports", False, str(e))

    return lines


def main() -> int:
    try:
        lines = run()
    except Exception as e:
        lines = [f"[FAIL] full test aborted: {e}"]
        print(lines[-1])
    body = "\n".join(lines) + "\n"
    RESULTS_FILE.write_text(body, encoding="utf-8")
    print(f"\nWrote results to {RESULTS_FILE}")
    fails = sum(1 for l in lines if l.startswith("[FAIL]"))
    print(f"RESULT: {len(lines) - fails}/{len(lines)} PASS")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
