#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKYNET_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"

exec python3 "$SCRIPT_DIR/server.py" \
  --host 127.0.0.1 \
  --port 9001 \
  --provider openrouter \
  --model google/gemini-2.5-flash \
  --language ru \
  --openrouter-yaml "$SKYNET_DIR/config/OpenRouter.yaml" \
  --fallback-whisper-url "http://127.0.0.1:9000/v1/audio/transcriptions"
