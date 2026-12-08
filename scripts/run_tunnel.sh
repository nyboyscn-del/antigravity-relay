#!/usr/bin/env bash
# Gemini Hands — expose the local MCP server through a cloudflared quick tunnel.
#
# The local server listens on 127.0.0.1:8765 at endpoint /mcp. This script
# publishes it as a public https://<random>.trycloudflare.com URL. Copy that URL
# and append /mcp to get the MCP endpoint to paste into Gemini Developer Mode:
#   gemini.google.com/devmode -> + Create new -> paste the URL ending in /mcp
#
# WARNING: cloudflared quick tunnels are unauthenticated. Anyone with the URL
# can reach the server. For this smoke version the tunnel-URL secrecy is the
# only barrier — use short-lived tunnels only and stop them when done.
set -u

LOCAL_URL="${GEMINI_HANDS_TUNNEL_TARGET:-http://127.0.0.1:8765}"

if ! command -v cloudflared >/dev/null 2>&1; then
    echo "ERROR: cloudflared not found on PATH." >&2
    echo "This script only invokes cloudflared; it does not install anything system-wide." >&2
    echo "To install the single binary, see https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/" >&2
    echo "or run (as your user, no sudo):  curl -L https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-linux-amd64 -o ~/cloudflared && chmod +x ~/cloudflared" >&2
    exit 1
fi

echo "Publishing $LOCAL_URL via a cloudflared quick tunnel..."
echo "When the tunnel URL prints below (https://*.trycloudflare.com), append /mcp."
echo "Press Ctrl+C to stop the tunnel."
exec cloudflared tunnel --url "$LOCAL_URL"
