"""In-process bridge to TravelPlanner's official per-plan checks
(evaluation/commonsense_constraint.py and hard_constraint.py), so experiments
can score individual plans without writing a 180-line submission file.

The official modules load the full CSV database at import (~10 s, ~1 GB RAM)
and chdir into their own directory; we restore the working directory after
importing. gradio is stubbed: utils/func.py imports it only for gr.Error.
"""

from __future__ import annotations

import ast
import os
import sys
import types
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TP = ROOT / "third_party" / "TravelPlanner"

_mods: tuple[Any, Any] | None = None


def _load() -> tuple[Any, Any]:
    global _mods
    if _mods is None:
        if not (TP / "evaluation" / "eval.py").exists():
            raise FileNotFoundError(f"{TP} missing; run scripts/setup_third_party.sh and scripts/download_db.py")
        sys.modules.setdefault("gradio", types.SimpleNamespace(Error=Exception))
        for p in (str(TP), str(TP / "evaluation")):
            if p not in sys.path:
                sys.path.insert(0, p)
        cwd = os.getcwd()
        try:
            os.chdir(TP / "evaluation")
            import commonsense_constraint
            import hard_constraint
        finally:
            os.chdir(cwd)
        _mods = (commonsense_constraint, hard_constraint)
    return _mods


def normalize_query(row: dict[str, Any]) -> dict[str, Any]:
    q = dict(row)
    for key in ("date", "local_constraint"):
        if isinstance(q.get(key), str):
            q[key] = ast.literal_eval(q[key])
    return q


def official_check(query_row: dict[str, Any], plan: list[dict[str, Any]]) -> dict[str, Any]:
    """Score one plan exactly as eval.py does for the "Final Pass Rate".

    Returns {"pass": bool, "commonsense": {...}, "hard": {...} | None, "error": str | None}.
    """
    commonsense, hard = _load()
    q = normalize_query(query_row)
    if not plan:
        return {"pass": False, "commonsense": None, "hard": None, "error": "empty plan"}
    try:
        cs = commonsense.evaluation(q, plan)
    except Exception as e:  # the official parser raises on malformed transport strings
        return {"pass": False, "commonsense": None, "hard": None, "error": f"{type(e).__name__}: {e}"}
    hd = None
    if cs["is_not_absent"][0] and cs["is_valid_information_in_sandbox"][0]:
        hd = hard.evaluation(q, plan)
    cs_ok = all(v[0] is not False for v in cs.values())
    hd_ok = hd is not None and all(v[0] is not False for v in hd.values())
    as_plain = {k: [bool(v[0]) if v[0] is not None else None, v[1]] for k, v in cs.items()}
    hd_plain = {k: [bool(v[0]) if v[0] is not None else None, v[1]] for k, v in hd.items()} if hd else None
    return {"pass": cs_ok and hd_ok, "commonsense": as_plain, "hard": hd_plain, "error": None}
