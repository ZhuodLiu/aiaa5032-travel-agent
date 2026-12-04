"""Export the archived D demonstration. Uses Python's standard library and the repository's read-only TravelDB.

    python3 ui/model_demo/export_demo.py --checkpoint PATH --stats PATH --db PATH

--checkpoint is the extracted checkpoint-backup folder. --stats contains summaries.csv.
Alternatively pass --evidence for the extracted final package, which includes the paired summary.
Output is a standalone JavaScript assignment for use via file:// or a web server.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]

CASES = ("validation-000", "validation-134", "validation-120")
LABELS = {
    "direct": "B0 · Direct generation",
    "feedback": "B1 · Feedback rewrite",
    "b2": "B2 · Fixed pool, global solve",
    "fixed": "Fixed pipeline",
    "global": "Global replan",
    "rules": "Rule policy",
    "llm": "LLM policy",
    "hybrid": "Hybrid policy",
    "candidate": "Candidate prompt",
}
TITLES = {
    "parse": ("A", "解析旅行约束"),
    "revision_guard": ("D", "核对本轮修改"),
    "retrieve": ("B", "检索候选"),
    "solve": ("C", "求解行程"),
    "validate": ("D", "核验行程"),
    "decide": ("D", "选择下一步"),
    "expand": ("B", "补查候选"),
    "finish": ("D", "返回本轮结果"),
}
SLOT_TYPES = {
    "accommodation": "住宿",
    "breakfast": "早餐",
    "lunch": "午餐",
    "dinner": "晚餐",
    "attractions": "景点",
    "transportation": "交通",
}
POOL_TYPES = {"accommodation": "住宿", "restaurant": "餐厅", "attraction": "景点"}
ACTIONS = {
    "call_a": "解析请求",
    "call_b_retrieve": "检索候选",
    "call_b_expand": "补查候选",
    "call_c_solve": "求解行程",
    "call_c_repair": "调整修复范围后重新求解",
    "clarify": "向用户追问",
    "finish_success": "向用户返回行程",
    "finish_failure": "结束本轮并说明限制",
}
QUALIFIERS = {
    "pets": "允许携带宠物",
    "smoking": "允许吸烟",
    "parties": "允许聚会",
    "visitors": "允许访客",
    "children under 10": "允许十岁以下儿童",
    "private room": "独立房间",
    "entire room": "整套房源",
    "shared room": "合住房间",
    "not shared room": "非合住房间",
    "no flight": "不乘飞机",
    "no self-driving": "不自驾",
    "Indian": "印度菜",
    "Chinese": "中餐",
    "Mediterranean": "地中海菜",
    "American": "美式菜",
    "Italian": "意大利菜",
    "Mexican": "墨西哥菜",
    "French": "法国菜",
}


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def sha(path):
    h = hashlib.sha256()
    with path.open("rb") as src:
        for block in iter(lambda: src.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def trace_turns(path):
    turns = []
    previous = "0" * 64
    for i, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        event = json.loads(line)
        digest = event.pop("hash")
        signed = json.dumps(event, sort_keys=True, ensure_ascii=False).encode()
        if event["seq"] != i or event["prev"] != previous or hashlib.sha256(signed).hexdigest() != digest:
            raise ValueError(f"Invalid trace hash at {path.name} event {i}")
        if event["kind"] == "parse":
            if event["data"]["turn"] != len(turns):
                raise ValueError(f"Unexpected turn in {path.name}")
            turns.append([])
        turns[-1].append(event)
        previous = digest
    return turns, previous


def slot_label(slot):
    match = re.fullmatch(r"day(\d+)\.(\w+)", str(slot))
    if match and match[2] in SLOT_TYPES:
        return f"第 {match[1]} 天的{SLOT_TYPES[match[2]]}"
    return str(slot)


def pool_label(key):
    if key == "flight:out":
        return "去程航班"
    if key == "flight:back":
        return "返程航班"
    kind, _, city = key.partition(":")
    return f"{city} 的{POOL_TYPES[kind]}" if city and kind in POOL_TYPES else key


def value_text(value):
    if isinstance(value, str):
        return QUALIFIERS.get(value, value)
    if isinstance(value, list):
        return "、".join(value_text(item) for item in value)
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def usd(value):
    number = f"{value:,}" if isinstance(value, (int, float)) else str(value)
    return f"{number} 美元"


def entity_label(value, db):
    if db and isinstance(value, str) and re.fullmatch(r"(restaurant|accommodation|attraction)_\d+", value):
        row = db.get(value)
        if row and row.get("name"):
            return f"{row['name']}（{value}）"
    return value_text(value)


def constraint_detail(c, db, updated):
    kind, value, extras = c["type"], c["value"], c.get("extras") or {}
    if kind == "budget":
        old = extras.get("previous") if updated else None
        return f"预算从 {usd(old)} 改为 {usd(value)}" if old is not None else f"预算上限 {usd(value)}"
    if kind == "lodging_budget":
        return f"全程住宿费用上限 {usd(value)}"
    if kind == "same_accommodation":
        return "全程住在同一家住宿"
    if kind == "lock" and isinstance(value, dict):
        slot = slot_label(value["slot"])
        target = value.get("value")
        return f"锁定{slot}" + (f"为 {entity_label(target, db)}" if target is not None else "")
    if kind == "exclude_entity":
        slot = slot_label(extras["slot"]) if extras.get("slot") else ""
        return f"排除{slot}{'原选项 ' if slot else '实体 '}{entity_label(value, db)}"
    label = {
        "transportation": "交通要求",
        "cuisine": "菜系要求",
        "house_rule": "房源规则",
        "room_type": "房型",
        "preference": "偏好",
    }.get(kind, kind)
    return f"{label}为{value_text(value)}"


def parse_detail(data, db):
    spec, delta = data["spec"], data.get("delta") or {}
    trip = spec.get("trip") or {}
    origin, dest = trip.get("org"), trip.get("dest")
    facts = []
    if origin and dest:
        facts.append(f"{origin} → {dest}")
    elif origin or dest:
        facts.append(f"出发地 {origin}" if origin else f"目的地 {dest}")
    dates = trip.get("dates") or []
    if dates:
        facts.append(dates[0] if len(dates) == 1 else f"{dates[0]} 至 {dates[-1]}")
    if trip.get("days"):
        facts.append(f"{trip['days']} 天")
    if trip.get("people_number"):
        facts.append(f"{trip['people_number']} 人")
    lines = ["行程：" + "，".join(facts)] if facts else []
    changed = set(delta.get("added", [])) | set(delta.get("modified", []))
    removed = set(delta.get("removed", []))
    updated, carried, withdrawn = [], [], []
    for c in spec.get("constraints", []):
        if c["id"] in removed:
            withdrawn.append(constraint_detail(c, db, False))
        elif c["status"] == "active":
            new = c["id"] in changed
            (updated if new else carried).append(constraint_detail(c, db, new))
    for label, values in (
        ("本轮设置", updated),
        ("仍然生效", carried),
        ("本轮撤回", withdrawn),
        ("待确认原文", spec.get("ambiguities", [])),
    ):
        if values:
            lines.append(label + "：" + "；".join(values))
    return "。".join(lines) if lines else "解析记录没有给出行程字段或生效约束。"


def event_summary(event, db=None, progress=None):
    kind, d = event["kind"], event["data"]
    module, title = TITLES[kind]
    if kind == "parse":
        if progress is not None:
            progress["added_candidates"] = 0
        detail = parse_detail(d, db)
    elif kind == "revision_guard":
        if d["reason"] == "a_requested_clarification":
            detail = "A 已提出澄清问题，D 暂停执行。" + " ".join(d["questions"])
        elif d["reason"] == "explicit_revision_recovered":
            detail = "D 从本轮原话核实了修改内容，保留其余已确认的要求，继续求解。"
        elif d["action"] == "clarify":
            detail = "D 保留原条件与已展示的行程，等待确认。" + " ".join(d["questions"])
        else:
            detail = "本轮修改通过 D 的检查，继续检索和求解。"
    elif kind == "retrieve":
        pools = (d.get("candidates") or {}).get("pools", {})
        if pools:
            amounts = []
            for key, pool in pools.items():
                total = pool.get("total_matching")
                count = len(pool["ids"])
                amounts.append(f"{pool_label(key)} {count}" + (f"/{total}" if total is not None else ""))
            intro = "沿用并重新核对候选池" if d.get("revalidated") else "检索候选池"
            detail = f"{intro}（已取/匹配总数）：" + "，".join(amounts)
        else:
            version = d.get("candidate_version")
            detail = "复用已有候选池" + (f" v{version}" if version is not None else "")
    elif kind == "expand":
        title = "广泛补查候选" if d.get("broad") else "定向补查候选"
        amounts = {key: len(ids) for key, ids in d["added"].items()}
        for target in d.get("targets", []):
            amounts.setdefault(target["pool_key"], 0)
        added = sum(amounts.values())
        detail = f"本次补查共新增 {added} 个候选"
        if amounts:
            detail += "：" + "，".join(f"{pool_label(key)}新增 {n} 个" for key, n in amounts.items())
        if progress is not None:
            progress["added_candidates"] = progress.get("added_candidates", 0) + added
            detail += f"。本轮累计新增 {progress['added_candidates']} 个候选。"
    elif kind == "solve":
        statuses = {
            "feasible": "找到可行行程",
            "infeasible": "在当前候选和范围内无解",
            "timeout": "求解超时",
            "error": "求解错误",
            "unknown": "求解结果未定",
        }
        parts = [f"修复范围 {d['scope']['level']}", statuses.get(d["status"], d["status"])]
        if d.get("total_cost") is not None:
            parts.append(f"求解器估算 {usd(d['total_cost'])}")
        if d.get("changed_slots"):
            parts.append("修改" + "、".join(slot_label(s) for s in d["changed_slots"]))
        if d.get("message") and d["status"] != "error":
            parts.append(f"求解器原文：{d['message']}")
        detail = "；".join(parts)
    elif kind == "validate":
        verdict = d["verdict"]
        outcome = {"pass": "通过", "violation": "发现违反约束", "insufficient_info": "证据不足"}.get(
            verdict, verdict
        )
        parts = [f"D 核验判定：{outcome}（{verdict}）"]
        if d.get("recomputed_cost") is not None:
            parts.append(f"按数据库重新计算为 {usd(d['recomputed_cost'])}")
        if d.get("violated_slots"):
            parts.append("涉及" + "、".join(slot_label(s) for s in d["violated_slots"]))
        if d.get("problems"):
            parts.append("未通过的检查：" + "，".join(str(p["check"]) for p in d["problems"]))
        detail = "；".join(parts)
    elif kind == "decide":
        action = d["action"]
        name, params = action["action"], action.get("params") or {}
        detail = f"{ACTIONS.get(name, name)}（{name}）"
        if name == "call_c_repair" and params.get("level") is not None:
            detail += f"，下一次使用范围 {params['level']}"
        if name == "call_b_expand" and params.get("targets"):
            detail += "，目标为" + "、".join(pool_label(t["pool_key"]) for t in params["targets"])
        if action.get("reason"):
            detail += f"。原始理由：{action['reason']}"
    else:
        label = {"success": "已返回行程", "clarify": "已向用户追问", "failure": "未交付行程"}.get(
            d["outcome"], d["outcome"]
        )
        detail = f"{label}。回复原文：{d['message']}" if d.get("message") else label
    return {"module": module, "title": title, "detail": detail, "kind": kind, "seq": event["seq"]}


def entity(db, key):
    if not key:
        return None
    row = db.get(key)
    if row is None:
        raise ValueError(f"Archived entity missing from database: {key}")
    return row["name"]


def day_view(db, day):
    leg = day["transportation"]
    transport = None
    if leg:
        route = f"{leg['origin']} → {leg['dest']}"
        if leg.get("flight_id"):
            flight = db.get(leg["flight_id"])
            if not flight or (flight["origin"], flight["dest"]) != (leg["origin"], leg["dest"]):
                raise ValueError(f"Archived flight mismatch: {leg['flight_id']}")
            transport = f"{route} · {flight['id']} · {flight['dep_time']}–{flight['arr_time']}"
        else:
            transport = f"{route} · {leg['mode']}"
    return {
        "day": day["day"],
        "city": day["current_city"],
        "transport": transport,
        **{k: entity(db, day[k]) for k in ("breakfast", "lunch", "dinner")},
        "attractions": [entity(db, key) for key in day["attractions"]],
        "hotel": entity(db, day["accommodation"]),
        "entityIds": {
            **{k: day[k] for k in ("breakfast", "lunch", "dinner", "attractions", "accommodation")},
            "flight": leg.get("flight_id") if leg else None,
        },
    }


def budget(spec):
    values = [c["value"] for c in spec["constraints"] if c["type"] == "budget" and c["status"] == "active"]
    if len(values) > 1:
        raise ValueError("Multiple active budgets in this archived example")
    return values[0] if values else None


def case_view(db, results, traces, task, manifest):
    i = manifest["selected_tasks"].index(task) + 1
    rel = f"matrix/rules/checkpoints/r0-task{i:04}.json"
    trace_rel = f"traces/rules/repeat-0/{task}.jsonl"
    cp, trace = results / rel, traces / "rules/repeat-0" / (task + ".jsonl")
    records = read(cp)
    groups, digest = trace_turns(trace)
    if len(groups) != 3 or len(records) != 3:
        raise ValueError(f"Incomplete dialogue {task}")
    trip = records[0]["gold"]["gold_spec"]["trip"]
    turns = []
    for idx, (r, events) in enumerate(zip(records, groups, strict=True)):
        last = events[-1]
        if (
            (r["task_id"], r["turn"], r["repeat"]) != (task, idx, 0)
            or last["kind"] != "finish"
            or r["outcome"] != last["data"]["outcome"]
            or r["message"] != last["data"]["message"]
            or events[0]["data"]["user_message"] != r["text"]
        ):
            raise ValueError(f"Checkpoint and trace differ: {task}, turn {idx}")
        gold = r["gold"]
        days = (r["returned_plan"] or {}).get("days", [])
        progress = {}
        turns.append(
            {
                "turn": idx,
                "request": r["text"],
                "question": "\n".join(r["questions"]) or None,
                "response": r["message"],
                "outcome": r["outcome"],
                "goldStatus": gold["status"],
                "cost": r["cost"],
                "budget": budget(gold["gold_spec"]),
                "parsedBudget": budget(r["predicted_spec"]),
                "changed": r["changed_slots"],
                "previousShownTurn": gold["previous_shown_turn"],
                "tools": r["tool_calls"],
                "tokens": r["llm_tokens"],
                "expansions": r["expansions"],
                "days": [day_view(db, d) for d in days],
                "events": [event_summary(e, db, progress) for e in events],
            }
        )
    return {
        "id": task,
        "origin": trip["org"],
        "destination": trip["dest"],
        "start": trip["dates"][0],
        "end": trip["dates"][-1],
        "people": trip["people_number"],
        "turns": turns,
        "source": {
            "variant": "rules",
            "repeat": 0,
            "checkpoint": rel,
            "checkpointSha256": sha(cp),
            "trace": trace_rel,
            "traceLastHash": digest,
        },
    }


def usage(u):
    return {
        "calls": u["calls"],
        "cached": u["cached"],
        "inputTokens": u["prompt_tokens"],
        "outputTokens": u["completion_tokens"],
        "tokens": u["prompt_tokens"] + u["completion_tokens"],
        "seconds": round(u["latency_s"], 3),
    }


def evolution_view(folder):
    summary, manifest, candidate = (
        read(folder / name) for name in ("summary.json", "manifest.json", "candidate.json")
    )
    forks = []
    for task in manifest["development"]:
        for pair in read(folder / "development" / (task + ".json"))["pairs"]:
            branches = []
            for action, branch in pair["branches"].items():
                if branch["input_fingerprint"] != pair["fingerprint"]:
                    raise ValueError("Fork input fingerprint differs")
                inc, total = branch["incremental_cost"], branch["cost"]
                branches.append(
                    {
                        "action": action,
                        "outcome": branch["outcome"],
                        "goldStatus": branch["gold"],
                        "correct": branch["correct"],
                        "response": branch["message"],
                        "tools": inc["tool_calls"],
                        "tokens": inc["llm_tokens"],
                        "seconds": round(inc["elapsed_s"], 3),
                        "totalTools": total["tool_calls"],
                        "totalTokens": total["llm_tokens"],
                    }
                )
            forks.append(
                {
                    "task": task,
                    "turn": pair["turn"],
                    "fingerprint": pair["fingerprint"],
                    "context": pair["context"],
                    "observedAction": pair["observed_action"],
                    "branches": branches,
                    "source": f"{folder.name}/development/{task}.json",
                }
            )
    if len(forks) != summary["eligible_development_checkpoints"]:
        raise ValueError("Fork count differs from selection summary")
    selection = {}
    for name, stats in summary["selection"].items():
        selection[name] = {
            "turns": stats["revision_turns"],
            "correct": stats["correct"],
            "tools": stats["tools"],
            "unsafeReleases": stats["unsafe_releases"],
            "budgetOverruns": stats["budget_overruns"],
            **usage(summary["phase_llm_usage"]["selection_" + name]),
        }
    return {
        "k": manifest["config"]["params"]["retriever"]["k"],
        "developmentIds": manifest["development"],
        "selectionIds": manifest["selection"],
        "forks": forks,
        "candidate": {
            "id": candidate["version"],
            "suffix": candidate["suffix"],
            "rationale": candidate["rationale"],
        },
        "selection": {
            **selection,
            "winner": summary["selected"],
            "gains": summary["paired_gains"],
            "losses": summary["paired_losses"],
            "criterion": summary["criterion"],
            "originalId": summary["original_id"],
        },
        "usage": {name: usage(u) for name, u in summary["phase_llm_usage"].items()},
        "source": {
            "summary": folder.name + "/summary.json",
            "sha256": sha(folder / "summary.json"),
            "candidateSha256": sha(folder / "candidate.json"),
        },
    }


def benchmark_view(path):
    with path.open(encoding="utf-8", newline="") as src:
        rows = {
            r["variant"]: r
            for r in csv.DictReader(src)
            if r["repeat"] == "pooled" and r["cohort"] == "full_40"
        }
    result = []
    for key, label in LABELS.items():
        r = rows[key]
        observed, expected, revisions = (int(r[k]) for k in ("dialogues", "expected_dialogues", "revisions"))
        if int(r["turns"]) != observed + revisions:
            raise ValueError(f"Unexpected benchmark denominator for {key}")
        result.append(
            {
                "id": key,
                "label": label,
                "initial": float(r["initial_pass_rate"]),
                "revisions": float(r["revision_correct_rate"]),
                "dialogues": float(r["all_turns_correct_rate"]),
                "counts": {
                    "initial": [int(r["initial_correct"]), observed],
                    "revisions": [int(r["revision_correct"]), revisions],
                    "dialogues": [int(r["all_turns_correct"]), observed],
                },
                "observed": observed,
                "expected": expected,
                "complete": observed == expected,
            }
        )
    return result


def main():
    sys.path.insert(0, str(REPO))
    from common.db import TravelDB

    p = argparse.ArgumentParser(description=__doc__)
    loc = p.add_mutually_exclusive_group()
    loc.add_argument("--checkpoint", type=Path)
    loc.add_argument("--evidence", type=Path)
    p.add_argument("--stats", type=Path)
    p.add_argument("--db", type=Path, default=REPO / "data/travelplanner.sqlite")
    p.add_argument("--out", type=Path, default=HERE / "demo-data.js")
    args = p.parse_args()
    archive = REPO.parent / "d-server-dec04"
    if args.evidence is None and args.checkpoint is None:
        if (archive / "evidence/paired/summaries.csv").is_file():
            args.evidence = archive / "evidence"
        else:
            args.checkpoint = archive / "checkpoint-backup"
    if args.evidence:
        results, traces = args.evidence, args.evidence / "traces"
    else:
        results, traces = args.checkpoint / "formal/results", args.checkpoint / "formal/src/runs/traces"
    stats = args.stats or (
        results / "paired" if args.evidence else archive / "early-stats"
    )
    db = TravelDB(args.db)
    recorded_db = next(
        line.split()[0]
        for line in (results / "environment/data.sha256").read_text().splitlines()
        if line.split()[-1] == "data/travelplanner.sqlite"
    )
    if sha(args.db) != recorded_db:
        raise ValueError("Database fingerprint differs from recorded run")
    m = read(results / "matrix/rules/manifest.json")
    benchmark = benchmark_view(stats / "summaries.csv")
    hardware = {}
    verified = results / "trace-verification.json"
    if verified.is_file() and stats.resolve() == (results / "paired").resolve():
        audit = read(verified)
        if audit["main_matrix_protocol"] in {"original", "original-gpu-resume"}:
            hardware = {
                "benchmarkHardware": "GPU",
                "auxiliaryCpuDialogues": audit.get("auxiliary_cpu_dialogues_verified", 0),
                "auxiliaryCpuTurns": audit.get("auxiliary_cpu_turns_verified", 0),
            }
    data = {
        "cases": [case_view(db, results, traces, task, m) for task in CASES],
        "evolution": {**evolution_view(results / "evolution"), "stress": evolution_view(results / "stress")},
        "benchmark": benchmark,
        "provenance": {
            "model": m["model"],
            "commit": m["code_commit"],
            "databaseSha256": recorded_db,
            "benchmarkSource": (
                "summaries.csv"
                if args.stats
                else "paired/summaries.csv"
                if args.evidence
                else "early-stats/summaries.csv"
            ),
            "benchmarkSha256": sha(stats / "summaries.csv"),
            "benchmarkComplete": all(row["complete"] for row in benchmark),
            **hardware,
            "benchmarkCohort": "full_40 / pooled; denominators count observed dialogues and revisions.",
            "fieldNote": "Requests, responses, questions, candidate wording and fork contexts are original text. Event titles and details summarize archived trace fields. Changed slots are online changes. Empty days means no plan was published on this turn.",
        },
    }
    payload = (
        "window.TRAVEL_DEMO = "
        + json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")
        + ";\n"
    )
    if len(payload.encode()) > 180_000:
        raise ValueError("Export exceeds demonstration size limit")
    args.out.write_text(payload, encoding="utf-8")
    print(
        f"Exported {len(data['cases'])} dialogues, {len(benchmark)} benchmark conditions, {len(payload.encode())} bytes."
    )


if __name__ == "__main__":
    main()
