#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
if [ ! -x ".venv/bin/python" ]; then
  echo "Creating Trade-AI Python environment..."
  python3 -m venv .venv
fi
echo "Installing or updating Trade-AI dependencies..."
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
echo
echo "Starting Trade-AI locally. Keep this Terminal window open while testing."
echo "On this computer: http://127.0.0.1:8000"
echo "On your iPhone, while on the same Wi-Fi, use this computer's local IPv4 address with :8000."
echo "Press Ctrl+C to stop the server."
exec .venv/bin/python -m uvicorn main:app --host 0.0.0.0 --port 8000
