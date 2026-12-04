"""Start the workbench on each container start; no remote model credentials are supplied here."""

from __future__ import annotations

import http.client
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def running(port: int) -> bool:
    """Identify this service over loopback, bypassing HTTP proxies."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        # The homepage is static. Do not probe a configured model just to detect readiness.
        connection.request("GET", "/")
        response = connection.getresponse()
        return response.status == 200 and b'id="request-input"' in response.read()
    except (OSError, http.client.HTTPException):
        return False
    finally:
        connection.close()


def main() -> None:
    port = int(os.environ.get("TRIPTRACE_PORT", "8765"))
    if not 1 <= port <= 65535:
        raise ValueError("TRIPTRACE_PORT must be a TCP port between 1 and 65535")
    data = Path(os.environ.get("TRIPTRACE_DATA_DIR", ROOT / ".travel-demo-data")).resolve()
    if not (data / "travelplanner.sqlite").is_file():
        raise SystemExit(f"Missing {data / 'travelplanner.sqlite'}. Run bash .devcontainer/setup.sh.")
    if not running(port):
        log = ROOT / ".cache" / "triptrace" / "server.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("ab") as stream:
            process = subprocess.Popen(
                [sys.executable, "-m", "ui.model_demo.serve", "--port", str(port), "--data-dir", str(data)],
                cwd=ROOT,
                stdin=subprocess.DEVNULL,
                stdout=stream,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
        for _ in range(100):
            if process.poll() is not None:
                raise SystemExit(f"TripTrace stopped during startup. See {log}.")
            if running(port):
                break
            time.sleep(0.1)
        else:
            process.terminate()
            raise SystemExit(f"TripTrace did not start on port {port}. See {log}.")
    print(f"TripTrace is listening at http://127.0.0.1:{port}/", flush=True)
    name = os.environ.get("CODESPACE_NAME")
    domain = os.environ.get("GITHUB_CODESPACES_PORT_FORWARDING_DOMAIN")
    if os.environ.get("CODESPACES") == "true" and name and domain:
        print(f"Open the forwarded application: https://{name}-{port}.{domain}/", flush=True)


if __name__ == "__main__":
    main()
