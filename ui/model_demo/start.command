#!/bin/bash
set -eu
cd "$(dirname "$0")/../.."
port="${TRIPTRACE_PORT:-8765}"
url="http://127.0.0.1:$port"
ready() {
    curl -fsS --max-time 1 "$url/api/status" 2>/dev/null | grep -q '"localAvailable"'
}
if ready; then
    open "$url/"
    exit 0
fi
runner="${TRIPTRACE_PYTHON:-}"
if [[ -z "$runner" ]]; then
    if [[ -x .venv/bin/python ]]; then runner=.venv/bin/python; else runner=python3; fi
fi
(
    for attempt in {1..60}; do
        if ready; then open "$url/"; break; fi
        sleep 0.25
    done
) &
exec "$runner" ui/model_demo/serve.py --port "$port"
