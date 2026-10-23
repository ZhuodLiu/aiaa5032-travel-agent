#!/usr/bin/env bash
# Forward the GPU server's vLLM endpoint (bound to 127.0.0.1 on the server) to
# this machine, so LLM_BASE_URL=http://127.0.0.1:<local port>/v1 works.
# Reads LLM_SSH_TARGET, LLM_SSH_PORT, LLM_SSH_KEY, LLM_REMOTE_PORT and the
# local port from LLM_BASE_URL (environment first, then .env; see
# .env.example). Runs in the foreground; stop with Ctrl-C.
set -euo pipefail
cd "$(dirname "$0")/.."

# .env is not sourced (it holds JSON values that are not shell syntax); read single keys instead.
get() {
  local v="${!1:-}"
  if [ -z "$v" ] && [ -f .env ]; then
    v=$(grep -E "^$1=" .env | tail -1 | cut -d= -f2- | sed -E "s/^['\"]//; s/['\"]$//")
  fi
  printf '%s' "$v"
}

TARGET=$(get LLM_SSH_TARGET); PORT=$(get LLM_SSH_PORT); KEY=$(get LLM_SSH_KEY)
REMOTE_PORT=$(get LLM_REMOTE_PORT); BASE_URL=$(get LLM_BASE_URL)
: "${TARGET:?set LLM_SSH_TARGET in .env}" "${PORT:?set LLM_SSH_PORT in .env}"
LOCAL_PORT=$(printf '%s' "${BASE_URL:-http://127.0.0.1:18000/v1}" | sed -E 's#^https?://[^:/]+:([0-9]+).*#\1#')
KEY_OPT=()
if [ -n "$KEY" ]; then KEY_OPT=(-i "${KEY/#\~/$HOME}"); fi
echo "forwarding 127.0.0.1:${LOCAL_PORT} -> ${TARGET}:127.0.0.1:${REMOTE_PORT:-8000}"
tunnel() {
  ssh -N -o ExitOnForwardFailure=yes -o ServerAliveInterval=15 -o ServerAliveCountMax=4 -o TCPKeepAlive=yes \
    "${KEY_OPT[@]}" -p "$PORT" -L "${LOCAL_PORT}:127.0.0.1:${REMOTE_PORT:-8000}" "$TARGET"
}
# Some gateways (e.g. AutoDL) close long-lived SSH connections: --keep-alive reconnects.
if [ "${1:-}" = "--keep-alive" ]; then
  while true; do
    tunnel || true
    echo "$(date '+%H:%M:%S') tunnel closed; reconnecting in 3 s" >&2
    sleep 3
  done
else
  tunnel
fi
