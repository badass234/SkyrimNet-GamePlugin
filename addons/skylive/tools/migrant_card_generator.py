#!/usr/bin/env python3
"""SkyLive Stage 2: Monthly Migrant .prompt card, SkyPatcher INI, and slot reincarnation generator."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from skylive_bio_common import (  # noqa: E402
    build_deterministic_blocks,
    build_npc_fact_sheet,
    build_snapshot_indexes,
    compute_facts_hash,
    form_hex_suffix,
    form_key_to_skypatcher,
    format_canonical_npc_id,
    render_prompt_card,
    transliterate_to_latin_slug,
    validate_prompt_blocks,
)


def select_latest_migrants_by_slot(npcs: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Group migrant records by lowercase `form_key` and keep highest `(generation, uid)`."""
    latest: dict[str, dict[str, Any]] = {}
    for npc in npcs:
        if not npc.get("is_migrant", False):
            continue
        fk = (npc.get("form_key") or "").strip().lower()
        if not fk:
            continue
        key_tuple = (int(npc.get("migrant_generation", 0)), int(npc.get("uid", 0)))
        prev = latest.get(fk)
        if prev is None or key_tuple > (
            int(prev.get("migrant_generation", 0)),
            int(prev.get("uid", 0)),
        ):
            latest[fk] = npc
    return latest


def generate_migrants(
    snapshot_path: Path,
    out_dir: Path,
    prev_manifest_path: Path | None = None,
) -> dict[str, Any]:
    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    idx = build_snapshot_indexes(snapshot)
    latest_by_fk = select_latest_migrants_by_slot(snapshot.get("npcs", []))

    prev_slots_by_fk: dict[str, dict[str, Any]] = {}
    if prev_manifest_path and prev_manifest_path.is_file():
        try:
            prev_data = json.loads(prev_manifest_path.read_text(encoding="utf-8"))
            for item in prev_data.get("slots", []):
                fk = (item.get("form_key") or "").lower()
                if fk:
                    prev_slots_by_fk[fk] = item
        except (OSError, json.JSONDecodeError):
            prev_slots_by_fk = {}

    bundle_dir = out_dir / "skylive_skyrimnet_bundle"
    char_dir = bundle_dir / "prompts" / "characters"
    skypatcher_dir = out_dir / "skypatcher"
    char_dir.mkdir(parents=True, exist_ok=True)
    skypatcher_dir.mkdir(parents=True, exist_ok=True)

    reincarnation_queue: list[dict[str, Any]] = []
    manifest_slots: list[dict[str, Any]] = []
    ini_lines: list[str] = [
        f"; SkyLive Active Migrant Russian Names (date={idx['date_ru']})",
        "; Generated automatically by SkyLive Stage 2 migrant_card_generator.py",
    ]
    used_filenames: set[str] = set()
    active_count = 0

    for fk in sorted(latest_by_fk.keys()):
        npc = latest_by_fk[fk]
        uid = int(npc.get("uid", 0))
        slot_id = int(npc.get("migrant_slot_id", -1))
        gen = int(npc.get("migrant_generation", 1))
        alive = bool(npc.get("alive", False))
        name_ru = (npc.get("name_ru") or "").strip()

        prev_item = prev_slots_by_fk.get(fk)
        if prev_item:
            prev_gen = int(prev_item.get("generation", 0))
            prev_uid = int(prev_item.get("uid", 0))
            if gen > prev_gen or (uid != prev_uid and alive):
                old_pfile = prev_item.get("prompt_file")
                if old_pfile:
                    old_path = char_dir / old_pfile
                    if old_path.is_file():
                        old_path.unlink()
                reincarnation_queue.append(
                    {
                        "form_key": fk,
                        "slot_id": slot_id,
                        "prev_generation": prev_gen,
                        "new_generation": gen,
                        "prev_uid": prev_uid,
                        "prev_name_ru": prev_item.get("name_ru", ""),
                        "new_uid": uid,
                        "new_name_ru": name_ru,
                        "reason": "migrant_slot_reincarnation",
                        "action": "purge_actor_memories_and_reload_bio",
                    }
                )

        prompt_file = ""
        facts_hash = ""
        if alive:
            facts = build_npc_fact_sheet(npc, idx)
            facts_hash = compute_facts_hash(facts)
            blocks = build_deterministic_blocks(facts)
            ok, errs = validate_prompt_blocks(blocks)
            if not ok:
                raise ValueError(f"Migrant block validation failed for {fk}: {errs}")

            hx3 = form_hex_suffix(fk, 3)
            hx6 = form_hex_suffix(fk, 6)
            slug = transliterate_to_latin_slug(name_ru, fallback="migrant")
            cand = f"{slug}_{hx3}.prompt"
            if cand.lower() in used_filenames:
                cand = f"{slug}_{hx6}.prompt"
            used_filenames.add(cand.lower())
            prompt_file = cand

            header = f"SkyLive Migrant Slot={slot_id} Gen={gen} Form={fk}"
            rendered = render_prompt_card(
                blocks,
                header_comment=header,
                lore_owner=format_canonical_npc_id(fk),
            )
            (char_dir / prompt_file).write_text(rendered, encoding="utf-8", newline="\n")

            esp_name, hex6 = form_key_to_skypatcher(fk)
            safe_name = name_ru.replace("~", "-").replace("\r", " ").replace("\n", " ").strip()
            ini_lines.append(f"filterByNpcs={esp_name}|{hex6}:fullName=~{safe_name}~")
            active_count += 1

        manifest_slots.append(
            {
                "form_key": fk,
                "slot_id": slot_id,
                "generation": gen,
                "uid": uid,
                "editor_id": npc.get("editor_id", ""),
                "name_ru": name_ru,
                "alive": alive,
                "race": npc.get("race", ""),
                "gender": npc.get("gender", ""),
                "role": npc.get("role", ""),
                "home_terrain": npc.get("home_terrain", ""),
                "prompt_file": prompt_file,
                "facts_hash": facts_hash,
            }
        )

    ini_path = skypatcher_dir / "90_skylive_migrants_ru_names.ini"
    ini_path.write_text("\n".join(ini_lines) + "\n", encoding="utf-8", newline="\n")

    now_iso = datetime.now(timezone.utc).isoformat()
    reset_payload = {
        "generated_at": now_iso,
        "world_date_ru": idx["date_ru"],
        "count": len(reincarnation_queue),
        "events": reincarnation_queue,
    }
    (out_dir / "memory_reset_queue.json").write_text(
        json.dumps(reset_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    manifest_payload = {
        "generated_at": now_iso,
        "world_date_ru": idx["date_ru"],
        "total_slots_seen": len(manifest_slots),
        "active_living_migrants": active_count,
        "reincarnations_detected": len(reincarnation_queue),
        "skypatcher_ini": str(ini_path),
        "slots": manifest_slots,
    }
    (out_dir / "migrant_manifest.json").write_text(
        json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest_payload


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Generate active SkyLive migrant cards & SkyPatcher INI")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument("--out-dir", default="src/skylive/output/stage2")
    p.add_argument("--prev-manifest", default="")
    ns = p.parse_args(argv)
    return ns


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    out_dir = Path(args.out_dir)
    prev_path = Path(args.prev_manifest) if args.prev_manifest else (out_dir / "migrant_manifest.json")
    summary = generate_migrants(Path(args.snapshot), out_dir, prev_path)
    print(
        f"SkyLive migrants synced: active={summary['active_living_migrants']} | "
        f"slots_seen={summary['total_slots_seen']} | reincarnations={summary['reincarnations_detected']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
