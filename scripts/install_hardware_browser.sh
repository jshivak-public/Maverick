#!/usr/bin/env sh
set -eu
SCRIPT_DIR=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
REPO_ROOT=$(CDPATH= cd -- "$SCRIPT_DIR/.." && pwd)
python -m pip install -r "$REPO_ROOT/backend/requirements.txt"
python -m playwright install chromium
echo "Hardware evidence browser dependencies installed."
