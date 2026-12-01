#!/usr/bin/env bash
# Autostart helper for SkyrimNet local proxies (cloud-stt-proxy :9001 and entity-guardrail-proxy :9002).
#
# Usage:
#   1) Steam Launch Options (recommended if not using systemd):
#        /path/to/launch_with_skyrim.sh %command%
#   2) Foreground supervisor (for systemd --user):
#        /path/to/launch_with_skyrim.sh --foreground
#   3) One-shot background ensure:
#        /path/to/launch_with_skyrim.sh

set -euo pipefail

DEFAULT_SKYRIM_DIR="${HOME}/.local/share/Steam/steamapps/common/Skyrim Special Edition"
SKYRIM_DIR="${SKYRIM_DIR:-$DEFAULT_SKYRIM_DIR}"
TOOLS_DIR="${SKYRIMNET_TOOLS_DIR:-$SKYRIM_DIR/Data/SKSE/Plugins/SkyrimNet/tools}"
LOG_DIR="${XDG_RUNTIME_DIR:-/tmp}/skyrimnet-proxies"
mkdir -p "$LOG_DIR"

STT_PORT="${STT_PROXY_PORT:-9001}"
GUARD_PORT="${GUARDRAIL_PORT:-9002}"

_port_healthy() {
  local port="$1"
  python3 - "$port" <<'PY' >/dev/null 2>&1
import sys, urllib.request
port = int(sys.argv[1])
with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=1.5) as r:
    sys.exit(0 if r.status == 200 else 1)
PY
}

_wait_health() {
  local name="$1"
  local port="$2"
  for _ in $(seq 1 30); do
    if _port_healthy "$port"; then
      return 0
    fi
    sleep 0.2
  done
  echo "[skyrimnet-autostart] WARNING: $name on port $port did not become healthy in time" >&2
  return 1
}

STARTED_PIDS=()

_pid_matches() {
  local pid="$1"
  local pat="$2"
  [[ -n "$pid" ]] && kill -0 "$pid" 2>/dev/null && tr '\0' ' ' < "/proc/${pid}/cmdline" 2>/dev/null | grep -q "$pat"
}

_stop_stale_foreground_services() {
  local pat
  for pat in \
    "$TOOLS_DIR/cloud-stt-proxy/" \
    "$TOOLS_DIR/entity-guardrail-proxy/proxy.py" \
    "skylive_skyrimnet_bridge.py"
  do
    pkill -TERM -f "$pat" 2>/dev/null || true
  done
  sleep 0.4
  for pat in \
    "$TOOLS_DIR/cloud-stt-proxy/" \
    "$TOOLS_DIR/entity-guardrail-proxy/proxy.py" \
    "skylive_skyrimnet_bridge.py"
  do
    pkill -KILL -f "$pat" 2>/dev/null || true
  done
}

_start_proxies() {
  local force_fresh="${1:-0}"
  local stt_script="$TOOLS_DIR/cloud-stt-proxy/run_stt_proxy.sh"
  local guard_script="$TOOLS_DIR/entity-guardrail-proxy/run_guardrail_proxy.sh"
  local bridge_script="$TOOLS_DIR/skylive-bridge/run_skylive_bridge.sh"
  local bridge_pid_file="$LOG_DIR/skylive-bridge.pid"

  if [[ "$force_fresh" -eq 1 ]]; then
    _stop_stale_foreground_services
  fi

  if [[ -x "$stt_script" ]]; then
    if [[ "$force_fresh" -eq 1 ]] || ! _port_healthy "$STT_PORT"; then
      bash "$stt_script" > "$LOG_DIR/cloud-stt-proxy.log" 2>&1 &
      STARTED_PIDS+=($!)
      _wait_health "cloud-stt-proxy" "$STT_PORT" || true
    fi
  else
    echo "[skyrimnet-autostart] INFO: $stt_script not found/executable, skipping" >&2
  fi

  if [[ -x "$guard_script" ]]; then
    if [[ "$force_fresh" -eq 1 ]] || ! _port_healthy "$GUARD_PORT"; then
      bash "$guard_script" > "$LOG_DIR/entity-guardrail-proxy.log" 2>&1 &
      STARTED_PIDS+=($!)
      _wait_health "entity-guardrail-proxy" "$GUARD_PORT" || true
    fi
  else
    echo "[skyrimnet-autostart] INFO: $guard_script not found/executable, skipping" >&2
  fi

  if [[ -x "$bridge_script" ]]; then
    local bridge_running=0
    if [[ "$force_fresh" -eq 0 && -f "$bridge_pid_file" ]]; then
      local existing_pid
      existing_pid="$(cat "$bridge_pid_file" 2>/dev/null || true)"
      if _pid_matches "$existing_pid" "skylive_skyrimnet_bridge.py"; then
        bridge_running=1
      fi
    fi
    if [[ "$bridge_running" -eq 0 ]]; then
      bash "$bridge_script" > "$LOG_DIR/skylive-bridge.log" 2>&1 &
      local bpid=$!
      echo "$bpid" > "$bridge_pid_file"
      STARTED_PIDS+=("$bpid")
    fi
  else
    echo "[skyrimnet-autostart] INFO: $bridge_script not found/executable, skipping" >&2
  fi
}

if [[ "${1:-}" == "--foreground" ]]; then
  _cleanup() {
    for pid in "${STARTED_PIDS[@]}"; do
      kill "$pid" 2>/dev/null || true
    done
    rm -f "$LOG_DIR/skylive-bridge.pid"
  }
  trap _cleanup EXIT INT TERM
  _start_proxies 1
  if [[ ${#STARTED_PIDS[@]} -eq 0 ]]; then
    echo "[skyrimnet-autostart] ERROR: no proxy/bridge scripts could be started." >&2
    exit 1
  fi
  rc=0
  wait -n "${STARTED_PIDS[@]}" || rc=$?
  exit "$rc"
fi

_start_proxies

if [[ $# -gt 0 ]]; then
  exec "$@"
fi
