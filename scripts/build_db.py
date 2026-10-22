"""Build data/travelplanner.sqlite from the official TravelPlanner CSVs.

Row filtering mirrors the official evaluator's loaders (``pd.read_csv(...).dropna()``
for all four entity tables), so an entity exists here iff eval.py can see it.
Ids: flights keep their ``Flight Number``; other tables get ``<kind>_<row>`` where
``row`` is the CSV's own row index (before dropna), so ids never shift.

Usage: .venv/bin/python scripts/build_db.py [--csv-dir third_party/TravelPlanner/database]
"""

from __future__ import annotations

import argparse
import sqlite3
import time
from pathlib import Path

import pandas as pd

from common.db import SCHEMA

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CSV = ROOT / "third_party" / "TravelPlanner" / "database"
OUT = ROOT / "data" / "travelplanner.sqlite"


def _km(s: object) -> float | None:
    if not isinstance(s, str):
        return None
    try:
        return float(s.replace("km", "").replace(",", "").strip())
    except ValueError:
        return None


def build(csv_dir: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.exists():
        out.unlink()
    conn = sqlite3.connect(out)
    conn.executescript(SCHEMA)
    t0 = time.time()

    # restaurants / accommodations carry an unnamed index column; attractions do not.
    r = pd.read_csv(csv_dir / "restaurants" / "clean_restaurant_2022.csv")
    r = r.rename(columns={r.columns[0]: "row"}).dropna()
    conn.executemany(
        "INSERT INTO restaurants VALUES (?,?,?,?,?,?,?)",
        [
            (f"restaurant_{int(x.row)}", int(x.row), x.Name, x.City, x.Cuisines, int(x._4), float(x._5))
            for x in r[["row", "Name", "City", "Cuisines", "Average Cost", "Aggregate Rating"]].itertuples(index=False)
        ],
    )

    a = pd.read_csv(csv_dir / "accommodations" / "clean_accommodations_2022.csv")
    a = a.rename(columns={a.columns[0]: "row"}).dropna()
    conn.executemany(
        "INSERT INTO accommodations VALUES (?,?,?,?,?,?,?,?,?,?)",
        [
            (
                f"accommodation_{int(x[0])}", int(x[0]), x[1], x[8], x[2], int(x[3]),
                int(x[4]), float(x[5]), x[6], int(x[7]),
            )
            for x in a[
                ["row", "NAME", "room type", "price", "minimum nights", "review rate number",
                 "house_rules", "maximum occupancy", "city"]
            ].itertuples(index=False)
        ],
    )

    at = pd.read_csv(csv_dir / "attractions" / "attractions.csv")
    at["row"] = range(len(at))
    at = at.dropna()
    conn.executemany(
        "INSERT INTO attractions VALUES (?,?,?,?,?,?,?,?,?)",
        [
            (f"attraction_{int(x[0])}", int(x[0]), x[1], x[7], float(x[2]), float(x[3]), x[4], str(x[5]), x[6])
            for x in at[["row", "Name", "Latitude", "Longitude", "Address", "Phone", "Website", "City"]].itertuples(
                index=False
            )
        ],
    )

    d = pd.read_csv(csv_dir / "googleDistanceMatrix" / "distance.csv")
    d = d.drop_duplicates(["origin", "destination"])
    conn.executemany(
        "INSERT INTO distances VALUES (?,?,?,?)",
        [(x.origin, x.destination, x.duration if isinstance(x.duration, str) else None, _km(x.distance)) for x in d.itertuples(index=False)],
    )

    with (csv_dir / "background" / "citySet_with_states.txt").open() as f:
        conn.executemany(
            "INSERT OR IGNORE INTO cities VALUES (?,?)",
            [tuple(line.rstrip("\n").split("\t")) for line in f if "\t" in line],
        )
    conn.commit()
    print(f"small tables done in {time.time() - t0:.1f}s")

    # flights: 3.8M rows, stream in chunks
    n = 0
    for chunk in pd.read_csv(csv_dir / "flights" / "clean_Flights_2022.csv", chunksize=250_000):
        chunk = chunk.dropna()
        conn.executemany(
            "INSERT INTO flights VALUES (?,?,?,?,?,?,?,?,?)",
            [
                (x[0], int(x[1]), x[2], x[3], x[4], x[5], x[6], x[7], float(x[8]))
                for x in chunk[
                    ["Flight Number", "Price", "DepTime", "ArrTime", "ActualElapsedTime", "FlightDate",
                     "OriginCityName", "DestCityName", "Distance"]
                ].itertuples(index=False)
            ],
        )
        n += len(chunk)
        print(f"  flights {n:,}", end="\r")
    conn.commit()
    conn.execute("ANALYZE")
    conn.close()
    print(f"\nbuilt {out} ({out.stat().st_size / 1e6:.0f} MB) in {time.time() - t0:.1f}s")


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--csv-dir", type=Path, default=DEFAULT_CSV)
    ap.add_argument("--out", type=Path, default=OUT)
    args = ap.parse_args()
    build(args.csv_dir, args.out)
