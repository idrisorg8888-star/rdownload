#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"

if [ ! -d ".venv" ]; then
  echo "Creating Python virtual environment..."
  python3 -m venv .venv
  ./.venv/bin/pip install --upgrade pip
  ./.venv/bin/pip install -r requirements.txt
fi

PORT="${PORT:-8080}"
echo "Starting RDownload at http://localhost:${PORT}"
exec ./.venv/bin/uvicorn app:app --host 0.0.0.0 --port "${PORT}"
