#!/usr/bin/env bash
# Clone the upstream repositories at pinned commits into third_party/ (git-ignored).
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p third_party

clone() {  # repo  commit
  local name; name=$(basename "$1")
  if [ -d "third_party/$name/.git" ]; then echo "third_party/$name exists, skipping"; return; fi
  git clone --filter=blob:none "https://github.com/$1.git" "third_party/$name"
  git -C "third_party/$name" checkout --quiet "$2"
}

clone OSU-NLP-Group/TravelPlanner        e52c87f   # MIT
clone yih301/LLM_Formal_Travel_Planner   a474655   # no LICENSE file: reference only
clone juhyunohh/FlexTravelBench          5c3c107   # no LICENSE file: reference only

echo "next: .venv/bin/python scripts/download_db.py && .venv/bin/python scripts/build_db.py"
