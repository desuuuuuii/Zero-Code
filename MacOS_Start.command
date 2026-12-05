#!/bin/bash
cd "$(dirname "$0")"

if [ -n "$1" ]; then
  export ZEROCODE_WORKSPACE="$1"
elif [ -z "$ZEROCODE_WORKSPACE" ]; then
  export ZEROCODE_WORKSPACE="$(cd .. && pwd)"
fi

if ! command -v python3 >/dev/null 2>&1; then
  echo "[ZeroCode] python3 not found. Please install Python 3.9+."
  exit 1
fi

if ! python3 -c "import websockets" >/dev/null 2>&1; then
  echo "[ZeroCode] Installing websockets..."
  python3 -m pip install --user websockets
fi

echo "[ZeroCode] Starting bridge on ws://127.0.0.1:17614 ..."
python3 "$(pwd)/bridge.py"
