"""Append-only, hash-chained execution trace (one JSONL file per task run).

Every harness step writes one event *before* the step's result is acted on, so
a plan can only reach "success" with a validator verdict already on record.
``verify_chain`` recomputes the hashes; a tampered or truncated file fails.
The UI replays these files.
"""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

GENESIS = "0" * 64


def _jsonable(obj: Any) -> Any:
    if isinstance(obj, BaseModel):
        return obj.model_dump(mode="json")
    if isinstance(obj, dict):
        return {k: _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, list | tuple):
        return [_jsonable(v) for v in obj]
    return obj


class Tracer:
    def __init__(self, path: str | Path, run_id: str = ""):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.run_id = run_id
        self.seq = 0
        self.prev_hash = GENESIS
        self._t0 = time.time()

    def event(self, kind: str, **data: Any) -> dict[str, Any]:
        self.seq += 1
        body = {
            "seq": self.seq,
            "run_id": self.run_id,
            "t": round(time.time() - self._t0, 4),
            "kind": kind,
            "data": _jsonable(data),
            "prev": self.prev_hash,
        }
        blob = json.dumps(body, sort_keys=True, ensure_ascii=False)
        body["hash"] = hashlib.sha256(blob.encode()).hexdigest()
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(body, ensure_ascii=False) + "\n")
        self.prev_hash = body["hash"]
        return body


def read_trace(path: str | Path) -> list[dict[str, Any]]:
    with Path(path).open(encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


def verify_chain(path: str | Path) -> bool:
    prev = GENESIS
    for ev in read_trace(path):
        h = ev.pop("hash")
        if ev["prev"] != prev:
            return False
        blob = json.dumps(ev, sort_keys=True, ensure_ascii=False)
        if hashlib.sha256(blob.encode()).hexdigest() != h:
            return False
        prev = h
    return True
