#!/usr/bin/env python3
"""SkyLive Stage 5 Orchestrator: Build staged live SkyrimNet bridge & MO2/Vortex bundle."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from generate_resident_cards import generate_resident_cards  # noqa: E402
from package_mod_bundle import package_mod_bundle  # noqa: E402
from skyrimnet_memory_reset import (  # noqa: E402
    create_minimal_skyrimnet_db,
    ensure_safe_target_db,
    find_newest_skyrimnet_db,
    purge_reincarnated_slots,
)
from skylive_skyrimnet_bridge import run_bridge_once  # noqa: E402
from sync_entity_graph import clone_sqlite_db  # noqa: E402


def build_stage5(
    *,
    stage2_dir: Path,
    stage3_dir: Path,
    stage5_dir: Path,
    snapshot_path: Path,
    worldgen_sklv_path: Path,
    world_graph_path: Path,
    configs_dir: Path,
    data_dir: Path,
    skyrimnet_data_dir: Path,
    allow_live_data: bool = False,
) -> dict[str, Any]:
    """Assemble Stage 5 staged runtime workspace, DB clones, prompts, and ModBundle."""
    t0 = time.perf_counter()
    ensure_safe_target_db(stage5_dir, allow_live_data=allow_live_data)
    stage5_dir.mkdir(parents=True, exist_ok=True)
    (stage5_dir / "runtime").mkdir(parents=True, exist_ok=True)
    (stage5_dir / "skypatcher").mkdir(parents=True, exist_ok=True)

    # 1. Stage bundle & manifests from Stage 2 without modifying Stage 2 in-place
    src_bundle = stage2_dir / "skylive_skyrimnet_bundle"
    dst_bundle = stage5_dir / "skylive_skyrimnet_bundle"
    if not src_bundle.is_dir():
        raise FileNotFoundError(f"Stage 2 bundle missing: {src_bundle}")
    if dst_bundle.exists():
        shutil.rmtree(dst_bundle)
    shutil.copytree(src_bundle, dst_bundle)

    shutil.copy2(stage2_dir / "migrant_manifest.json", stage5_dir / "migrant_manifest.json")
    s2_ini90 = stage2_dir / "skypatcher" / "90_skylive_migrants_ru_names.ini"
    if s2_ini90.is_file():
        shutil.copy2(s2_ini90, stage5_dir / "skypatcher" / "90_skylive_migrants_ru_names.ini")

    # 2. Clone Stage 2 synced entity_graph_skylive.db
    src_graph_db = stage2_dir / "entity_graph_skylive.db"
    dst_graph_db = stage5_dir / "entity_graph_skylive.db"
    clone_sqlite_db(src_graph_db, dst_graph_db)

    # 3. Read-only clone of newest SkyrimNet-*.db into staged directory (never write inside Data/)
    src_sn_db = find_newest_skyrimnet_db(skyrimnet_data_dir)
    staged_sn_db = stage5_dir / "skyrimnet_db_staged" / "SkyrimNet_skylive_staged.db"
    if src_sn_db is not None:
        clone_sqlite_db(src_sn_db, staged_sn_db)
    else:
        create_minimal_skyrimnet_db(staged_sn_db)

    # Consume Stage 2 offline reincarnation reset queue if non-empty
    s2_queue_path = stage2_dir / "memory_reset_queue.json"
    queue_reset_report: dict[str, Any] = {"slots_processed": 0, "memories_deleted": 0}
    if s2_queue_path.is_file():
        try:
            q_raw = json.loads(s2_queue_path.read_text(encoding="utf-8"))
            q_events = q_raw.get("events", []) if isinstance(q_raw, dict) else []
            if q_events:
                queue_reset_report = purge_reincarnated_slots(
                    staged_sn_db, q_events, allow_live_data=allow_live_data
                )
        except (OSError, json.JSONDecodeError):
            pass

    # 4. Run live SkyrimNet bridge pass (bootstraps 0135 + 0136 & applies any existing runtime JSONL)
    runtime_log = stage5_dir / "runtime" / "runtime_events.jsonl"
    live_state = stage5_dir / "runtime" / "live_world_state.json"
    bridge_res = run_bridge_once(
        event_log_path=runtime_log,
        live_state_path=live_state,
        snapshot_path=snapshot_path,
        world_graph_path=world_graph_path,
        stage_dir=stage5_dir,
        graph_db_path=dst_graph_db,
        fallback_graph_db_path=src_graph_db,
        skyrimnet_db_path=staged_sn_db,
        source_skyrimnet_db_path=src_sn_db,
        allow_live_data=allow_live_data,
    )

    # 4b. Generate clean 21+ resident .prompt cards, CSV translations, and graph entries
    sandbox_manifest_path = stage3_dir / "skylive_sandbox_manifest.json"
    resident_cards_res: dict[str, Any] = {}
    if sandbox_manifest_path.is_file():
        resident_cards_res = generate_resident_cards(
            sandbox_manifest_path=sandbox_manifest_path,
            bundle_dir=dst_bundle,
            snapshot_path=snapshot_path if snapshot_path.is_file() else None,
            migrant_manifest_path=stage5_dir / "migrant_manifest.json",
            graph_db_path=dst_graph_db,
            allow_live_data=allow_live_data,
        )

    # 5. Package clean MO2/Vortex ModBundle
    pkg_rep = package_mod_bundle(
        stage5_dir=stage5_dir,
        stage3_dir=stage3_dir,
        worldgen_sklv=worldgen_sklv_path,
        configs_dir=configs_dir,
        data_dir=data_dir,
        allow_live_data=allow_live_data,
    )

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
        "stage5_dir": str(stage5_dir),
        "source_skyrimnet_db": str(src_sn_db) if src_sn_db else "",
        "staged_skyrimnet_db": str(staged_sn_db),
        "staged_graph_db": str(dst_graph_db),
        "queue_reset": queue_reset_report,
        "bridge_pass": bridge_res,
        "resident_cards": resident_cards_res,
        "mod_bundle": pkg_rep,
    }
    (stage5_dir / "stage5_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    return summary


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Build SkyLive Stage 5 staged runtime integration & ModBundle")
    p.add_argument("--stage2-dir", default="src/skylive/output/stage2")
    p.add_argument("--stage3-dir", default="src/skylive/output/stage3")
    p.add_argument("--stage5-dir", default="src/skylive/output/stage5")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument("--worldgen-sklv", default="src/skylive/output/worldgen_state.sklv")
    p.add_argument("--world-graph", default="src/skylive/data/world_graph.json")
    p.add_argument("--configs-dir", default="src/skylive/configs")
    p.add_argument("--data-dir", default="src/skylive/data")
    p.add_argument("--skyrimnet-data-dir", default="Data/SKSE/Plugins/SkyrimNet/data")
    p.add_argument("--allow-live-data", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = build_stage5(
        stage2_dir=Path(args.stage2_dir),
        stage3_dir=Path(args.stage3_dir),
        stage5_dir=Path(args.stage5_dir),
        snapshot_path=Path(args.snapshot),
        worldgen_sklv_path=Path(args.worldgen_sklv),
        world_graph_path=Path(args.world_graph),
        configs_dir=Path(args.configs_dir),
        data_dir=Path(args.data_dir),
        skyrimnet_data_dir=Path(args.skyrimnet_data_dir),
        allow_live_data=bool(args.allow_live_data),
    )
    mb = summary["mod_bundle"]
    print(
        f"Stage 5 built in {summary['elapsed_ms']} ms | "
        f"files={mb['total_files']} | prompt_cards={mb['prompt_card_count']} | "
        f"staged_db={Path(summary['staged_skyrimnet_db']).name}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
