#!/usr/bin/env python3
"""SkyLive Stage 5: Assemble standalone MO2/Vortex-compatible deployment bundle."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from skyrimnet_memory_reset import ensure_safe_target_db  # noqa: E402
from sync_entity_graph import clone_sqlite_db  # noqa: E402


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def render_deployment_ini() -> str:
    return (
        "[General]\n"
        "fOnlineRadius=8192.0\n"
        "fOfflineRadius=10240.0\n"
        "fTimeScale=16.0\n"
        "uMaxMaterializationsPerPump=6\n"
        "uMaxTicksPerPump=24\n"
        "uWorkerPollMs=250\n\n"
        "[Paths]\n"
        "sDataDir=Data/SKSE/Plugins/SkyLive/data\n"
        "sConfigDir=Data/SKSE/Plugins/SkyLive/configs\n"
        "sWorldgenSklvPath=Data/SKSE/Plugins/SkyLive/worldgen_state.sklv\n"
        "sSandboxManifestPath=Data/SKSE/Plugins/SkyLive/skylive_sandbox_manifest.json\n\n"
        "[Notifications]\n"
        "bEnableHudNotifications=1\n\n"
        "[SkyrimNetBridge]\n"
        "sRuntimeEventLogPath=Data/SKSE/Plugins/SkyLive/runtime/runtime_events.jsonl\n"
        "sLiveStateJsonPath=Data/SKSE/Plugins/SkyLive/runtime/live_world_state.json\n"
        "uLiveStateExportIntervalTicks=24\n\n"
        "[StatueEntities]\n"
        "bEnableStatueProximity=1\n"
        "fStatueProximityRadius=140.0\n"
        "fStatueExitRadius=175.0\n"
        "sSkyrimNetEntitiesDir=Data/SKSE/Plugins/SkyrimNet/overlay/entities\n\n"
        "[PatronVoice]\n"
        "bEnablePatronVoice=1\n"
        "bAllowInitOnExistingSave=1\n"
        "fPatronSolitudeRadius=1600.0\n"
        "fPatronInterruptNpcRadius=850.0\n"
        "uPatronWhisperMinMinutes=25\n"
        "uPatronWhisperMaxMinutes=45\n"
        "uPatronAnchorCooldownMinutes=12\n"
        "uPatronDialogWindowSeconds=90\n"
        "uPatronWintersunGraceSeconds=20\n"
        "bPatronAnswerSolitudeSpeech=1\n"
        "sPatronEffectNormal=player_thought_effect\n"
        "sPatronEffectApostate=ghost\n"
    )


def render_bridge_launcher() -> str:
    return """#!/usr/bin/env bash
set -euo pipefail

SKYRIM_DIR="${SKYRIM_DIR:-$HOME/.local/share/Steam/steamapps/common/Skyrim Special Edition}"
BRIDGE_PY="${BRIDGE_PY:-$SKYRIM_DIR/src/skylive/tools/skylive_skyrimnet_bridge.py}"
STAGE_DIR="${STAGE_DIR:-$SKYRIM_DIR/src/skylive/output/stage5}"
INTERVAL="${SKYLIVE_BRIDGE_INTERVAL:-2.0}"

ARGS=(
  --stage-dir "$STAGE_DIR"
  --event-log "${EVENT_LOG:-$STAGE_DIR/runtime/runtime_events.jsonl}"
  --live-state "${LIVE_STATE:-$STAGE_DIR/runtime/live_world_state.json}"
  --snapshot "${SNAPSHOT:-$SKYRIM_DIR/src/skylive/output/worldgen_snapshot.json}"
  --world-graph "${WORLD_GRAPH:-$SKYRIM_DIR/src/skylive/data/world_graph.json}"
  --graph-db "${GRAPH_DB:-$STAGE_DIR/entity_graph_skylive.db}"
  --fallback-graph-db "$SKYRIM_DIR/src/skylive/output/stage2/entity_graph_skylive.db"
  --sandbox-manifest "${SANDBOX_MANIFEST:-$SKYRIM_DIR/Data/SKSE/Plugins/SkyLive/skylive_sandbox_manifest.json}"
  --watch
  --interval "$INTERVAL"
)

if [[ -n "${SKYRIMNET_DB:-}" ]]; then
  ARGS+=(--skyrimnet-db "$SKYRIMNET_DB")
fi

exec python3 "$BRIDGE_PY" "${ARGS[@]}" "$@"
"""


def render_readme_install_ru() -> str:
    return """# SkyLive — руководство по сборке и подключению (Stage 5)

Этот пакет подготовлен в изолированном каталоге `src/skylive/output/stage5/SkyLive_ModBundle/` без изменения рабочей папки `Data/`.

## Состав пакета
- `Data/SkyLiveSandbox.esp` — ESP-плагин с 300 слотами мигрантов, `SkyLive_HoldingCell` и AI-пакетами.
- `Data/SKSE/Plugins/SkyLiveSKSE.ini` — конфигурация runtime-моста (включая `[SkyrimNetBridge]`).
- `Data/SKSE/Plugins/SkyLive/` — бинарное состояние 10-летнего World-Gen (`worldgen_state.sklv`), `skylive_sandbox_manifest.json`, `configs/` и `data/`.
- `Data/SKSE/Plugins/SkyPatcher/npc/SkyLive/` — русификация живых мигрантов (`90_...`), снятие `Essential` (`91_...`), статичные уровни (`92_...`), имена новых жителей (`93_...`) и перенос внешности (`95_...`).
- `Data/SKSE/Plugins/SkyrimNet/library/skylive.worldgen/` — русские `.prompt`-карточки всех NPC и живые модули `0135_skylive_world_context.prompt` и `0136_skylive_live_rumors.prompt`.
- `Data/SKSE/Plugins/SkyrimNet/tools/entity-guardrail-proxy/entity_graph_skylive.db` — синхронизированный граф сущностей с живыми смертями, кровной враждой и слухами.
- `tools/content_registry_patch.json` — фрагмент регистрации бандла для `SkyrimNet/content-registry.json`.
- `tools/run_skylive_bridge.sh` — запуск runtime-демона синхронизации SkyLive <-> SkyrimNet.

## Порядок установки
1. **Сборка `SkyLiveSKSE.dll` (Win64)**:
   В среде с установленными `vcpkg` (`commonlibsse-ng`, триплет `x64-windows-static-md`), `clang-cl` и `xwin` выполните:
   ```bash
   bash src/skylive/tools/build_win64_skse.sh
   ```
   Скопируйте собранный `src/skylive/build-win64/skse_plugin/SkyLiveSKSE.dll` в `Data/SKSE/Plugins/SkyLiveSKSE.dll`.
2. **Установка модового пакета**:
   Подключите содержимое `SkyLive_ModBundle/Data/` как отдельный мод в MO2/Vortex и активируйте `SkyLiveSandbox.esp` после базовых мастер-файлов.
3. **Регистрация бандла в SkyrimNet**:
   Добавьте запись `"skylive.worldgen"` из `tools/content_registry_patch.json` в `Data/SKSE/Plugins/SkyrimNet/content-registry.json` (в блок `plugins` и в список `priority`).
4. **Граф сущностей (`entity-guardrail-proxy`) и живой мост**:
   - Запустите `entity-guardrail-proxy` с аргументом `--graph-db Data/SKSE/Plugins/SkyrimNet/tools/entity-guardrail-proxy/entity_graph_skylive.db`.
   - Запустите живой мост:
     ```bash
     bash tools/run_skylive_bridge.sh
     ```
   (Чтобы разрешить мосту напрямую обновлять файлы внутри `Data/`, передайте `--allow-live-data` явно после резервного копирования.)
"""


def package_mod_bundle(
    *,
    stage5_dir: Path,
    stage3_dir: Path,
    worldgen_sklv: Path,
    configs_dir: Path,
    data_dir: Path,
    bundle_out_dir: Path | None = None,
    allow_live_data: bool = False,
) -> dict[str, Any]:
    """Assemble `SkyLive_ModBundle` cleanly inside `stage5_dir` (never modifies live Data/)."""
    dst_root = bundle_out_dir or (stage5_dir / "SkyLive_ModBundle")
    ensure_safe_target_db(dst_root, allow_live_data=allow_live_data)

    if dst_root.exists():
        shutil.rmtree(dst_root)

    dst_data = dst_root / "Data"
    dst_skse_plugins = dst_data / "SKSE" / "Plugins"
    dst_skylive = dst_skse_plugins / "SkyLive"
    dst_sp = dst_skse_plugins / "SkyPatcher" / "npc" / "SkyLive"
    dst_sn_lib = dst_skse_plugins / "SkyrimNet" / "library" / "skylive.worldgen"
    dst_guard_dir = dst_skse_plugins / "SkyrimNet" / "tools" / "entity-guardrail-proxy"
    dst_tools = dst_root / "tools"

    dst_skylive.mkdir(parents=True, exist_ok=True)
    (dst_skylive / "runtime").mkdir(parents=True, exist_ok=True)
    (dst_skylive / "runtime" / ".keep").write_text("", encoding="utf-8")
    dst_sp.mkdir(parents=True, exist_ok=True)
    dst_guard_dir.mkdir(parents=True, exist_ok=True)
    dst_tools.mkdir(parents=True, exist_ok=True)

    # 1. Stage 3 ESP & manifest & Stage 4 INI
    esp_src = stage3_dir / "SkyLiveSandbox.esp"
    if not esp_src.is_file():
        raise FileNotFoundError(f"Missing Stage 3 ESP: {esp_src}")
    shutil.copy2(esp_src, dst_data / "SkyLiveSandbox.esp")

    manifest_src = stage3_dir / "skylive_sandbox_manifest.json"
    if not manifest_src.is_file():
        raise FileNotFoundError(f"Missing Stage 3 manifest: {manifest_src}")
    shutil.copy2(manifest_src, dst_skylive / "skylive_sandbox_manifest.json")

    if not worldgen_sklv.is_file():
        raise FileNotFoundError(f"Missing worldgen_state.sklv: {worldgen_sklv}")
    shutil.copy2(worldgen_sklv, dst_skylive / "worldgen_state.sklv")

    (dst_skse_plugins / "SkyLiveSKSE.ini").write_text(
        render_deployment_ini(), encoding="utf-8", newline="\n"
    )

    repo_root = TOOLS_DIR.parent.parent.parent
    dll_cands = [
        repo_root / "src" / "skylive" / "build-win64" / "skse_plugin" / "SkyLiveSKSE.dll",
        repo_root / "Data" / "SKSE" / "Plugins" / "SkyLiveSKSE.dll",
    ]
    for dll_src in dll_cands:
        if dll_src.is_file():
            shutil.copy2(dll_src, dst_skse_plugins / "SkyLiveSKSE.dll")
            break

    sight_psc = repo_root / "Data" / "Source" / "scripts" / "SkyLiveSight.psc"
    sight_pex = repo_root / "Data" / "scripts" / "SkyLiveSight.pex"
    if sight_psc.is_file():
        (dst_data / "Source" / "scripts").mkdir(parents=True, exist_ok=True)
        shutil.copy2(sight_psc, dst_data / "Source" / "scripts" / "SkyLiveSight.psc")
    if sight_pex.is_file():
        (dst_data / "scripts").mkdir(parents=True, exist_ok=True)
        shutil.copy2(sight_pex, dst_data / "scripts" / "SkyLiveSight.pex")

    plugin_cfg_src = repo_root / "Data" / "SKSE" / "Plugins" / "SkyrimNet" / "config" / "plugins" / "SkyLive"
    if plugin_cfg_src.is_dir():
        plugin_cfg_dst = dst_skse_plugins / "SkyrimNet" / "config" / "plugins" / "SkyLive"
        plugin_cfg_dst.mkdir(parents=True, exist_ok=True)
        for fname in ("manifest.yaml", "settings.yaml"):
            fp = plugin_cfg_src / fname
            if fp.is_file():
                shutil.copy2(fp, plugin_cfg_dst / fname)

    autostart_src = repo_root / "Data" / "SKSE" / "Plugins" / "SkyrimNet" / "tools" / "autostart"
    if autostart_src.is_dir():
        shutil.copytree(autostart_src, dst_skse_plugins / "SkyrimNet" / "tools" / "autostart", dirs_exist_ok=True)

    shutil.copytree(configs_dir, dst_skylive / "configs")
    shutil.copytree(data_dir, dst_skylive / "data")

    # 2. SkyPatcher INIs (live 90 from Stage 5 if available, 91 & 92 from Stage 3)
    s5_ini90 = stage5_dir / "skypatcher" / "90_skylive_migrants_ru_names.ini"
    s3_sp_dir = stage3_dir / "skypatcher" / "npc" / "SkyLive"
    ini90_src = s5_ini90 if s5_ini90.is_file() else (s3_sp_dir / "90_skylive_migrants_ru_names.ini")
    shutil.copy2(ini90_src, dst_sp / "90_skylive_migrants_ru_names.ini")
    for name in ("91_skylive_no_essential.ini", "92_skylive_delevel_static_levels.ini"):
        shutil.copy2(s3_sp_dir / name, dst_sp / name)
    for opt_name in ("93_skylive_residents_ru_names.ini", "95_skylive_resident_visuals.ini"):
        opt_src = s3_sp_dir / opt_name
        if opt_src.is_file():
            shutil.copy2(opt_src, dst_sp / opt_name)

    # 3. SkyrimNet bundle (`skylive.worldgen`)
    s5_bundle = stage5_dir / "skylive_skyrimnet_bundle"
    if not s5_bundle.is_dir():
        raise FileNotFoundError(f"Missing Stage 5 SkyrimNet bundle: {s5_bundle}")
    shutil.copytree(s5_bundle, dst_sn_lib)

    # 4. Synced entity_graph_skylive.db (clean checkpointed clone)
    s5_graph_db = stage5_dir / "entity_graph_skylive.db"
    if not s5_graph_db.is_file():
        raise FileNotFoundError(f"Missing Stage 5 synced graph DB: {s5_graph_db}")
    clone_sqlite_db(s5_graph_db, dst_guard_dir / "entity_graph_skylive.db")

    # 5. Helper tools & README
    launcher_path = dst_tools / "run_skylive_bridge.sh"
    launcher_path.write_text(render_bridge_launcher(), encoding="utf-8", newline="\n")
    os.chmod(launcher_path, 0o755)

    reg_patch = {
        "plugins_entry": {
            "skylive.worldgen": {
                "enabled": True,
                "enabled_explicit": True,
                "source": "local",
            }
        },
        "priority_hint": [
            "skylive.worldgen",
            "skyrimnet.ru",
        ],
    }
    (dst_tools / "content_registry_patch.json").write_text(
        json.dumps(reg_patch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (dst_root / "README_INSTALL_RU.md").write_text(
        render_readme_install_ru(), encoding="utf-8", newline="\n"
    )

    # 6. Inventory + SHA-256 verification manifest
    all_files = [p for p in dst_root.rglob("*") if p.is_file()]
    total_bytes = sum(p.stat().st_size for p in all_files)
    prompt_cards = list((dst_sn_lib / "prompts" / "characters").glob("*.prompt"))
    key_paths = [
        "Data/SkyLiveSandbox.esp",
        "Data/SKSE/Plugins/SkyLiveSKSE.ini",
        "Data/SKSE/Plugins/SkyLive/worldgen_state.sklv",
        "Data/SKSE/Plugins/SkyLive/skylive_sandbox_manifest.json",
        "Data/SKSE/Plugins/SkyrimNet/tools/entity-guardrail-proxy/entity_graph_skylive.db",
        "Data/SKSE/Plugins/SkyrimNet/library/skylive.worldgen/prompts/submodules/character_bio/0135_skylive_world_context.prompt",
        "Data/SKSE/Plugins/SkyrimNet/library/skylive.worldgen/prompts/submodules/character_bio/0136_skylive_live_rumors.prompt",
    ]
    hashes: dict[str, dict[str, Any]] = {}
    for rel in key_paths:
        fp = dst_root / rel
        hashes[rel] = {
            "bytes": fp.stat().st_size,
            "sha256": sha256_file(fp),
        }

    manifest_out = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "bundle_root": str(dst_root),
        "total_files": len(all_files),
        "total_bytes": total_bytes,
        "prompt_card_count": len(prompt_cards),
        "skypatcher_inis": sorted(p.name for p in dst_sp.glob("*.ini")),
        "key_files": hashes,
    }
    (dst_root / "manifest_stage5.json").write_text(
        json.dumps(manifest_out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return manifest_out


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Package SkyLive Stage 5 MO2/Vortex mod bundle")
    p.add_argument("--stage5-dir", default="src/skylive/output/stage5")
    p.add_argument("--stage3-dir", default="src/skylive/output/stage3")
    p.add_argument("--worldgen-sklv", default="src/skylive/output/worldgen_state.sklv")
    p.add_argument("--configs-dir", default="src/skylive/configs")
    p.add_argument("--data-dir", default="src/skylive/data")
    p.add_argument("--bundle-out", default="")
    p.add_argument("--allow-live-data", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    rep = package_mod_bundle(
        stage5_dir=Path(args.stage5_dir),
        stage3_dir=Path(args.stage3_dir),
        worldgen_sklv=Path(args.worldgen_sklv),
        configs_dir=Path(args.configs_dir),
        data_dir=Path(args.data_dir),
        bundle_out_dir=Path(args.bundle_out) if args.bundle_out else None,
        allow_live_data=bool(args.allow_live_data),
    )
    print(
        f"SkyLive ModBundle packaged: files={rep['total_files']} | bytes={rep['total_bytes']} | "
        f"prompt_cards={rep['prompt_card_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
