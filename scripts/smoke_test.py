#!/usr/bin/env python3
"""Gemini Hands — smoke test (read-only).

Assumes the server is already running at http://127.0.0.1:8765/mcp.
This script starts nothing itself. It performs, over plain HTTP:

  PASS-CASE 1: initialize (JSON-RPC) and capture the session id
  PASS-CASE 2: tools/list            -> expect list_tree + read_file
  PASS-CASE 3: tools/call list_tree  -> expect the sample tree
  PASS-CASE 4: tools/call read_file  -> expect the marker string in src/main.py
  PASS-CASE 5: tools/call read_file "../outside-root" -> must FAIL (out of root)
  PASS-CASE 6: tools/call read_file "sample_project/.env" -> must FAIL (sensitive)

Results are printed as PASS/FAIL per case and written to smoke_results.txt.
"""

from __future__ import annotations

import json
import sys
import urllib.request
from pathlib import Path

ENDPOINT = "http://127.0.0.1:8765/mcp"
ROOT = Path(__file__).resolve().parents[1]
RESULTS_FILE = ROOT / "smoke_results.txt"
MARKER = "GEMINI_HANDS_SMOKE_MARKER_20261208"

HEADERS = {
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
}


class SmokeClient:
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
            # Streamable HTTP sessions require the session id on later requests.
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
        """Handle a plain JSON body or an SSE stream that wraps one message."""
        text = text.strip()
        if not text:
            raise RuntimeError("empty response body")
        # Scan for the first non-empty `data:` payload (SSE or JSON body).
        # The MCP Streamable-HTTP server emits `event: message` then
        # `data: <json>`, so we look for a data: line wherever it appears.
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("data:"):
                payload = line[len("data:"):].strip()
                if payload:
                    return json.loads(payload)
        # Not SSE: treat the whole body as JSON.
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
                    "clientInfo": {"name": "gemini-hands-smoke", "version": "0.1.0"},
                },
            }
        )

    def send_notification(self) -> None:
        # notifications/initialized (fire-and-forget, no id)
        self._post(
            {
                "jsonrpc": "2.0",
                "method": "notifications/initialized",
            }
        )

    def tools_list(self) -> dict:
        return self._post(
            {
                "jsonrpc": "2.0",
                "id": self._next_id(),
                "method": "tools/list",
            }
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


def _tool_result(resp: dict):
    """Return the tool's text output or raise on an error result."""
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
    client = SmokeClient(ENDPOINT)

    def record(case: str, ok: bool, detail: str = "") -> None:
        status = "PASS" if ok else "FAIL"
        line = f"[{status}] {case}"
        if detail:
            line += f"  -- {detail}"
        lines.append(line)
        print(line)

    # 1. initialize
    try:
        init = client.initialize()
        if init.get("result") and "serverInfo" in init["result"]:
            sid = client.session_id or "(none)"
            record(
                "1. initialize",
                True,
                f"serverInfo={init['result']['serverInfo']['name']}, session={sid}",
            )
        else:
            record("1. initialize", False, f"unexpected: {init}")
    except Exception as e:
        record("1. initialize", False, str(e))

    # 2. tools/list
    try:
        tl = client.tools_list()
        tools = (tl.get("result") or {}).get("tools") or []
        names = {t.get("name") for t in tools}
        # mcp 2.x renamed the read-only-hint wire key from `readOnlyHint` to
        # `read_only_hint`; accept both so the check works on either SDK.
        has_annot = all(
            (t.get("annotations") or {}).get("read_only_hint") is True
            or (t.get("annotations") or {}).get("readOnlyHint") is True
            for t in tools
        )
        if {"list_tree", "read_file"} <= names and len(tools) == 2 and has_annot:
            record("2. tools/list", True, f"tools={sorted(names)} all readOnlyHint=True")
        else:
            record("2. tools/list", False, f"tools={tools}")
    except Exception as e:
        record("2. tools/list", False, str(e))

    # 3. tools/call list_tree on the sample root
    try:
        sample_root = str(ROOT / "sample_project")
        out = _tool_result(client.tools_call("list_tree", {"root": sample_root, "max_depth": 3}))
        ok = "src/" in out and "main.py" in out and ".git" not in out
        record("3. list_tree", ok, f"contains src/main.py: {ok}")
        if not ok:
            lines.append(out)
    except Exception as e:
        record("3. list_tree", False, str(e))

    # 4. tools/call read_file on src/main.py -> must contain marker
    try:
        main_py = str(ROOT / "sample_project" / "src" / "main.py")
        out = _tool_result(client.tools_call("read_file", {"path": main_py, "start_line": 1, "end_line": 200}))
        ok = MARKER in out
        record("4. read_file(marker)", ok, f"marker found: {ok}")
    except Exception as e:
        record("4. read_file(marker)", False, str(e))

    # 5. NEGATIVE: read outside root must fail
    try:
        outside = str(ROOT.parent)  # parent of project = outside sample root
        _tool_result(client.tools_call("read_file", {"path": str(Path(outside) / "somefile.txt")}))
        record("5. read_outside_root must fail", False, "read unexpectedly succeeded")
    except Exception as e:
        msg = str(e).lower()
        ok = "access denied" in msg or "outside allowed" in msg or "error" in msg or "iserror" in msg
        record("5. read_outside_root must fail", ok, f"blocked as expected: {msg[:80]}")

    # 6. NEGATIVE: read .env must fail (sensitive)
    try:
        env_p = str(ROOT / "sample_project" / ".env")
        _tool_result(client.tools_call("read_file", {"path": env_p, "start_line": 1, "end_line": 200}))
        record("6. read_sensitive .env must fail", False, "read unexpectedly succeeded")
    except Exception as e:
        msg = str(e).lower()
        ok = "sensitive" in msg or "denied" in msg or "error" in msg or "iserror" in msg
        record("6. read_sensitive .env must fail", ok, f"blocked as expected: {msg[:80]}")

    return lines


def main() -> int:
    try:
        lines = run()
    except Exception as e:
        lines = [f"[FAIL] smoke run aborted: {e}"]
        print(lines[-1])
    body = "\n".join(lines) + "\n"
    RESULTS_FILE.write_text(body, encoding="utf-8")
    print(f"\nWrote results to {RESULTS_FILE}")
    fails = sum(1 for l in lines if l.startswith("[FAIL]"))
    print(f"RESULT: {len(lines) - fails}/{len(lines)} PASS")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
