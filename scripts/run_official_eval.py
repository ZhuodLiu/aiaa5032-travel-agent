"""Run TravelPlanner's official evaluation/eval.py unchanged, with two shims:

1. utils/func.py imports gradio only to raise gr.Error in a UI helper the
   evaluator never calls, so a stub stands in for the (large) gradio package.
2. eval.py force-redownloads the split from HuggingFace on every run; we read
   the local copy in data/travelplanner/<split>.jsonl instead.

Usage:
    .venv/bin/python scripts/run_official_eval.py --set_type validation \
        --evaluation_file_path third_party/TravelPlanner/postprocess/example_evaluation.jsonl
"""
import argparse
import json
import os
import sys
import types
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TP = ROOT / "third_party" / "TravelPlanner"
DATA = ROOT / "data" / "travelplanner"


def _local_load_dataset(_name, split, **_kwargs):
    with open(DATA / f"{split}.jsonl", encoding="utf-8") as f:
        return {split: [json.loads(line) for line in f]}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--set_type", default="validation", choices=["train", "validation"])
    parser.add_argument("--evaluation_file_path", required=True)
    args = parser.parse_args()
    eval_file = Path(args.evaluation_file_path).resolve()

    sys.modules.setdefault("gradio", types.SimpleNamespace(Error=Exception))
    sys.path[:0] = [str(TP), str(TP / "evaluation")]
    os.chdir(TP / "evaluation")  # the official code opens ../database/... relative to cwd

    import eval as official  # third_party/TravelPlanner/evaluation/eval.py

    official.load_dataset = _local_load_dataset
    scores, detailed = official.eval_score(args.set_type, file_path=str(eval_file))
    for key, value in scores.items():
        print(f"{key}: {value * 100:.2f}%")
    print(json.dumps(detailed, default=str))


if __name__ == "__main__":
    main()
