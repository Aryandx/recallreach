#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
if [ ! -f data/nsqguard.db ]; then
  echo "[1/3] First run - fetching CDSCO published data..."
  python -W ignore backend/sync.py
  echo "[2/3] Building demo pharmacy..."
  python -W ignore backend/seed.py
fi
echo "[3/3] Starting on http://127.0.0.1:8000"
python -W ignore -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000
