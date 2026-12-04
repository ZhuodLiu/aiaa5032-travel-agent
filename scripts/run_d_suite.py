"""Run the matched natural-language system comparisons on the complete evaluation split."""

from __future__ import annotations

import argparse
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import yaml

from common.config import load_config

ROOT = Path(__file__).resolve().parents[1]
VARIANTS = ("rules", "guarded", "guarded_precise", "fixed", "global", "b2", "llm", "hybrid", "candidate", "direct", "feedback")


def suite_config(variant: str, suffix: str | None = None) -> dict:
    cfg = load_config("full_e2e")
    cfg.pop("config_hash")
    cfg["name"] = f"d_e2e_{variant}"
    # Request real model service for each repeat. Distinct runs must not replay disk-cache hits.
    cfg["llm"].update(model="qwen3-8b", temperature=0.0, cache_dir=None,
                      extra_body={"chat_template_kwargs": {"enable_thinking": False}})
    if variant in {"direct", "feedback"}:
        base = load_config("b0" if variant == "direct" else "b1")
        cfg["modules"]["planner"] = "llm_direct"
        cfg["features"].update(base["features"])
    elif variant == "b2":
        cfg["features"].update(load_config("b2_e2e")["features"])
    elif variant == "global":
        cfg["features"]["local_repair"] = False
    elif variant == "fixed":
        cfg["features"].update(validation_feedback=False, targeted_expansion=False, broad_expansion=False)
    elif variant in {"llm", "hybrid", "candidate"}:
        cfg["modules"]["policy"] = "llm" if variant == "llm" else "hybrid"
        if variant == "candidate":
            if suffix is None or not suffix.strip():
                raise ValueError("The candidate requires a frozen nonempty prompt suffix.")
            cfg["params"]["policy"]["prompt_suffix"] = suffix.strip()
    elif variant in {"guarded", "guarded_precise"}:
        cfg["features"]["revision_guard"] = True
        if variant == "guarded_precise":
            cfg["features"]["precise_revisions"] = True
    elif variant != "rules":
        raise ValueError(f"Unknown comparison {variant!r}")
    return cfg


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--variants", nargs="+", choices=VARIANTS, required=True)
    ap.add_argument("--suffix-file", type=Path, help="Development-frozen candidate, plain UTF-8 text")
    ap.add_argument("--workers", type=int, default=1)
    ap.add_argument("--repeat-workers", type=int, default=1)
    ap.add_argument("--repeats", type=int, default=1)
    ap.add_argument("--split", choices=["dev", "eval"], default="eval")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--resume", action="store_true")
    args = ap.parse_args()
    if min(args.workers, args.repeat_workers, args.repeats) < 1 or len(set(args.variants)) != len(args.variants):
        ap.error("Workers and repeats must be positive and variants must be unique.")
    out = args.out.resolve()
    configs = out / "configs"
    configs.mkdir(parents=True, exist_ok=True)
    suffix = args.suffix_file.read_text() if args.suffix_file else None
    for variant in args.variants:
        path = configs / f"{variant}.yaml"
        content = yaml.safe_dump(suite_config(variant, suffix), sort_keys=False)
        if path.exists() and path.read_text() != content:
            raise ValueError(f"Config differs from existing run: {path}")
        path.write_text(content)

    def run(variant: str) -> tuple[str, int]:
        cmd = [sys.executable, str(ROOT / "scripts/run_experiment.py"),
               "--config", str(configs / f"{variant}.yaml"), "--split", args.split,
               "--scenarios", str(ROOT / "data/a_dialogues" / f"{args.split}_scenarios.json"),
               "--repeats", str(args.repeats), "--repeat-workers", str(args.repeat_workers),
               "--official", "--gold-score", "--out-dir", str(out / variant)]
        if args.limit is not None:
            cmd.extend(["--limit", str(args.limit)])
        if args.resume and (out / variant / "manifest.json").is_file():
            cmd.append("--resume")
        print(f"Starting {variant}", flush=True)
        with (out / f"{variant}.log").open("a") as log:
            code = subprocess.run(cmd, cwd=ROOT, stdout=log, stderr=subprocess.STDOUT).returncode
        print(f"Finished {variant}, exit {code}", flush=True)
        return variant, code

    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        failed = [variant for variant, code in pool.map(run, args.variants) if code]
    if failed:
        raise SystemExit(f"Failed runs: {', '.join(failed)}")


if __name__ == "__main__":
    main()
