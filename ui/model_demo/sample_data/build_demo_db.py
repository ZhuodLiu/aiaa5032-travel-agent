"""Build the independent course sample with Python's standard library."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
import tempfile
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[2]))
from common.db import SCHEMA  # noqa: E402

APP_ID = 0x44545256
STATES = {
    "Washington": "District of Columbia",
    "Myrtle Beach": "South Carolina",
    "Santa Ana": "California",
    "Houston": "Texas",
    "Asheville": "North Carolina",
    "Minneapolis": "Minnesota",
}
# Rows 1–10 have the highest ratings. B's next page offers cheaper meals when a budget tightens.
CAFES = (
    ("Marigold Lantern", "Italian", 66),
    ("Blue Loom", "Mexican", 68),
    ("Paper Finch", "Chinese", 70),
    ("Copper Thread", "French", 72),
    ("Mint Compass", "Mediterranean", 74),
    ("Ivory Pencil", "American", 76),
    ("Juniper Kite", "Indian", 78),
    ("Apricot Letter", "Korean", 80),
    ("Folded Crane", "Asian", 82),
    ("Amber Spool", "Middle Eastern", 84),
    ("Little Thimble", "Italian, American", 8),
    ("Poppy Parcel", "Mexican", 10),
    ("Cobalt Button", "Chinese", 12),
    ("Saffron Stamp", "Indian", 14),
    ("Paintbox Noodle", "Korean, Asian", 16),
    ("Lemon Bookmark", "Mediterranean", 18),
)
HOTELS = (
    ("Indigo Folio House", "Private room", 80, 1, "No smoking", 2),
    ("Pencilcase Lodge", "Entire home/apt", 115, 2, "No parties", 4),
    ("Meadowmargin Rooms", "Shared room", 65, 1, "No pets", 1),
    ("Threadbook Flats", "Private room", 95, 1, "No visitors", 3),
)
SIGHTS = (
    "Folded Map Gallery",
    "Lantern Clock Court",
    "Little Ink Garden",
    "Paper Wind Studio",
    "Ribbon Walk",
)
GROUND = (("8 hours 20 mins", 650), ("22 hours 10 mins", 1900), ("14 hours 15 mins", 1050))


def populate(db, manifest):
    db.executescript(SCHEMA)
    db.executemany("INSERT INTO cities VALUES (?,?)", STATES.items())
    for city_number, city in enumerate(STATES, start=1):
        for i, (name, cuisine, price) in enumerate(CAFES):
            row = city_number * 100 + i
            db.execute(
                "INSERT INTO restaurants VALUES (?,?,?,?,?,?,?)",
                (f"restaurant_{row}", row, f"{name} · {city}", city, cuisine, price, round(4.9 - i * 0.1, 1)),
            )
        for i, (name, room_type, price, minimum, rules, occupancy) in enumerate(HOTELS):
            row = city_number * 100 + i
            db.execute(
                "INSERT INTO accommodations VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    f"accommodation_{row}",
                    row,
                    f"{name} · {city}",
                    city,
                    room_type,
                    price,
                    minimum,
                    round(4.8 - i * 0.2, 1),
                    rules,
                    occupancy,
                ),
            )
        for i, name in enumerate(SIGHTS):
            row = city_number * 100 + i
            db.execute(
                "INSERT INTO attractions VALUES (?,?,?,?,?,?,?,?,?)",
                (f"attraction_{row}", row, f"{name} · {city}", city, 0.0, 0.0, "-", "-", "-"),
            )

    flight = 9000000
    for route, (duration, km) in zip(manifest["routes"], GROUND, strict=True):
        first = date.fromisoformat(route["start"])
        last = date.fromisoformat(route["end"])
        for origin, destination in [
            (route["origin"], route["destination"]),
            (route["destination"], route["origin"]),
        ]:
            db.execute("INSERT INTO distances VALUES (?,?,?,?)", (origin, destination, duration, km))
            for offset in range((last - first).days + 1):
                day = (first + timedelta(days=offset)).isoformat()
                for dep, arr, price in [("08:15", "10:35", 120), ("16:20", "18:40", 98)]:
                    flight += 1
                    db.execute(
                        "INSERT INTO flights VALUES (?,?,?,?,?,?,?,?,?)",
                        (
                            f"F{flight}",
                            price,
                            dep,
                            arr,
                            "2 hours 20 mins",
                            day,
                            origin,
                            destination,
                            km * 0.55,
                        ),
                    )
    db.execute(f"PRAGMA application_id = {APP_ID}")
    db.execute(f"PRAGMA user_version = {int(manifest['version'])}")
    db.execute("ANALYZE")


def verify(path, manifest):
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("PRAGMA application_id").fetchone()[0] != APP_ID:
            raise ValueError(f"{path} already contains a different database; choose another destination")
        if db.execute("PRAGMA user_version").fetchone()[0] != manifest["version"]:
            raise ValueError(f"{path} has a different course sample version; choose another destination")
        if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("SQLite integrity check failed")
        for table, expected in manifest["counts"].items():
            if db.execute(f'SELECT count(*) FROM "{table}"').fetchone()[0] != expected:
                raise ValueError(f"Unexpected number of {table} rows")


def build(out):
    manifest = json.loads((HERE / "manifest.json").read_text(encoding="utf-8"))
    canonical = out.parent / "travelplanner.sqlite"
    if canonical.exists() and out.resolve() != canonical.resolve():
        raise ValueError(
            "Choose a separate output directory so sample metadata cannot label another database"
        )
    metadata = out.parent / "sample-data.json"
    if metadata.exists() and json.loads(metadata.read_text(encoding="utf-8")) != manifest:
        raise ValueError(f"{metadata} describes another dataset; choose a separate output directory")
    if out.exists():
        verify(out, manifest)
        if metadata.exists():
            return
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as tempdir:
        if not out.exists():
            staged = Path(tempdir) / "sample.sqlite"
            with closing(sqlite3.connect(staged)) as db, db:
                populate(db, manifest)
            verify(staged, manifest)
            # Link atomically without replacing an existing full database or another builder's output.
            try:
                os.link(staged, out)
            except FileExistsError:
                pass
        verify(out, manifest)
        if not metadata.exists():
            staged_meta = Path(tempdir) / "sample-data.json"
            staged_meta.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
            try:
                os.link(staged_meta, metadata)
            except FileExistsError:
                pass
        if json.loads(metadata.read_text(encoding="utf-8")) != manifest:
            raise ValueError(f"Sample metadata verification failed: {metadata}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path(".travel-demo-data/travelplanner.sqlite"))
    args = parser.parse_args()
    try:
        build(args.out)
    except (OSError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")
    print(f"自编课程演示数据 · {args.out} · {args.out.stat().st_size:,} bytes")
