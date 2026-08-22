@echo off
REM NSQ.GUARD - one-command start.
REM First run pulls the CDSCO feed and builds a demo shelf; later runs skip that.

cd /d "%~dp0"

if not exist "data\nsqguard.db" (
  echo [1/3] First run - fetching CDSCO published data...
  python -W ignore backend\sync.py
  echo [2/3] Building demo pharmacy...
  python -W ignore backend\seed.py
) else (
  echo [1/3] Database found, skipping fetch. Use "Run sync" in the app to refresh.
)

echo [3/3] Starting NSQ.GUARD on http://127.0.0.1:8000
start "" http://127.0.0.1:8000
python -W ignore -m uvicorn main:app --app-dir backend --host 127.0.0.1 --port 8000
