#!/usr/bin/env python3
"""Stage 3: Deterministic SSE Form Version 44 binary generator for SkyLiveSandbox.esp."""

from __future__ import annotations

import argparse
import json
import struct
import sys
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from resident_replacements import (  # noqa: E402
    CLAS_CHILD,
    KYWD_ACTOR_TYPE_NPC,
    OFFICIAL_MASTERS,
    extract_stock_residents,
)
from tes5_writer import (  # noqa: E402
    count_records_and_grups,
    load_skyrim_strings,
    pack_grup,
    pack_interior_cell_grup,
    pack_record,
    pack_tes4_header,
    scan_plugin_records,
    validate_plugin_binary,
)

# Exact Skyrim.esm FormIDs verified against local Data/Skyrim.esm
RACES: dict[str, int] = {
    "Nord": 0x00013746,
    "Imperial": 0x00013744,
    "Breton": 0x00013741,
    "Redguard": 0x00013748,
    "Dunmer": 0x00013742,
    "Altmer": 0x00013743,
    "Bosmer": 0x00013749,
    "Orsimer": 0x00013747,
    "Khajiit": 0x00013745,
    "Argonian": 0x00013740,
}

# Exact weighted distribution matching C++ MigrationManager::init_slots(300)
RACE_SHARES: tuple[tuple[str, int], ...] = (
    ("Nord", 22),
    ("Imperial", 15),
    ("Breton", 14),
    ("Redguard", 10),
    ("Dunmer", 14),
    ("Altmer", 5),
    ("Bosmer", 6),
    ("Orsimer", 5),
    ("Khajiit", 5),
    ("Argonian", 4),
)

CLAS_CITIZEN = 0x0001326B
CLAS_WARRIOR = 0x00013176
CLAS_RANGER = 0x00013181
OTFT_FARM_CLOTHES = 0x0001DC10
OTFT_FINE_CLOTHES = 0x0009D5E0
STAT_XMARKER_HEADING = 0x00000034
STAT_COC_MARKER_HEADING = 0x00000032
STAT_HOLDING_FLOOR = 0x000D06CF
FACT_PLAYER = 0x00000DB1
DPLT_MASTER_PACKAGE_LIST = 0x00021E81
CELL_LIGHTING_DEFAULT = 0x000300E2
CELL_IMAGESPACE_DEFAULT = 0x000A2687

# Local FormIDs (5 official masters -> self index 0x05 -> 0x0500xxxx)
FID_GLOB_BASE = 0x05000940
FID_CELL_HOLDING = 0x05000950
FID_REFR_MARKER = 0x05000951
FID_REFR_COC = 0x05000952
FID_REFR_FLOOR_BASE = 0x05000953
FID_FACT_BASE = 0x05000960
FID_KYWD_BASE = 0x05000970
FID_PACK_BASE = 0x05000980
FID_FLST_BASE = 0x05000990
FID_QUST_CONTROLLER = 0x050009A0
FID_MIGRANT_BASE = 0x05000801
FID_MIGRANT_REF_BASE = 0x05000A01
MIGRANT_POOL_SIZE = 300

# Skyrim.esm QUST suppression / de-essentialization targets
# Do NOT touch MQ101/MQ102 (owned by Alternate Start) or DBEntranceQuest (Item 4)
SILENCE_AND_DEESSENTIALIZE_QUSTS: tuple[int, ...] = (
    0x000D0800,  # MQ103
    0x00019E53,  # CW
    0x00029940,  # CWObj
    0x0004B2D9,  # C00
    0x000BC0BD,  # C00JorrvaskrFight
    0x00021556,  # TG00
    0x0001F251,  # MG01
)

DEESSENTIALIZE_ALIAS_ONLY_QUSTS: tuple[int, ...] = (
    0x0009DD77,  # TGCrown
    0x00018B4B,  # MS01
    0x0002D512,  # DA04
    0x0003618F,  # DialogueWinterholdCollege
)

_BAD_TEMPLATE_SUBSTRS = (
    "corpse", "dead", "captive", "ghost", "headless", "burnt", "charred",
    "torture", "skeleton", "ash", "mq101", "prisoner", "child", "elder",
    "astrid", "cicero", "ulfric", "tullius", "delphine", "esbern", "jarl",
    "elisf", "balgruuf", "general", "serana", "da08", "db0", "tg0",
)


def is_inside_live_data_dir(out_path: Path, data_dir: Path | None = None) -> bool:
    """Guard against writing generated artifacts directly into Data/."""
    resolved = out_path.resolve()
    if data_dir is not None:
        dres = data_dir.resolve()
        if resolved == dres or dres in resolved.parents:
            return True
    parts_low = [p.lower() for p in resolved.parts]
    for i, part in enumerate(parts_low):
        if part == "data" and "src" not in parts_low[:i] and (
            i + 1 == len(parts_low) or parts_low[i + 1] in ("skse", "strings") or resolved.suffix.lower() in (".esp", ".esm", ".esl", ".ini")
        ):
            # Also allow temp dirs unrelated to Skyrim Special Edition
            if any("skyrim" in p for p in parts_low[:i]):
                return True
    return False


def build_template_pools(npc_records: list[dict[str, Any]]) -> dict[tuple[str, str], list[tuple[int, int]]]:
    """Select clean 1-hop visual NPC templates for all 20 `(Race, Gender)` buckets."""
    inv_races = {fid: name for name, fid in RACES.items()}
    pools: dict[tuple[str, str], list[tuple[bool, int, int]]] = {}

    for rec in npc_records:
        edid = rec["edid"]
        el = edid.lower()
        if any(bad in el for bad in _BAD_TEMPLATE_SUBSTRS):
            continue
        subs = rec["subs"]
        has_tplt = any(st == b"TPLT" for st, _ in subs)
        if has_tplt:
            continue
        if not any(st == b"PNAM" for st, _ in subs):
            continue

        acbs = next((sd for st, sd in subs if st == b"ACBS"), b"")
        rnam = next((sd for st, sd in subs if st == b"RNAM"), b"")
        vtck = next((sd for st, sd in subs if st == b"VTCK"), b"")
        if len(acbs) < 24 or len(rnam) < 4 or len(vtck) < 4:
            continue

        rfid = struct.unpack("<I", rnam[:4])[0]
        if rfid not in inv_races:
            continue
        vfid = struct.unpack("<I", vtck[:4])[0]
        if vfid == 0:
            continue

        aflags = struct.unpack("<I", acbs[:4])[0]
        gender = "F" if (aflags & 1) else "M"
        is_preset = "preset" in el
        key = (inv_races[rfid], gender)
        pools.setdefault(key, []).append((not is_preset, rec["fid"], vfid))

    result: dict[tuple[str, str], list[tuple[int, int]]] = {}
    for race in RACES:
        for gender in ("M", "F"):
            cands = sorted(pools.get((race, gender), []))
            if not cands:
                raise RuntimeError(f"Empty clean NPC template pool for {(race, gender)}")
            presets_only = [(fid, vfid) for not_preset, fid, vfid in cands if not not_preset]
            result[(race, gender)] = presets_only if presets_only else [(fid, vfid) for _, fid, vfid in cands]
    return result


def build_race_cycle() -> list[str]:
    cycle: list[str] = []
    for race, weight in RACE_SHARES:
        cycle.extend([race] * weight)
    return cycle


def _cstr(text: str) -> bytes:
    return text.encode("utf-8") + b"\x00"


def clone_package_record(
    new_fid: int,
    new_edid: str,
    donor: dict[str, Any],
    *,
    pldt_override: bytes | None = None,
    ptda_override: bytes | None = None,
    keep_weapons_drawn: bool = False,
) -> bytes:
    """Clone a verified Skyrim.esm PACK donor cleanly with SkyLive target parameters."""
    new_subs: list[tuple[bytes, bytes]] = []
    skip_sigs = {b"CTDA", b"CIS1", b"CIS2", b"QNAM", b"SCHR", b"SCTX"}

    for st, sd in donor["subs"]:
        if st in skip_sigs:
            continue
        if st == b"EDID":
            new_subs.append((b"EDID", _cstr(new_edid)))
        elif st == b"PKDT" and len(sd) >= 12:
            flags, ptype, int_beh, pref_spd, branch_fl = struct.unpack("<IBBHH", sd[:10])
            tail = sd[10:]
            # WeaponsDrawn is bit 0x00800000 in SSE PKDT flags
            if keep_weapons_drawn:
                flags |= 0x00800000
            else:
                flags &= ~0x00800000
            new_subs.append((b"PKDT", struct.pack("<IBBHH", flags, ptype, int_beh, pref_spd, branch_fl) + tail))
        elif st == b"PSDT":
            # 24/7 always-valid schedule (-1 month, -1 day, -1 date, -1 hour, 0 duration, 0 flags)
            new_subs.append((b"PSDT", struct.pack("<bbBbbbHI", -1, -1, 0, -1, -1, 0, 0, 0)[:12]))
        elif st == b"PLDT" and pldt_override is not None:
            new_subs.append((b"PLDT", pldt_override))
        elif st == b"PTDA" and ptda_override is not None:
            new_subs.append((b"PTDA", ptda_override))
        else:
            new_subs.append((st, sd))

    return pack_record(b"PACK", new_fid, new_subs, flags=0, version=44)


def patch_quest_override(
    rec: dict[str, Any],
    strings_tbl: dict[int, str],
    dlstrings_tbl: dict[int, str],
    clear_start_game: bool,
    ussep_dnam: bytes | None = None,
) -> bytes:
    """
    Create an SSE Form Version 44 override of a `Skyrim.esm` `QUST` record.

    Resolves localized 4-byte StringIDs (`FULL`/`NNAM` from `.strings`, `CNAM`
    from `.dlstrings`) into literal UTF-8 strings, clears `Essential` (`0x0004`)
    and `Protected` (`0x0008`) bits in every alias `FNAM`, and optionally clears
    `Start Game Enabled` (`0x0001`) in `DNAM` while preserving USSEP scalar DNAM
    bytes when present.
    """
    patched_subs: list[tuple[bytes, bytes]] = []
    for st, sd in rec["subs"]:
        if st == b"DNAM" and len(sd) >= 2:
            src_dnam = ussep_dnam if (ussep_dnam and len(ussep_dnam) >= 4) else sd
            qflags = struct.unpack_from("<H", src_dnam, 0)[0]
            if clear_start_game:
                qflags &= ~0x0001
            patched_subs.append((b"DNAM", struct.pack("<H", qflags) + src_dnam[2:]))
        elif st == b"FNAM" and len(sd) >= 4:
            aflags = struct.unpack_from("<I", sd, 0)[0]
            aflags &= ~0x000C  # Clear Essential (0x04) & Protected (0x08)
            patched_subs.append((b"FNAM", struct.pack("<I", aflags) + sd[4:]))
        elif st in (b"FULL", b"NNAM") and len(sd) == 4:
            sid = struct.unpack("<I", sd)[0]
            txt = strings_tbl.get(sid, "").strip() or f"{rec['edid']}"
            patched_subs.append((st, _cstr(txt)))
        elif st == b"CNAM" and len(sd) == 4:
            sid = struct.unpack("<I", sd)[0]
            txt = dlstrings_tbl.get(sid, "")
            patched_subs.append((st, _cstr(txt)))
        else:
            patched_subs.append((st, sd))
    return pack_record(b"QUST", rec["fid"], patched_subs, flags=0, version=44)


def load_active_migrants_by_slot(snapshot_path: Path | None) -> dict[int, dict[str, Any]]:
    """Return latest living migrant per `migrant_slot_id` (0..299) if snapshot exists."""
    if not snapshot_path or not snapshot_path.is_file():
        return {}
    snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
    best: dict[int, dict[str, Any]] = {}
    for npc in snap.get("npcs", []):
        if not npc.get("is_migrant", False):
            continue
        sid = int(npc.get("migrant_slot_id", -1))
        if sid < 0 or sid >= MIGRANT_POOL_SIZE:
            continue
        key = (int(npc.get("migrant_generation", 0)), int(npc.get("uid", 0)))
        prev = best.get(sid)
        if prev is None or key > (int(prev.get("migrant_generation", 0)), int(prev.get("uid", 0))):
            best[sid] = npc
    return {sid: n for sid, n in best.items() if n.get("alive", False)}


def build_sandbox_esp(
    data_dir: Path,
    out_esp: Path,
    snapshot_path: Path | None = None,
    allow_live_data: bool = False,
    npcs_json_path: Path | None = None,
) -> dict[str, Any]:
    """Generate `SkyLiveSandbox.esp` and validate its binary layout."""
    if is_inside_live_data_dir(out_esp, data_dir) and not allow_live_data:
        raise PermissionError(
            f"Refusing to write inside Data/ ({out_esp}). Pass --allow-live-data or stage outside Data/."
        )

    skyrim_esm = data_dir / "Skyrim.esm"
    if not skyrim_esm.is_file():
        raise FileNotFoundError(f"Skyrim.esm not found at {skyrim_esm}")

    sky_recs = scan_plugin_records(skyrim_esm, {"NPC_", "PACK", "QUST", "CELL"})
    strings_tbl, dlstrings_tbl = load_skyrim_strings(data_dir, plugin_stem="Skyrim", language="russian")
    if not strings_tbl or not dlstrings_tbl:
        raise RuntimeError("Failed to decode Skyrim .strings / .dlstrings from Data/")

    pools = build_template_pools(sky_recs["NPC_"])
    active_migrants = load_active_migrants_by_slot(snapshot_path)
    if npcs_json_path is None:
        cand_npcs = Path(__file__).resolve().parent.parent / "data" / "npcs.json"
        if cand_npcs.is_file():
            npcs_json_path = cand_npcs
    residents, banish_stock_refs = extract_stock_residents(
        data_dir=data_dir,
        npcs_json_path=npcs_json_path,
        snapshot_path=snapshot_path,
    )

    # Index donor PACK & QUST & reference CELL
    pack_by_fid = {r["fid"]: r for r in sky_recs["PACK"]}
    qust_by_fid = {r["fid"]: r for r in sky_recs["QUST"]}
    cell_by_fid = {r["fid"]: r for r in sky_recs["CELL"]}

    # 1. GLOB records
    glob_defs = [
        (FID_GLOB_BASE + 0, "SkyLive_SandboxActive", 1.0),
        (FID_GLOB_BASE + 1, "SkyLive_SuppressVanillaMain", 1.0),
        (FID_GLOB_BASE + 2, "SkyLive_MigrantPoolSize", float(MIGRANT_POOL_SIZE)),
        (FID_GLOB_BASE + 3, "SkyLive_WorldGenYear", 211.0),
    ]
    glob_bytes = b"".join(
        pack_record(
            b"GLOB",
            fid,
            [
                (b"EDID", _cstr(edid)),
                (b"FNAM", b"f"),
                (b"FLTV", struct.pack("<f", val)),
            ],
        )
        for fid, edid, val in glob_defs
    )

    # 2. KYWD records
    kywd_defs = [
        (FID_KYWD_BASE + 0, "SkyLive_IsMigrant"),
        (FID_KYWD_BASE + 1, "SkyLive_PackageTarget"),
        (FID_KYWD_BASE + 2, "SkyLive_SandboxActor"),
    ]
    kywd_bytes = b"".join(
        pack_record(b"KYWD", fid, [(b"EDID", _cstr(edid))])
        for fid, edid in kywd_defs
    )

    # 3. FACT records
    # XNAM struct: <III (form, mod, groupCombatReaction: 0=Neutral, 1=Enemy, 2=Ally, 3=Friend)
    crva_default = struct.pack("<BBHIIII", 1, 1, 0, 0, 0, 0, 0)  # 16 + 4 = 20 bytes
    crva_20 = struct.pack("<BBH", 1, 1, 0) + b"\x00" * 16
    fact_defs = [
        (FID_FACT_BASE + 0, "SkyLive_MigrantFaction", "Жители-переселенцы Скайрима", []),
        (FID_FACT_BASE + 1, "SkyLive_AdventurerFaction", "Авантюристы SkyLive", []),
        (FID_FACT_BASE + 2, "SkyLive_MercenaryFaction", "Наёмники SkyLive", []),
        (FID_FACT_BASE + 3, "SkyLive_CarriageFaction", "Извозчики SkyLive", []),
        (
            FID_FACT_BASE + 4,
            "SkyLive_HostileRaiderFaction",
            "Налётчики и разбойники SkyLive",
            [
                (FID_FACT_BASE + 0, 0, 1),  # Enemy of migrants
                (FACT_PLAYER, 0, 1),        # Enemy of player
            ],
        ),
        (FID_FACT_BASE + 5, "SkyLive_ResidentFaction", "Новые жители Скайрима", []),
    ]
    fact_chunks: list[bytes] = []
    for fid, edid, full_ru, rels in fact_defs:
        fsubs: list[tuple[bytes, bytes]] = [
            (b"EDID", _cstr(edid)),
            (b"FULL", _cstr(full_ru)),
        ]
        for other_fid, mod, react in rels:
            fsubs.append((b"XNAM", struct.pack("<III", other_fid, mod, react)))
        # HiddenFromPC(0x01) + CanBeOwner(0x00)? Keep visible=False -> DATA flags 0x00000001
        fsubs.append((b"DATA", struct.pack("<I", 0x00000001)))
        fsubs.append((b"CRVA", crva_20))
        fact_chunks.append(pack_record(b"FACT", fid, fsubs))
    fact_bytes = b"".join(fact_chunks)

    # 4. NPC_ records (300 reusable migrant slots 0x01000801..0x0100092C)
    race_cycle = build_race_cycle()
    humanoid_obnd = struct.pack("<hhhhhh", -22, -14, 0, 22, 14, 128)
    aidt_20 = struct.pack("<BBBBBBBBIII", 0, 2, 50, 3, 0, 1, 0, 0, 0, 0, 0)
    dnam_52 = struct.pack(
        "<18B18BHHHHfBBBB",
        *([15] * 18),  # base skills
        *([0] * 18),   # skill offsets
        100,           # health
        50,            # magicka
        50,            # stamina
        0,             # pad
        0.0,           # farAwayModelDistance
        1,             # gearedUpWeapons
        0,
        0,
        0,
    )

    migrant_manifest_slots: list[dict[str, Any]] = []
    npc_chunks: list[bytes] = []
    achr_chunks: list[bytes] = []

    for i in range(MIGRANT_POOL_SIZE):
        actor_fid = FID_MIGRANT_BASE + i
        ref_fid = FID_MIGRANT_REF_BASE + i
        edid = f"SkyLive_Migrant_{i + 1:04d}"
        ref_edid = f"SkyLive_MigrantRef_{i + 1:04d}"
        race = race_cycle[i % len(race_cycle)]
        gender = "M" if (i % 2 == 0) else "F"
        pool = pools[(race, gender)]
        tplt_fid, vtck_fid = pool[(i // 2) % len(pool)]

        snap_occ = active_migrants.get(i)
        if snap_occ and (snap_occ.get("name_ru") or "").strip():
            full_ru = snap_occ["name_ru"].strip()
            init_lvl = max(1, min(3, int(snap_occ.get("level", 1))))
        else:
            full_ru = "Странница" if gender == "F" else "Странник"
            init_lvl = 1 + (i % 3)

        # ACBS flags: Female=0x01, AutoCalcStats=0x10, Unique=0x20. Essential(0x02)=0, Protected(0x800)=0, PCLevelMult(0x80)=0
        aflags = 0x00000030 | (0x00000001 if gender == "F" else 0)
        acbs = struct.pack(
            "<IHHhHHHhHhh",
            aflags,
            0,      # magickaOffset
            0,      # staminaOffset
            init_lvl,
            1,      # calcMin
            3,      # calcMax
            100,    # speedMult
            0,      # dispositionBase
            0x0001, # templateFlags: Use Traits only
            0,      # healthOffset
            0,      # bleedoutOverride
        )
        cls_fid = (CLAS_CITIZEN, CLAS_WARRIOR, CLAS_RANGER)[i % 3]
        outfit_fid = OTFT_FINE_CLOTHES if (i % 4 == 0) else OTFT_FARM_CLOTHES

        nsubs: list[tuple[bytes, bytes]] = [
            (b"EDID", _cstr(edid)),
            (b"OBND", humanoid_obnd),
            (b"ACBS", acbs),
            (b"SNAM", struct.pack("<Ib3s", FID_FACT_BASE + 0, 0, b"\x00\x00\x00")),
            (b"VTCK", struct.pack("<I", vtck_fid)),
            (b"TPLT", struct.pack("<I", tplt_fid)),
            (b"DPLT", struct.pack("<I", DPLT_MASTER_PACKAGE_LIST)),
            (b"RNAM", struct.pack("<I", RACES[race])),
            (b"AIDT", aidt_20),
            (b"PKID", struct.pack("<I", FID_PACK_BASE + 0)),
            (b"KSIZ", struct.pack("<I", 3)),
            (b"KWDA", struct.pack("<III", FID_KYWD_BASE + 0, FID_KYWD_BASE + 2, KYWD_ACTOR_TYPE_NPC)),
            (b"CNAM", struct.pack("<I", cls_fid)),
            (b"FULL", _cstr(full_ru)),
            (b"DATA", b""),
            (b"DNAM", dnam_52),
            (b"DOFT", struct.pack("<I", outfit_fid)),
            (b"NAM5", struct.pack("<H", 0x00FF)),
            (b"NAM6", struct.pack("<f", 1.0)),
            (b"NAM7", struct.pack("<f", 50.0)),
            (b"NAM8", struct.pack("<I", 1)),
        ]
        npc_chunks.append(pack_record(b"NPC_", actor_fid, nsubs))

        # Persistent InitiallyDisabled ACHR inside SkyLive_HoldingCell floor [-640..+640] (0x0C00)
        slot_col = i % 33
        slot_row = i // 33
        pos_x = float(-608.0 + slot_col * 38.0)
        pos_y = float(-589.0 + slot_row * 38.0)
        achr_subs: list[tuple[bytes, bytes]] = [
            (b"EDID", _cstr(ref_edid)),
            (b"NAME", struct.pack("<I", actor_fid)),
            (b"DATA", struct.pack("<6f", pos_x, pos_y, 8.0, 0.0, 0.0, 0.0)),
        ]
        achr_chunks.append(pack_record(b"ACHR", ref_fid, achr_subs, flags=0x00000C00))

        migrant_manifest_slots.append(
            {
                "slot_id": i,
                "editor_id": edid,
                "ref_editor_id": ref_edid,
                "form_key": f"skylive_sandbox.esp:{actor_fid & 0x00FFFFFF:06X}",
                "actor_base_fid": f"0x{actor_fid:08X}",
                "ref_fid": f"0x{ref_fid:08X}",
                "race": race,
                "gender": gender,
                "base_level": init_lvl,
                "initial_name_ru": full_ru,
                "template_fid": f"0x{tplt_fid:08X}",
                "voice_type_fid": f"0x{vtck_fid:08X}",
            }
        )

    npc_bytes_pre = npc_chunks  # migrants first
    resident_manifest: list[dict[str, Any]] = []
    for res in residents:
        r_idx = int(res["resident_index"])
        r_num = r_idx + 1
        r_actor_fid = int(res["new_npc_fid"])
        r_ref_fid = int(res["new_achr_fid"])
        r_edid = f"SkyLive_Res_{r_num:04d}"
        r_ref_edid = f"SkyLive_ResRef_{r_num:04d}"
        r_flags = 0x00000030 | (0x00000001 if res["is_female"] else 0)
        r_acbs = struct.pack(
            "<IhhHHHHhHhh",
            r_flags,
            0,      # magickaOffset
            0,      # staminaOffset
            int(res["level"]),
            1,      # calcMin
            35,     # calcMax
            100,    # speedMult
            0,      # dispositionBase
            0x0001, # templateFlags: Use Traits ONLY (appearance/head/facegen)
            0,      # healthOffset
            0,      # bleedoutOverride
        )
        r_cls = CLAS_CHILD if res["is_child"] else CLAS_CITIZEN
        r_subs: list[tuple[bytes, bytes]] = [
            (b"EDID", _cstr(r_edid)),
            (b"OBND", humanoid_obnd),
            (b"ACBS", r_acbs),
            (b"SNAM", struct.pack("<Ib3s", FID_FACT_BASE + 5, 0, b"\x00\x00\x00")),
            (b"VTCK", struct.pack("<I", int(res["vtck_rfid"]))),
            (b"TPLT", struct.pack("<I", int(res["stock_npc_rfid"]))),
            (b"DPLT", struct.pack("<I", DPLT_MASTER_PACKAGE_LIST)),
            (b"RNAM", struct.pack("<I", int(res["race_rfid"]))),
            (b"AIDT", aidt_20),
            (b"PKID", struct.pack("<I", FID_PACK_BASE + 6)),
            (b"KSIZ", struct.pack("<I", 2)),
            (b"KWDA", struct.pack("<II", FID_KYWD_BASE + 2, KYWD_ACTOR_TYPE_NPC)),
            (b"CNAM", struct.pack("<I", r_cls)),
            (b"FULL", _cstr(str(res["new_name_ru"]))),
            (b"DATA", b""),
            (b"DNAM", dnam_52),
            (b"DOFT", struct.pack("<I", int(res["doft_rfid"]))),
            (b"NAM5", struct.pack("<H", 0x00FF)),
            (b"NAM6", struct.pack("<f", 1.0)),
            (b"NAM7", struct.pack("<f", 50.0)),
            (b"NAM8", struct.pack("<I", 1)),
        ]
        npc_bytes_pre.append(pack_record(b"NPC_", r_actor_fid, r_subs))

        r_slot = MIGRANT_POOL_SIZE + r_idx
        r_pos_x = float(-608.0 + (r_slot % 33) * 38.0)
        r_pos_y = float(-589.0 + (r_slot // 33) * 38.0)
        r_achr_subs: list[tuple[bytes, bytes]] = [
            (b"EDID", _cstr(r_ref_edid)),
            (b"NAME", struct.pack("<I", r_actor_fid)),
            (b"DATA", struct.pack("<6f", r_pos_x, r_pos_y, 8.0, 0.0, 0.0, 0.0)),
        ]
        achr_chunks.append(pack_record(b"ACHR", r_ref_fid, r_achr_subs, flags=0x00000C00))

        resident_manifest.append(
            {
                "resident_index": r_idx,
                "editor_id": r_edid,
                "ref_editor_id": r_ref_edid,
                "stock_npc": {
                    "plugin": res["stock_npc_plugin"],
                    "form_id_hex": res["stock_npc_local_hex"],
                    "form_key": res["stock_npc_form_key"],
                },
                "stock_achr": {
                    "plugin": res["stock_achr_plugin"],
                    "form_id_hex": res["stock_achr_local_hex"],
                    "form_key": res["stock_achr_form_key"],
                },
                "new_npc": {
                    "plugin": "SkyLiveSandbox.esp",
                    "form_id_hex": res["new_npc_local_hex"],
                    "form_key": res["new_npc_form_key"],
                    "form_id": f"0x{r_actor_fid:08X}",
                },
                "new_achr": {
                    "plugin": "SkyLiveSandbox.esp",
                    "form_id_hex": res["new_achr_local_hex"],
                    "form_key": res["new_achr_form_key"],
                    "form_id": f"0x{r_ref_fid:08X}",
                },
                "new_name_ru": res["new_name_ru"],
                "new_slug": res["new_slug"],
                "race": res["race_key"],
                "race_edid": res["race_edid"],
                "is_female": res["is_female"],
                "is_child": res["is_child"],
                "level": res["level"],
                "role": res["role"],
                "home_terrain": res["home_terrain"],
                "faction_id": res["faction_id"],
                "location_ru": res["location_ru"],
                "cell_edid": res["cell_edid"],
                "stock_visual_plugin": res["stock_npc_plugin"],
                "stock_visual_local_hex": res["stock_npc_local_hex"],
            }
        )

    npc_bytes = b"".join(npc_bytes_pre)

    # 5. Interior Holding CELL (0x01000950) + Persistent Marker REFRs + 300 Persistent Disabled ACHRs
    ref_cell = cell_by_fid.get(0x001037E7) or cell_by_fid[0x00032AE7]
    xcll_raw = next((sd for st, sd in ref_cell["subs"] if st == b"XCLL"), b"\x00" * 92)
    if len(xcll_raw) >= 4:
        # Ensure ambient RGB is softly lit so HoldingCell has usable ambient visibility
        ar, ag, ab, aa = max(56, xcll_raw[0]), max(56, xcll_raw[1]), max(64, xcll_raw[2]), xcll_raw[3]
        xcll_bytes = bytes([ar, ag, ab, aa]) + xcll_raw[4:]
    else:
        xcll_bytes = xcll_raw
    cell_subs: list[tuple[bytes, bytes]] = [
        (b"EDID", _cstr("SkyLive_HoldingCell")),
        (b"FULL", _cstr("Убежище путников SkyLive")),
        (b"DATA", struct.pack("<H", 0x0001)),  # Is Interior Cell
        (b"XCLL", xcll_bytes),
        (b"LTMP", struct.pack("<I", CELL_LIGHTING_DEFAULT)),
        (b"XCLW", struct.pack("<f", 0.0)),
        (b"XCIM", struct.pack("<I", CELL_IMAGESPACE_DEFAULT)),
    ]
    cell_rec_bytes = pack_record(b"CELL", FID_CELL_HOLDING, cell_subs)

    marker_holding = pack_record(
        b"REFR",
        FID_REFR_MARKER,
        [
            (b"EDID", _cstr("SkyLive_HoldingMarker")),
            (b"NAME", struct.pack("<I", STAT_XMARKER_HEADING)),
            (b"DATA", struct.pack("<6f", 0.0, 0.0, 8.0, 0.0, 0.0, 0.0)),
        ],
        flags=0x00000400,
    )
    marker_coc = pack_record(
        b"REFR",
        FID_REFR_COC,
        [
            (b"EDID", _cstr("SkyLive_HoldingCOCMarker")),
            (b"NAME", struct.pack("<I", STAT_COC_MARKER_HEADING)),
            (b"DATA", struct.pack("<6f", 0.0, -128.0, 8.0, 0.0, 0.0, 0.0)),
        ],
        flags=0x00000400,
    )
    floor_chunks: list[bytes] = []
    floor_idx = 0
    for gx in (-1, 0, 1):
        for gy in (-1, 0, 1):
            floor_idx += 1
            floor_fid = FID_REFR_FLOOR_BASE + (floor_idx - 1)
            floor_edid = f"SkyLive_HoldingFloor_{floor_idx:02d}"
            floor_chunks.append(
                pack_record(
                    b"REFR",
                    floor_fid,
                    [
                        (b"EDID", _cstr(floor_edid)),
                        (b"NAME", struct.pack("<I", STAT_HOLDING_FLOOR)),
                        (b"DATA", struct.pack("<6f", float(gx * 512.0), float(gy * 512.0), -4.0, 0.0, 0.0, 0.0)),
                    ],
                    flags=0x00000400,
                )
            )
    persistent_children_bytes = marker_holding + marker_coc + b"".join(floor_chunks) + b"".join(achr_chunks)
    cell_grup_bytes = pack_interior_cell_grup(
        FID_CELL_HOLDING,
        cell_rec_bytes,
        persistent_children_bytes=persistent_children_bytes,
    )

    # 6. QUST Overrides + Controller
    ussep_dnam_by_fid: dict[int, bytes] = {}
    ussep_esp = Path(data_dir) / "unofficial skyrim special edition patch.esp"
    if not ussep_esp.is_file():
        ussep_esp = Path(data_dir) / "Unofficial Skyrim Special Edition Patch.esp"
    if ussep_esp.is_file():
        try:
            ussep_recs = scan_plugin_records(ussep_esp, {"QUST"})
            for uq in ussep_recs.get("QUST", []):
                ufid = int(uq["fid"]) & 0x00FFFFFF
                for st, sd in uq["subs"]:
                    if st == b"DNAM" and len(sd) >= 4:
                        ussep_dnam_by_fid[ufid] = sd
                        break
        except Exception:
            ussep_dnam_by_fid = {}

    qust_chunks: list[bytes] = []
    suppressed_manifest: list[dict[str, Any]] = []

    for qfid in SILENCE_AND_DEESSENTIALIZE_QUSTS:
        rec = qust_by_fid[qfid]
        qust_chunks.append(
            patch_quest_override(
                rec, strings_tbl, dlstrings_tbl, clear_start_game=True,
                ussep_dnam=ussep_dnam_by_fid.get(qfid),
            )
        )
        suppressed_manifest.append(
            {"edid": rec["edid"], "form_id": f"0x{qfid:08X}", "action": "cleared_start_game_and_essential_aliases"}
        )

    for qfid in DEESSENTIALIZE_ALIAS_ONLY_QUSTS:
        rec = qust_by_fid[qfid]
        qust_chunks.append(
            patch_quest_override(
                rec, strings_tbl, dlstrings_tbl, clear_start_game=False,
                ussep_dnam=ussep_dnam_by_fid.get(qfid),
            )
        )
        suppressed_manifest.append(
            {"edid": rec["edid"], "form_id": f"0x{qfid:08X}", "action": "cleared_essential_aliases_only"}
        )

    ctrl_subs: list[tuple[bytes, bytes]] = [
        (b"EDID", _cstr("SkyLive_SandboxController")),
        (b"FULL", _cstr("SkyLive: Контроллер живого мира")),
        (b"DNAM", struct.pack("<HBBII", 0x0011, 50, 0, 0, 0)),  # Start Game Enabled | Run Once
        (b"NEXT", b""),
        (b"INDX", struct.pack("<I", 0)),
        (b"QSDT", b"\x00"),
    ]
    qust_chunks.append(pack_record(b"QUST", FID_QUST_CONTROLLER, ctrl_subs))
    qust_bytes = b"".join(qust_chunks)

    # 7. PACK AI Packages (7 packages cloned from verified Skyrim.esm donors)
    pldt_work = struct.pack("<III", 12, 0, 768)
    pldt_travel = struct.pack("<III", 6, FID_KYWD_BASE + 1, 128)
    pldt_tavern = struct.pack("<III", 12, 0, 512)
    pldt_flee = struct.pack("<III", 6, FID_KYWD_BASE + 1, 128)
    pldt_res_sandbox = struct.pack("<III", 12, 0, 1024)
    ptda_linked = struct.pack("<III", 3, 0, 0)

    pack_defs = [
        (FID_PACK_BASE + 0, "SkyLive_Pkg_Work", pack_by_fid[0x0001B217], pldt_work, None, False),
        (FID_PACK_BASE + 1, "SkyLive_Pkg_Patrol", pack_by_fid[0x0001A733], None, ptda_linked, False),
        (FID_PACK_BASE + 2, "SkyLive_Pkg_ContractTravel", pack_by_fid[0x00039842], pldt_travel, None, False),
        (FID_PACK_BASE + 3, "SkyLive_Pkg_TavernRest", pack_by_fid[0x0001B217], pldt_tavern, None, False),
        (FID_PACK_BASE + 4, "SkyLive_Pkg_AttackTarget", pack_by_fid[0x00054B14], None, ptda_linked, True),
        (FID_PACK_BASE + 5, "SkyLive_Pkg_FleeToSafety", pack_by_fid[0x0008757F], pldt_flee, None, False),
        (FID_PACK_BASE + 6, "SkyLive_Pkg_ResidentSandbox", pack_by_fid[0x000BFB6B], pldt_res_sandbox, None, False),
    ]
    pack_bytes = b"".join(
        clone_package_record(
            fid, edid, donor,
            pldt_override=pldt_ov,
            ptda_override=ptda_ov,
            keep_weapons_drawn=kwd,
        )
        for fid, edid, donor, pldt_ov, ptda_ov, kwd in pack_defs
    )

    # 8. FLST FormLists
    flst_defs = [
        (FID_FLST_BASE + 0, "SkyLive_MigrantActorBaseList", [FID_MIGRANT_BASE + i for i in range(MIGRANT_POOL_SIZE)]),
        (FID_FLST_BASE + 1, "SkyLive_MigrantRefList", [FID_MIGRANT_REF_BASE + i for i in range(MIGRANT_POOL_SIZE)]),
        (FID_FLST_BASE + 2, "SkyLive_PackageList", [FID_PACK_BASE + i for i in range(len(pack_defs))]),
        (FID_FLST_BASE + 3, "SkyLive_FactionList", [FID_FACT_BASE + i for i in range(len(fact_defs))]),
        (FID_FLST_BASE + 4, "SkyLive_ResidentActorList", [int(r["new_npc_fid"]) for r in residents]),
        (FID_FLST_BASE + 5, "SkyLive_ResidentRefList", [int(r["new_achr_fid"]) for r in residents]),
    ]
    flst_chunks: list[bytes] = []
    for fid, edid, items in flst_defs:
        lsubs: list[tuple[bytes, bytes]] = [(b"EDID", _cstr(edid))]
        for item_fid in items:
            lsubs.append((b"LNAM", struct.pack("<I", item_fid)))
        flst_chunks.append(pack_record(b"FLST", fid, lsubs))
    flst_bytes = b"".join(flst_chunks)

    # Assemble Top-Level GRUPs
    payload = b"".join(
        [
            pack_grup(b"GLOB", 0, glob_bytes),
            pack_grup(b"KYWD", 0, kywd_bytes),
            pack_grup(b"FACT", 0, fact_bytes),
            pack_grup(b"NPC_", 0, npc_bytes),
            cell_grup_bytes,
            pack_grup(b"QUST", 0, qust_bytes),
            pack_grup(b"PACK", 0, pack_bytes),
            pack_grup(b"FLST", 0, flst_bytes),
        ]
    )

    recs_cnt, grups_cnt = count_records_and_grups(payload)
    tes4_bytes = pack_tes4_header(
        author="SkyLive",
        description="SkyLive Living World Sandbox: unscripted resident replacements, reusable migrant pool, and AI packages.",
        masters=list(OFFICIAL_MASTERS),
        num_records=recs_cnt + grups_cnt,
        next_object_id=0x00004000,
        flags=0,
        version=44,
    )

    out_esp.parent.mkdir(parents=True, exist_ok=True)
    out_esp.write_bytes(tes4_bytes + payload)

    validation = validate_plugin_binary(out_esp)
    return {
        "esp_path": str(out_esp),
        "bytes": validation["bytes"],
        "masters": validation["masters"],
        "hedr_num_records": validation["hedr_num_records"],
        "records_count": validation["records_count"],
        "grups_count": validation["grups_count"],
        "globals": {edid: f"0x{fid:08X}" for fid, edid, _ in glob_defs},
        "keywords": {edid: f"0x{fid:08X}" for fid, edid in kywd_defs},
        "factions": {edid: f"0x{fid:08X}" for fid, edid, _, _ in fact_defs},
        "packages": {edid: f"0x{fid:08X}" for fid, edid, *_ in pack_defs},
        "formlists": {edid: f"0x{fid:08X}" for fid, edid, _ in flst_defs},
        "holding_cell": {
            "edid": "SkyLive_HoldingCell",
            "form_id": f"0x{FID_CELL_HOLDING:08X}",
            "marker_fid": f"0x{FID_REFR_MARKER:08X}",
            "coc_marker_fid": f"0x{FID_REFR_COC:08X}",
        },
        "controller_quest": {
            "edid": "SkyLive_SandboxController",
            "form_id": f"0x{FID_QUST_CONTROLLER:08X}",
        },
        "suppressed_skyrim_quests": suppressed_manifest,
        "migrant_slots": migrant_manifest_slots,
        "resident_replacements": resident_manifest,
        "banish_stock_refs": banish_stock_refs,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Build SkyLiveSandbox.esp (SSE Form Version 44)")
    p.add_argument("--data-dir", default="Data")
    p.add_argument("--out-esp", default="src/skylive/output/stage3/SkyLiveSandbox.esp")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument("--allow-live-data", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    snap = Path(args.snapshot) if args.snapshot else None
    rep = build_sandbox_esp(
        data_dir=Path(args.data_dir),
        out_esp=Path(args.out_esp),
        snapshot_path=snap,
        allow_live_data=args.allow_live_data,
    )
    print(
        f"Built {rep['esp_path']} ({rep['bytes']} bytes, "
        f"records={rep['records_count']}, grups={rep['grups_count']}, "
        f"migrant_slots={len(rep['migrant_slots'])}, "
        f"qust_overrides={len(rep['suppressed_skyrim_quests'])})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
