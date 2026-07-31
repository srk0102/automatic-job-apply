#!/usr/bin/env bash
# macOS / Linux
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
source .venv/bin/activate
pip install -q -r requirements.txt
python -m playwright install chromium --with-deps 2>/dev/null || python -m playwright install chromium
python -m app.server
