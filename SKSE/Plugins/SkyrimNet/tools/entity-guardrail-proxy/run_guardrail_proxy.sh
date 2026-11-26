#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKYNET_DIR="$(cd "$SCRIPT_DIR/../.." && pwd)"

exec python3 "$SCRIPT_DIR/proxy.py" \
  --host 127.0.0.1 \
  --port 9002 \
  --graph-db "$SCRIPT_DIR/entity_graph_skylive.db" \
  --upstream https://openrouter.ai/api/v1/chat/completions \
  --route openrouter=https://openrouter.ai/api/v1/chat/completions \
  --route deepseek=https://api.deepseek.com/v1/chat/completions \
  --route vertex_gemini=http://127.0.0.1:7861/v1/chat/completions \
  --watch-skyrimnet-dir "$SKYNET_DIR/data" \
  --openrouter-yaml "$SKYNET_DIR/config/OpenRouter.yaml"
