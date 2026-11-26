# SkyrimNet Proxies Autostart Helpers

Automatically start both local SkyrimNet proxies whenever your desktop session starts or when launching Skyrim via Steam:

- **`cloud-stt-proxy`** (`http://127.0.0.1:9001/v1/audio/transcriptions`) — cloud speech-to-text via OpenRouter/Gemini with automatic fallback to local Whisper (`127.0.0.1:9000`).
- **`entity-guardrail-proxy`** (`http://127.0.0.1:9002`) — pre-TTS Typed Property Multigraph NPC hallucination repair + live `SkyrimNet-*.db` watcher, supporting multi-upstream routing:
  - `/proxy/openrouter/v1/chat/completions` -> `https://openrouter.ai/api/v1/chat/completions`
  - `/proxy/deepseek/v1/chat/completions` -> `https://api.deepseek.com/v1/chat/completions`
  - `/proxy/vertex_gemini/v1/chat/completions` -> `http://127.0.0.1:7861/v1/chat/completions`

## Option 1: systemd `--user` service (recommended on Linux desktops)

1. Copy `utilities/autostart/`, `utilities/cloud-stt-proxy/`, and `utilities/entity-guardrail-proxy/` into `<SkyrimDir>/Data/SKSE/Plugins/SkyrimNet/tools/`.
2. Install and enable the user service:
   ```bash
   mkdir -p ~/.config/systemd/user
   cp utilities/autostart/skyrimnet-proxies.service ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now skyrimnet-proxies.service
   ```
   *(If you already have an existing desktop autostart script such as `~/.config/autostart/*.desktop`, launch both `run_stt_proxy.sh` and `run_guardrail_proxy.sh` from it instead of running duplicate supervisors.)*

## Option 2: Steam Launch Options wrapper

Set Skyrim Special Edition's Steam Launch Options to:
```text
"/path/to/launch_with_skyrim.sh" %command%
```
Before launching the game, the script checks `/health` on ports `9001` and `9002`, starts any missing proxy in the background, waits for readiness, and executes `%command%`.

## SkyrimNet YAML Endpoints

After verifying `curl http://127.0.0.1:9001/health` and `curl http://127.0.0.1:9002/health` return `200 OK`:

- **`STT.yaml`**:
  ```yaml
  external_whisper:
    api_endpoint: http://127.0.0.1:9001/v1/audio/transcriptions
    model: google/gemini-2.5-flash
  ```
- **`OpenRouter.yaml`** / **`Providers.yaml`**:
  - OpenRouter endpoint: `http://127.0.0.1:9002/proxy/openrouter/v1/chat/completions`
  - DeepSeek endpoint: `http://127.0.0.1:9002/proxy/deepseek/v1/chat/completions`
  - Local Vertex Gemini endpoint: `http://127.0.0.1:9002/proxy/vertex_gemini/v1/chat/completions`

Always keep your real API keys only in environment variables or your local ignored config files (`Data/SKSE/Plugins/SkyrimNet/config/`) — never commit them.
