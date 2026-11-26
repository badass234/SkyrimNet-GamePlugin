#!/usr/bin/env python3
"""Stage 3: Generate SkyPatcher no-essential / static de-level INIs & Stage 4 manifest."""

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

from build_sandbox_esp import is_inside_live_data_dir  # noqa: E402

PLUGIN_CASE_MAP: dict[str, str] = {
    "skyrim.esm": "Skyrim.esm",
    "update.esm": "Update.esm",
    "dawnguard.esm": "Dawnguard.esm",
    "hearthfires.esm": "HearthFires.esm",
    "dragonborn.esm": "Dragonborn.esm",
    "3dnpc.esp": "3DNPC.esp",
    "skylive_sandbox.esp": "SkyLiveSandbox.esp",
    "skylivesandbox.esp": "SkyLiveSandbox.esp",
}


def canonical_skypatcher_pair(form_key: str) -> tuple[str, str]:
    """Convert `plugin.ext:0123ab` to `(Plugin.Ext, 0123AB)` for SkyPatcher."""
    plugin, hex_id = form_key.split(":", 1)
    plugin_clean = PLUGIN_CASE_MAP.get(plugin.strip().lower(), plugin.strip())
    hex6 = hex_id.strip().upper().zfill(6)[-6:]
    return plugin_clean, hex6


def generate_stage3_patches(
    npcs_json_path: Path,
    snapshot_path: Path,
    out_dir: Path,
    esp_report: dict[str, Any] | None = None,
    data_dir: Path = Path("Data"),
    allow_live_data: bool = False,
) -> dict[str, Any]:
    """Emit SkyPatcher INIs and unified `skylive_sandbox_manifest.json`."""
    if is_inside_live_data_dir(out_dir, data_dir) and not allow_live_data:
        raise PermissionError(
            f"Refusing to write inside Data/ ({out_dir}). Pass --allow-live-data or stage outside Data/."
        )

    npcs_raw = json.loads(npcs_json_path.read_text(encoding="utf-8"))
    base_npcs = npcs_raw["npcs"] if isinstance(npcs_raw, dict) else npcs_raw
    snap = json.loads(snapshot_path.read_text(encoding="utf-8"))

    # Map latest 10-year levels by lowercase form_key for baseline NPCs
    snap_level_by_fk: dict[str, int] = {}
    for npc in snap.get("npcs", []):
        if not npc.get("is_migrant", False) and npc.get("form_key"):
            snap_level_by_fk[npc["form_key"].strip().lower()] = int(npc.get("level", 1))

    sp_dir = out_dir / "skypatcher" / "npc" / "SkyLive"
    sp_dir.mkdir(parents=True, exist_ok=True)

    no_essential_lines: list[str] = [
        "; SkyLive Stage 3: Remove Essential & Protected flags world-wide (Player excluded)",
        "; Preserves NPC visual mods (Bijin/FDE/3DNPC/CBBE) by patching via SkyPatcher",
        "filterByEssential=true:filterByNpcsExcluded=Skyrim.esm|000007:setEssential=false:setProtected=false",
        "filterByProtected=true:filterByNpcsExcluded=Skyrim.esm|000007:setProtected=false",
        "",
        "; Explicit per-NPC guarantees for all simulated SkyLive baseline residents",
    ]

    delevel_lines: list[str] = [
        "; SkyLive Stage 3: Disable PCLevelMult & assign fixed lore-accurate threat levels",
        "; Dragons = lvl 65 | Hold Guards = 22 | Bandits = 10 | Forsworn = 12",
        "filterByKeywords=Skyrim.esm|035D59:setPcLevelMult=false:level=65",
        "filterByFactions=Skyrim.esm|032D9C:setPcLevelMult=false:level=65",
        "filterByFactions=Skyrim.esm|01BCC0:filterByPCLevelMult=true:setPcLevelMult=false:level=10",
        "filterByFactions=Skyrim.esm|043599:filterByPCLevelMult=true:setPcLevelMult=false:level=12",
        "filterByFactions=Skyrim.esm|086EEE:filterByPCLevelMult=true:setPcLevelMult=false:level=22",
        "",
        "; Explicit 10-year World-Gen simulated static levels for all baseline NPCs",
    ]

    seen_fks: set[str] = set()
    baseline_count = 0
    min_lvl = 65
    max_lvl = 1

    for npc in base_npcs:
        fk = (npc.get("form_key") or "").strip()
        if not fk or fk.lower() in seen_fks:
            continue
        seen_fks.add(fk.lower())
        plugin_clean, hex6 = canonical_skypatcher_pair(fk)
        target_lvl = snap_level_by_fk.get(fk.lower(), int(npc.get("level", 10)))
        target_lvl = max(1, min(65, target_lvl))
        min_lvl = min(min_lvl, target_lvl)
        max_lvl = max(max_lvl, target_lvl)

        no_essential_lines.append(
            f"filterByNpcs={plugin_clean}|{hex6}:setEssential=false:setProtected=false"
        )
        delevel_lines.append(
            f"filterByNpcs={plugin_clean}|{hex6}:setPcLevelMult=false:level={target_lvl}"
        )
        baseline_count += 1

    no_essential_path = sp_dir / "91_skylive_no_essential.ini"
    delevel_path = sp_dir / "92_skylive_delevel_static_levels.ini"
    no_essential_path.write_text("\n".join(no_essential_lines) + "\n", encoding="utf-8", newline="\n")
    delevel_path.write_text("\n".join(delevel_lines) + "\n", encoding="utf-8", newline="\n")

    residents_list: list[dict[str, Any]] = list((esp_report or {}).get("resident_replacements") or [])
    res_names_lines: list[str] = [
        "; SkyLive Stage 3: Unscripted New Resident Russian Names",
        "; Auto-generated by generate_stage3_patches.py",
    ]
    res_by_stock: dict[tuple[str, int], dict[str, Any]] = {}
    for res in residents_list:
        new_npc = res.get("new_npc") or {}
        new_hex6 = str(new_npc.get("form_id_hex") or "").upper()
        new_name = str(res.get("new_name_ru") or "").strip()
        if new_hex6 and new_name:
            res_names_lines.append(
                f"filterByNpcs=SkyLiveSandbox.esp|{new_hex6}:fullName=~{new_name}~"
            )
        st_pl = str(res.get("stock_visual_plugin") or (res.get("stock_npc") or {}).get("plugin") or "").strip().lower()
        st_hx = str(res.get("stock_visual_local_hex") or (res.get("stock_npc") or {}).get("form_id_hex") or "").strip()
        if st_pl and st_hx:
            try:
                res_by_stock[(st_pl, int(st_hx, 16))] = res
            except ValueError:
                pass

    residents_ru_path = sp_dir / "93_skylive_residents_ru_names.ini"
    residents_ru_path.write_text("\n".join(res_names_lines) + "\n", encoding="utf-8", newline="\n")

    converter_dir = Path(data_dir) / "SKSE" / "Plugins" / "SkyPatcher" / "npc" / "SkyPatcher NPC Replacer Converter"
    mirrored_visual_lines: set[str] = set()
    if converter_dir.is_dir() and res_by_stock:
        for ini_file in sorted(converter_dir.glob("*.ini")):
            for raw_line in ini_file.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                line = raw_line.strip()
                if not line or line.startswith(";") or ":" not in line:
                    continue
                lhs, rhs = line.split(":", 1)
                if not lhs.lower().startswith("filterbynpcs="):
                    continue
                rhs_ops = [op.strip() for op in rhs.split(":") if op.strip()]
                if not any(op.lower().startswith(("copyvisualstyle=", "skin=")) for op in rhs_ops):
                    continue
                npc_spec = lhs.split("=", 1)[1]
                for item in npc_spec.split(","):
                    token = item.strip()
                    if "|" not in token:
                        continue
                    pl_part, hx_part = token.split("|", 1)
                    try:
                        local_val = int(hx_part.strip(), 16)
                    except ValueError:
                        continue
                    matched = res_by_stock.get((pl_part.strip().lower(), local_val))
                    if matched is not None:
                        new_hex_short = f"{int(matched['new_npc']['form_id_hex'], 16):X}"
                        mirrored_visual_lines.add(
                            f"filterByNpcs=SkyLiveSandbox.esp|{new_hex_short}:{rhs}"
                        )

    res_visual_lines = [
        "; SkyLive Stage 3: Mirrored SkyPatcher NPC Replacer Converter visual rules for new residents",
        "; Auto-generated by generate_stage3_patches.py",
        *sorted(mirrored_visual_lines),
    ]
    resident_visuals_path = sp_dir / "95_skylive_resident_visuals.ini"
    resident_visuals_path.write_text("\n".join(res_visual_lines) + "\n", encoding="utf-8", newline="\n")

    manifest_payload: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "plugin_name": "SkyLiveSandbox.esp",
        "world_date_ru": snap.get("date_ru", ""),
        "baseline_npc_count": baseline_count,
        "static_level_range": [min_lvl, max_lvl],
        "skypatcher_inis": {
            "no_essential": str(no_essential_path),
            "delevel_static_levels": str(delevel_path),
            "residents_ru_names": str(residents_ru_path),
            "resident_visuals": str(resident_visuals_path),
        },
        "runtime_dlc_quests_to_stop": [
            {"edid": "DLC1VampireTurn", "form_key": "Dawnguard.esm:00588C"},
            {"edid": "DLC1VQ01MiscObjective", "form_key": "Dawnguard.esm:00D06C"},
            {"edid": "DLC2Init", "form_key": "Dragonborn.esm:016E02"},
            {"edid": "DLC2CultistAmbush", "form_key": "Dragonborn.esm:03546D"},
        ],
        "runtime_unlock_doors": {
            "policy": "open_world_faction_and_city_access",
            "preserve_untouched": ["DarkBrotherhoodSanctuaryDoors", "MQ101"],
            "stage4_targets": [
                "SolitudeEastEmpireWarehouse",
                "WinterholdCollegeGate",
                "JorrvaskrExteriorGates",
                "RiftenRatwayAccessDoors",
            ],
        },
    }
    if esp_report:
        for key in (
            "globals",
            "keywords",
            "factions",
            "packages",
            "formlists",
            "holding_cell",
            "controller_quest",
            "suppressed_skyrim_quests",
            "migrant_slots",
            "resident_replacements",
            "banish_stock_refs",
        ):
            if key in esp_report:
                manifest_payload[key] = esp_report[key]

    manifest_path = out_dir / "skylive_sandbox_manifest.json"
    manifest_path.write_text(
        json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return manifest_payload


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Generate Stage 3 SkyPatcher INIs & SKSE manifest")
    p.add_argument("--npcs-json", default="src/skylive/data/npcs.json")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument("--out-dir", default="src/skylive/output/stage3")
    p.add_argument("--data-dir", default="Data")
    p.add_argument("--allow-live-data", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    rep = generate_stage3_patches(
        npcs_json_path=Path(args.npcs_json),
        snapshot_path=Path(args.snapshot),
        out_dir=Path(args.out_dir),
        data_dir=Path(args.data_dir),
        allow_live_data=args.allow_live_data,
    )
    print(
        f"Generated Stage 3 SkyPatcher patches: baseline_npcs={rep['baseline_npc_count']} "
        f"(levels {rep['static_level_range'][0]}..{rep['static_level_range'][1]})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
