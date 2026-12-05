#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python -m venv .venv
.venv/bin/python -m pip install --disable-pip-version-check -e .
.venv/bin/python -m ui.model_demo.sample_data.build_demo_db --out .travel-demo-data/travelplanner.sqlite
