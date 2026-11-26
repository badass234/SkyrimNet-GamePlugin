#!/usr/bin/env python3
"""SkyLive Stage 2 End-to-End Pipeline Orchestrator."""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import generate_bios  # noqa: E402
import migrant_card_generator  # noqa: E402
import sync_entity_graph  # noqa: E402


def run_stage2_pipeline(args: argparse.Namespace) -> dict[str, Any]:
    t0 = time.perf_counter()
    snapshot_path = Path(args.snapshot)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    # 1. Baseline NPC .prompt bundle + 0135_skylive_world_context.prompt
    bio_args = generate_bios.parse_args(
        [
            "--snapshot",
            str(snapshot_path),
            "--skyrimnet-root",
            str(args.skyrimnet_root),
            "--out-dir",
            str(out_dir),
            "--mode",
            args.mode,
            "--model",
            args.model,
            "--concurrency",
            str(args.concurrency),
            *(["--dry-run-llm"] if args.dry_run_llm else []),
            *(["--force-regen"] if args.force_regen else []),
        ]
    )
    bio_manifest = asyncio.run(generate_bios.run_generation_async(bio_args))

    # 2. Active migrant cards + SkyPatcher INI + reincarnation reset queue
    prev_manifest = out_dir / "migrant_manifest.json"
    migrant_summary = migrant_card_generator.generate_migrants(
        snapshot_path=snapshot_path,
        out_dir=out_dir,
        prev_manifest_path=prev_manifest if prev_manifest.is_file() else None,
    )

    # 3. Safe clone & sync of entity_graph.db -> entity_graph_skylive.db
    target_db = Path(args.target_db) if args.target_db else (out_dir / "entity_graph_skylive.db")
    graph_report = sync_entity_graph.sync_entity_graph(
        snapshot_path=snapshot_path,
        source_db=Path(args.source_db),
        target_db=target_db,
        out_dir=out_dir,
        allow_live_data=args.allow_live_data,
        in_place=False,
    )

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    summary = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "world_date_ru": bio_manifest["world_date_ru"],
        "snapshot": str(snapshot_path),
        "out_dir": str(out_dir),
        "elapsed_ms": round(elapsed_ms, 2),
        "baseline_cards": bio_manifest["total_cards"],
        "indexed_skyrimnet_cards": bio_manifest["indexed_skyrimnet_cards"],
        "bio_source_counts": bio_manifest["source_counts"],
        "active_living_migrants": migrant_summary["active_living_migrants"],
        "migrant_reincarnations": migrant_summary["reincarnations_detected"],
        "entity_graph_nodes": graph_report["nodes_total"],
        "entity_graph_edges": graph_report["edges_total"],
        "skylive_edges_written": graph_report["skylive_edges_written"],
    }
    (out_dir / "stage2_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Run full SkyLive Stage 2 generation & graph sync pipeline")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument("--skyrimnet-root", default="Data/SKSE/Plugins/SkyrimNet")
    p.add_argument(
        "--source-db",
        default="Data/SKSE/Plugins/SkyrimNet/tools/entity-guardrail-proxy/entity_graph.db",
    )
    p.add_argument("--target-db", default="")
    p.add_argument("--out-dir", default="src/skylive/output/stage2")
    p.add_argument("--mode", choices=["deterministic", "llm"], default="deterministic")
    p.add_argument("--dry-run-llm", action="store_true")
    p.add_argument("--model", default="google/gemini-2.5-flash")
    p.add_argument("--concurrency", type=int, default=8)
    p.add_argument("--force-regen", action="store_true")
    p.add_argument("--allow-live-data", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    summary = run_stage2_pipeline(args)
    print(
        f"Stage 2 complete ({summary['elapsed_ms']}ms): "
        f"baseline_cards={summary['baseline_cards']}, "
        f"active_migrants={summary['active_living_migrants']}, "
        f"graph_nodes={summary['entity_graph_nodes']}, "
        f"graph_edges={summary['entity_graph_edges']} "
        f"(+{summary['skylive_edges_written']} skylive)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
