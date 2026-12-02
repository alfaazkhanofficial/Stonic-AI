#!/usr/bin/env bash
# Runs the REAL Electron app + REAL Python agent under Xvfb (Linux CI). Only the LLM endpoint is a local test double.
set -e; cd "$(dirname "$0")/.."; npm run build >/dev/null
export STONIC_DATA_ROOT="$(mktemp -d)/Stonic AI"
xvfb-run -a -s "-screen 0 1920x1080x24" node_modules/.bin/electron --no-sandbox --disable-gpu --disable-dev-shm-usage scripts/e2e-main.cjs
