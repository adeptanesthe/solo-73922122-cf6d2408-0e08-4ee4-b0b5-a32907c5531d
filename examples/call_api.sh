#!/usr/bin/env bash
# Directly callable local curl example.
# Usage:
#   ./examples/call_api.sh                 # posts to http://127.0.0.1:8000
#   BASE_URL=http://localhost:8000 ./examples/call_api.sh
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

echo ">> GET  ${BASE_URL}/health"
curl -fsS "${BASE_URL}/health"
echo
echo ">> POST ${BASE_URL}/api/v1/backtest"
curl -fsS -X POST "${BASE_URL}/api/v1/backtest?daily_basis=calendar" \
  -H 'Content-Type: application/json' \
  --data-binary "@${HERE}/request.json" \
  | python3 -m json.tool
