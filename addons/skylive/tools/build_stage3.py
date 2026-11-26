#!/usr/bin/env python3
"""Stage 3 End-to-End Pipeline Orchestrator: SkyLiveSandbox.esp + SkyPatcher Bundle."""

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

from build_sandbox_esp import build_sandbox_esp  # noqa: E402
from generate_stage3_patches import generate_stage3_patches  # noqa: E402
from tes5_writer import validate_plugin_binary  # noqa: E402


def run_stage3_pipeline(args: argparse.Namespace) -> dict[str, Any]:
    t0 = time.perf_counter()
    data_dir = Path(args.data_dir)
    snapshot_path = Path(args.snapshot)
    npcs_json = Path(args.npcs_json)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    esp_path = out_dir / "SkyLiveSandbox.esp"
    esp_report = build_sandbox_esp(
        data_dir=data_dir,
        out_esp=esp_path,
        snapshot_path=snapshot_path,
        allow_live_data=args.allow_live_data,
        npcs_json_path=npcs_json,
    )

    manifest = generate_stage3_patches(
        npcs_json_path=npcs_json,
        snapshot_path=snapshot_path,
        out_dir=out_dir,
        esp_report=esp_report,
        data_dir=data_dir,
        allow_live_data=args.allow_live_data,
    )

    # Copy Stage 2's active migrant Russian names INI into complete SkyPatcher drop-in folder
    stage2_migrant_ini = Path(args.stage2_dir) / "skypatcher" / "90_skylive_migrants_ru_names.ini"
    migrant_ini_copied = False
    if stage2_migrant_ini.is_file():
        dst_ini = out_dir / "skypatcher" / "npc" / "SkyLive" / "90_skylive_migrants_ru_names.ini"
        dst_ini.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(stage2_migrant_ini, dst_ini)
        migrant_ini_copied = True

    validation = validate_plugin_binary(esp_path)
    elapsed_ms = (time.perf_counter() - t0) * 1000.0

    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "elapsed_ms": round(elapsed_ms, 2),
        "esp_path": str(esp_path),
        "esp_bytes": validation["bytes"],
        "esp_version": validation["tes4_version"],
        "masters": validation["masters"],
        "hedr_num_records": validation["hedr_num_records"],
        "records_count": validation["records_count"],
        "grups_count": validation["grups_count"],
        "record_type_counts": {k: len(v) for k, v in validation["records_by_type"].items()},
        "baseline_npc_rules": manifest["baseline_npc_count"],
        "resident_replacements": len(manifest.get("resident_replacements", [])),
        "banish_stock_refs": len(manifest.get("banish_stock_refs", [])),
        "static_level_range": manifest["static_level_range"],
        "migrant_names_ini_copied": migrant_ini_copied,
    }
    (out_dir / "stage3_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Build complete Stage 3 SkyLiveSandbox.esp + SkyPatcher output")
    p.add_argument("--data-dir", default="Data")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument("--npcs-json", default="src/skylive/data/npcs.json")
    p.add_argument("--stage2-dir", default="src/skylive/output/stage2")
    p.add_argument("--out-dir", default="src/skylive/output/stage3")
    p.add_argument("--allow-live-data", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = run_stage3_pipeline(args)
    print(
        f"Stage 3 complete ({summary['elapsed_ms']}ms): "
        f"{summary['esp_path']} ({summary['esp_bytes']} bytes, "
        f"recs={summary['records_count']}, grups={summary['grups_count']}), "
        f"types={summary['record_type_counts']}, "
        f"skypatcher_baseline={summary['baseline_npc_rules']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
