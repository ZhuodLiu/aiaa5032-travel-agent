"""Download the TravelPlanner database zip (Google Drive) and the train /
validation query splits (HuggingFace), then unzip the CSVs into
third_party/TravelPlanner/database/.

Usage: .venv/bin/python scripts/download_db.py
"""

from __future__ import annotations

import json
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ZIP = ROOT / "data" / "download" / "travelplanner_database.zip"
TP = ROOT / "third_party" / "TravelPlanner"
SPLITS = ROOT / "data" / "travelplanner"
GDRIVE_ID = "1pF1Sw6pBmq2sFkJvm-LzJOqrmfWoQgxE"


def download_zip() -> None:
    if ZIP.exists() and zipfile.is_zipfile(ZIP):
        print(f"{ZIP} already present")
        return
    ZIP.parent.mkdir(parents=True, exist_ok=True)
    url = f"https://drive.usercontent.google.com/download?id={GDRIVE_ID}&export=download&confirm=t"
    subprocess.run(["curl", "-L", "-C", "-", "--retry", "5", "-o", str(ZIP), url], check=True)
    if not zipfile.is_zipfile(ZIP):
        raise SystemExit(f"{ZIP} is not a zip file; download it manually from Google Drive id {GDRIVE_ID}")


def unzip() -> None:
    if (TP / "database" / "flights" / "clean_Flights_2022.csv").exists():
        print("database already unzipped")
        return
    with zipfile.ZipFile(ZIP) as z:
        members = [m for m in z.namelist() if not m.startswith("__MACOSX") and not m.endswith(".DS_Store")]
        z.extractall(TP, members)
    print(f"unzipped into {TP / 'database'}")


def download_splits() -> None:
    SPLITS.mkdir(parents=True, exist_ok=True)
    from datasets import load_dataset  # optional dependency (extras: eval)

    for split in ("train", "validation"):
        out = SPLITS / f"{split}.jsonl"
        if out.exists():
            continue
        ds = load_dataset("osunlp/TravelPlanner", split)[split]
        with out.open("w", encoding="utf-8") as f:
            for row in ds:
                f.write(json.dumps(dict(row), ensure_ascii=False) + "\n")
        print(f"wrote {out} ({len(ds)} rows)")


if __name__ == "__main__":
    download_zip()
    unzip()
    download_splits()
