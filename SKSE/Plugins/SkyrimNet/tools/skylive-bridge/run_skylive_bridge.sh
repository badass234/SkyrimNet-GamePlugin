#!/usr/bin/env bash
# SkyLive — Живой мост слухов (динамическая синхронизация с SkyrimNet и entity-guardrail-proxy)
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKYRIM_DIR="${SKYRIM_DIR:-$(cd "$SCRIPT_DIR/../../../../../.." && pwd)}"
BRIDGE_PY="${BRIDGE_PY:-$SKYRIM_DIR/src/skylive/tools/skylive_skyrimnet_bridge.py}"
INTERVAL="${SKYLIVE_BRIDGE_INTERVAL:-2.0}"
GUARD_PORT="${GUARDRAIL_PORT:-9002}"

exec python3 "$BRIDGE_PY" \
  --allow-live-data \
  --stage-dir "$SKYRIM_DIR/Data/SKSE/Plugins/SkyLive/runtime" \
  --event-log "$SKYRIM_DIR/Data/SKSE/Plugins/SkyLive/runtime/runtime_events.jsonl" \
  --live-state "$SKYRIM_DIR/Data/SKSE/Plugins/SkyLive/runtime/live_world_state.json" \
  --snapshot "$SKYRIM_DIR/src/skylive/output/worldgen_snapshot.json" \
  --world-graph "$SKYRIM_DIR/Data/SKSE/Plugins/SkyLive/data/world_graph.json" \
  --bundle-dir "$SKYRIM_DIR/Data/SKSE/Plugins/SkyrimNet/library/skylive.worldgen" \
  --skypatcher-ini "$SKYRIM_DIR/Data/SKSE/Plugins/SkyPatcher/npc/SkyLive/90_skylive_migrants_ru_names.ini" \
  --manifest-path "$SKYRIM_DIR/Data/SKSE/Plugins/SkyLive/runtime/migrant_manifest.json" \
  --graph-db "$SKYRIM_DIR/Data/SKSE/Plugins/SkyrimNet/tools/entity-guardrail-proxy/entity_graph_skylive.db" \
  --fallback-graph-db "$SKYRIM_DIR/src/skylive/output/stage2/entity_graph_skylive.db" \
  --sandbox-manifest "$SKYRIM_DIR/Data/SKSE/Plugins/SkyLive/skylive_sandbox_manifest.json" \
  --watch-skyrimnet-dir "$SKYRIM_DIR/Data/SKSE/Plugins/SkyrimNet/data" \
  --proxy-reload-url "http://127.0.0.1:${GUARD_PORT}/graph/reload" \
  --watch \
  --interval "$INTERVAL" \
  "$@"
