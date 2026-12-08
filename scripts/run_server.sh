#!/usr/bin/env bash
# Gemini Hands — start the v1.0 MCP server (read + write tools).
#
# Sets ALLOWED_ROOTS to the bundled sample_project absolute path and, if a
# local venv exists, uses its interpreter. The server listens on
# 127.0.0.1:8765 at endpoint /mcp (Streamable HTTP).
set -u

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
SERVER="$PROJECT_DIR/server/gemini_hands_mcp.py"
SAMPLE_ROOT="$PROJECT_DIR/sample_project"

if [ ! -f "$SERVER" ]; then
    echo "ERROR: server not found: $SERVER" >&2
    exit 1
fi

# Prefer the v1.0 venv (mcp 2.x) if present, else fall back to the system
# python3 or warn.
if [ -x "$PROJECT_DIR/venv2/bin/python" ]; then
    PY="$PROJECT_DIR/venv2/bin/python"
elif [ -x "$PROJECT_DIR/venv/bin/python" ]; then
    echo "WARNING: only the old mcp<2 venv found at $PROJECT_DIR/venv." >&2
    echo "  v1.0 needs the mcp 2.x SDK; rebuild with:" >&2
    echo "  python3 -m venv $PROJECT_DIR/venv2" >&2
    echo "  $PROJECT_DIR/venv2/bin/pip install 'mcp>=2,<3'" >&2
    PY="$PROJECT_DIR/venv/bin/python"
else
    PY="python3"
    echo "WARNING: no venv found at $PROJECT_DIR/venv2; using system python3. Install with:" >&2
    echo "  python3 -m venv $PROJECT_DIR/venv2" >&2
    echo "  $PROJECT_DIR/venv2/bin/pip install -r $PROJECT_DIR/requirements.txt" >&2
fi

# Allow override but default to the sample project root.
ALLOWED_ROOTS="${GEMINI_HANDS_ALLOWED_ROOTS:-$SAMPLE_ROOT}"
export GEMINI_HANDS_ALLOWED_ROOTS="$ALLOWED_ROOTS"

# Public tunnel hostname(s) allowed by the server's DNS-rebinding / origin
# checks. Passed through from the environment unchanged (server reads it itself);
# set before launching, e.g.:
#   export GEMINI_HANDS_ALLOWED_HOSTS="<your-tunnel-domain>.trycloudflare.com"
export GEMINI_HANDS_ALLOWED_HOSTS="${GEMINI_HANDS_ALLOWED_HOSTS:-}"

echo "Starting gemini-hands MCP server on http://127.0.0.1:8765/mcp"
echo "  ALLOWED_ROOTS: $ALLOWED_ROOTS"
echo "  ALLOWED_HOSTS: ${GEMINI_HANDS_ALLOWED_HOSTS:-<unset>}"
echo "  interpreter  : $PY"
echo "  endpoint     : /mcp (Streamable HTTP)"
exec "$PY" "$SERVER"
