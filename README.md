# Antigravity Relay

**Your Antigravity project doesn't have to stop when Antigravity's quota runs
out.** Antigravity Relay exposes your *local* Antigravity project through a
small [MCP](https://modelcontextprotocol.io) server, so **Gemini web (Chat /
Task) can take over the same project files** — read, search, edit, run
commands — and keep the work moving on Gemini's separate quota pool. When
your Antigravity quota refills, reopen the same project in Antigravity and
continue. Nothing moved, nothing to migrate.

> **中文简介**：Antigravity Relay 解决的是一个很具体的卡点——你在 Antigravity 里
> 做着项目，它的额度先烧完了。Relay 把你本地的 Antigravity 项目通过一个小 MCP
> 服务器（经 HTTPS 隧道）开放给 Gemini 网页版（Chat / Task），由 Gemini 接管同一
> 份项目文件继续推进：读、搜、改、跑命令，走的是 Gemini 自己的独立额度池。
> Antigravity 额度恢复后，打开同一个项目就能无缝接回去。安全上只放行白名单目录，
> 屏蔽 `.env*`/密钥等敏感文件，写前自动备份，全程审计日志。
> （实现说明：MCP 服务端组件内部代号 Gemini Hands。）

## Why Antigravity Relay?

Antigravity's quota and Gemini web's quota are **separate pools**. When the
Antigravity side is exhausted mid-task, the project on your disk is fine —
only the driver is gone. Relay swaps the driver, not the project:

- **Takeover, not migration.** Gemini works on the exact same local files
  your Antigravity session was editing. No export, no copy, no sync drift.
- **Full working surface.** Five tools — list, read, search, batch-edit
  (with pre-edit backups), and run commands — enough to genuinely continue
  a coding task, not just chat about it.
- **Hand-back is a non-event.** Because nothing left your machine, switching
  back to Antigravity is just… opening the project again.
- **No extra bill.** Relay runs on the subscriptions you already pay for —
  your Antigravity plan and your Gemini plan. No API keys, no per-token
  pay-as-you-go meter running while you wait out a quota reset.
- **Deliberately small.** One file of server code, a whitelist, sensitive-file
  blocking, and a JSONL audit log. Defaults to "deny".

## When Antigravity quota runs out, your options

| | Wait it out | Copy-paste into a web chat | Gemini API key (pay-as-you-go) | **Antigravity Relay** |
| :- | :- | :- | :- | :- |
| Project keeps moving | ❌ Stalled until reset | ⚠️ Only what you paste | ✅ | ✅ |
| Works on the real local files | — | ❌ Manual snippets | ✅ | ✅ Same files Antigravity was editing |
| Extra cost | $0 | $0 | Per-token API bill | **$0 — uses plans you already have** |
| Hand back to Antigravity | — | ⚠️ Re-merge by hand | ⚠️ Reopen & reconcile | ✅ Just reopen the project |
| Setup | — | None | API key + billing | One local server + a tunnel URL |

## How it works

```
  ┌──────────────┐   HTTPS    ┌───────────────┐   HTTP      ┌─────────────────────────────┐
  │  Gemini web  │──────────▶ │  HTTPS tunnel │───────────▶ │  Local MCP server           │
  │  (Chat/Task) │  /mcp      │  (cloudflared, │            │  (127.0.0.1:8765 /mcp)      │
  │              │            │   ssh, etc.)   │            │  reads/writes allowed roots │
  └──────────────┘            └───────────────┘            └─────────────────────────────┘
        │                                                          │
        │  Gemini calls tools over the public URL                   │   access only inside
        └───────────────────────────────────────────────────────────┘   GEMINI_HANDS_ALLOWED_ROOTS
```

1. The server listens on `127.0.0.1:8765` at `/mcp` (Streamable HTTP).
2. An HTTPS tunnel (e.g. `cloudflared tunnel --url http://127.0.0.1:8765`)
   publishes it at a public `https://<random>.trycloudflare.com` URL.
3. You add that URL (**with `/mcp` appended**) as a custom MCP app in Gemini
   Developer Mode.
4. Gemini discovers the five tools and can then drive your local project.

## Quick start

### Requirements

- **Python 3.10+** with `pip`.
- A way to expose a local port (see [Tunnel / mounting](#tunnel--mounting)).

### Windows

```
git clone <your-fork-or-repo-url>
cd antigravity-relay
py -m venv venv2
venv2\Scripts\pip install -r requirements.txt
venv2\Scripts\python scripts\run_server_win.ps1   # or run run_server_win.ps1 directly
```

The PowerShell script sets `GEMINI_HANDS_ALLOWED_ROOTS` to the bundled
`sample_project`, reads the public tunnel hostname from the `GEMINI_HANDS_ALLOWED_HOSTS`
environment variable, and starts the server on `127.0.0.1:8765/mcp`.

### Generic Python (Linux / macOS / Windows WSL)

```
git clone <your-fork-or-repo-url>
cd antigravity-relay
python3 -m venv venv2
venv2/bin/pip install -r requirements.txt
./scripts/run_server.sh
```

`run_server.sh` defaults `GEMINI_HANDS_ALLOWED_ROOTS` to `sample_project`,
passes `GEMINI_HANDS_ALLOWED_HOSTS` through from your environment, and starts
the server.

### Verify it works (smoke test)

With the server running, in a second terminal:

```
venv2/bin/python scripts/smoke_test.py        # read-only smoke
# or the full 5-tool suite (needs a throwaway copy; see the file header):
venv2/bin/python scripts/full_test.py
```

Results are written to `smoke_results.txt` / `full_test_results.txt`.

## Tunnel & mounting

`cloudflared` is **not** bundled; `scripts/run_tunnel.sh` only invokes it. Once
the binary is on `PATH`:

```
./scripts/run_tunnel.sh          # https://<random>.trycloudflare.com
```

Append `/mcp` to the printed URL to get the MCP endpoint.

> **Warning:** an HTTPS tunnel is **unauthenticated** in this no-auth mode. The
> tunnel-URL secrecy is the only barrier between the public internet and your
> machine. Use short-lived tunnels, and stop them when you are done. Do **not**
> leave a tunnel running unattended.

### Mounting in Gemini Developer Mode

1. Open **https://gemini.google.com/devmode** (Gemini Developer Mode).
2. Click **+ Create new** to make a custom Task / Gemini extension.
3. Paste the tunnel URL **with `/mcp` appended**
   (e.g. `https://<random>.trycloudflare.com/mcp`) as the MCP endpoint.
4. Connect — Gemini will discover and list the tools.

### Gemini Connected Apps

If your workflow uses Gemini *Connected Apps* (the app that mounts external
services), the same endpoint applies: create a custom app pointing at your
`.../mcp` URL.

**Step-by-step notes that apply to both Developer Mode and Connected Apps:**

- **No OAuth needed.** This is a personal, *no-auth* MCP server. When you add
  the custom endpoint, choose the "no authentication" option — do not configure
  OAuth credentials; there is none on the server side.
- **Risk checkbox.** Depending on the Gemini UI version, you may be asked to
  acknowledge that the tool can take actions / run commands (a "risk"
  acknowledgement). Accept it only because **you** understand and control what
  the server can reach (see [Security](#security)). The server itself still
  enforces allowed roots, sensitive-file blocking, backups, and a command lock.
- **Tools appear after discovery.** After you save and connect the custom app,
  the tools (`list_tree`, `read_file`, `search_text`, `batch_edit_files`,
  `run_command`) show up in the app's tool list **only after Gemini performs a
  discovery handshake**. If you don't see them immediately, reopen the app or
  refresh; give the discovery a moment to complete before assuming it failed.

**Test prompts:**

- **Chat:** "List the directory tree of the sample project."
- **Task:** "Read `src/main.py` and tell me whether it contains the marker
  string `GEMINI_HANDS_SMOKE_MARKER_20261208`."
- **Search:** "Search the sample project for `GEMINI_HANDS_SMOKE_MARKER`."

## The five tools

| Tool               | Kind       | What it does                                                                    |
|--------------------|------------|--------------------------------------------------------------------------------|
| `list_tree`        | read       | Directory tree under an allowed root; ignores `.git`, `node_modules`, `.venv`, `__pycache__`; caps depth and entry count. |
| `read_file`        | read       | Line-range text read; caps at 400 lines and ~32 KB with a truncation marker.   |
| `search_text`      | read       | Literal substring search over text files under an allowed root; returns `path:line: snippet`; skips binary, sensitive, and ignored dirs; capped. |
| `batch_edit_files` | write      | Apply a JSON array of `{path, old_text, new_text}` single-occurrence replacements; writes each file atomically; per-edit backups + git checkpoint before writes. |
| `run_command`      | write      | Run one shell command with `cwd` inside an allowed root; global single-command lock; timeout clamp `[1, 300]s` (kills the process group); output capped ~16 KB. |

## Safety model

The design defaults to **deny**:

- **Allowed roots only.** `GEMINI_HANDS_ALLOWED_ROOTS` is a comma-separated list
  of absolute paths. Any path that resolves outside an allowed root is rejected
  with a clear error. `run_command`'s `cwd` must also lie inside an allowed root.
- **Sensitive-file blocking.** Files matching `.env*`, `*.pem`, `*.key`, or
  containing `secret` / `credentials` are blocked from read, search, and edit.
- **Backups + git checkpoint before writes.** Every edited file is first copied
  to `<allowed_root>/.gemini-hands-backups/<UTC timestamp>/`; if the root is a
  git repo, a `git stash create` checkpoint hash is recorded (never applied).
- **run_command rails.** One command at a time (global lock), a hard timeout
  that kills the whole process group, and a ~16 KB output cap.
- **JSONL audit log.** Every tool call appends a JSON line to `logs/audit.jsonl`
  (`timestamp, tool, path, duration_ms, ok/error`), so you can see exactly what
  the server did.

## Security warnings

- **No-auth mode = tunnel-URL secrecy only.** There is no authentication on the
  server. Anyone who obtains the public URL can reach your local server and, via
  the allowed roots, read or edit the files you exposed. Use a short-lived
  tunnel, treat the URL as a secret, and tear it down when done.
- **Run only on your own machine.** Do not deploy this on a shared host or a
  server exposed to untrusted networks. It is a personal-development tool.
- **Read the code before running.** It is deliberately small (one file:
  `server/gemini_hands_mcp.py`). Skim it, understand the safety rails, and
  adjust the allowed roots before you point a tunnel at it.

## Known limitations

- **Custom-app URL cannot be edited in the Gemini UI.** Once a custom app is
  created with a given MCP endpoint, the URL field cannot be changed in place.
  If your tunnel URL changes, **recreate the app** with the new endpoint.
- **Named tunnel recommended.** A random `trycloudflare.com` URL changes every
  time you start a tunnel, forcing an app recreation each time. A *named*
  tunnel (persistent hostname) avoids that churn.
- **Personal / no-auth only for now.** There is no multi-user or OAuth story yet
  (see Roadmap).

## Roadmap

- **OAuth 2.1 PKCE + DCR** for real authentication instead of tunnel-URL secrecy.
- **Named-tunnel guide** with a persistent hostname so the app URL is stable.
- **Per-tool "Always allow" guidance** so you can trust Gemini to call
  `batch_edit_files` / `run_command` directly instead of re-confirming.

## Changelog

See [CHANGELOG.md](CHANGELOG.md). Highlights:

- **Smoke (read-only)** — `list_tree`, `read_file`, mcp SDK `<2`.
- **mcp 2.x port** — renamed `FastMCP` → `MCPServer`, moved host/port/path into
  `run(streamable-http)`, updated annotation keys.
- **v1.0 write tools** — added `search_text`, `batch_edit_files`, `run_command`
  plus the full safety model (backups, git checkpoint, command lock, audit log).

## Layout

```
antigravity-relay/
├── README.md
├── CHANGELOG.md
├── CONTRIBUTING.md
├── LICENSE
├── requirements.txt          # mcp>=2,<3
├── .env.example              # GEMINI_HANDS_ALLOWED_ROOTS / _HOSTS reference
├── server/
│   └── gemini_hands_mcp.py   # the whole MCP server (Streamable HTTP, 127.0.0.1:8765/mcp)
├── sample_project/           # default ALLOWED_ROOT + negative-test fixtures
│   ├── README.md
│   ├── .env                  # dummy secret — server must block it
│   └── src/
│       ├── main.py           # contains GEMINI_HANDS_SMOKE_MARKER_20261208
│       └── util.py
├── scripts/
│   ├── run_server.sh         # start server (ALLOWED_ROOTS / ALLOWED_HOSTS)
│   ├── run_server_win.ps1    # Windows start script
│   ├── run_tunnel.sh         # cloudflared quick tunnel -> /mcp
│   ├── smoke_test.py         # read-only smoke -> smoke_results.txt
│   └── full_test.py          # full 5-tool suite -> full_test_results.txt
├── logs/
│   └── audit.jsonl           # per-call audit trail (appended)
└── venv2/                    # local virtualenv (mcp 2.x SDK)
```

## License

MIT. See [LICENSE](LICENSE).
