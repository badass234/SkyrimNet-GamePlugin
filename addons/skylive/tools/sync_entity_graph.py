#!/usr/bin/env python3
"""SkyLive Stage 2: Safe, idempotent entity_graph.db synchronization engine."""

from __future__ import annotations

import argparse
import json
import re
import shutil
import sqlite3
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from skylive_bio_common import (  # noqa: E402
    build_snapshot_indexes,
    canonical_form_key,
    normalize_name_key,
)

SKYLIVE_EDGE_SOURCES = ("skylive_rel", "skylive_loc", "skylive_rumor")


def is_inside_live_data_dir(target_db: Path, source_db: Path) -> bool:
    """Return True if target_db resolves inside game Data/ or overwrites source_db."""
    resolved_target = target_db.resolve()
    resolved_source = source_db.resolve()
    if resolved_target == resolved_source:
        return True
    parts_low = [p.lower() for p in resolved_target.parts]
    for i, part in enumerate(parts_low):
        if part == "data" and i + 1 < len(parts_low) and parts_low[i + 1] == "skse":
            return True
    return False


def clone_sqlite_db(source_db: Path, target_db: Path) -> None:
    """Create a fresh standalone SQLite clone of `source_db` at `target_db`."""
    if not source_db.is_file():
        raise FileNotFoundError(f"Source entity_graph.db not found: {source_db}")
    target_db.parent.mkdir(parents=True, exist_ok=True)
    for sidecar in (target_db, Path(f"{target_db}-wal"), Path(f"{target_db}-shm")):
        if sidecar.exists():
            sidecar.unlink()
    src_uri = f"file:{source_db.resolve()}?mode=ro"
    src_con = sqlite3.connect(src_uri, uri=True, timeout=30.0)
    try:
        dst_con = sqlite3.connect(str(target_db), timeout=30.0)
        try:
            src_con.backup(dst_con)
            dst_con.execute("PRAGMA journal_mode=DELETE;")
            dst_con.commit()
        finally:
            dst_con.close()
    finally:
        src_con.close()


def group_snapshot_npcs_by_form_key(
    npcs: list[dict[str, Any]],
) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]], dict[int, str]]:
    """
    Deduplicate snapshot NPCs by `form_key.lower()`.

    For recycled migrant slots, the highest `(migrant_generation, uid)` becomes
    active while prior generations are archived. Returns `(active_by_fk,
    archived_by_fk, active_uid_to_fk)`.
    """
    grouped: dict[str, list[dict[str, Any]]] = {}
    for npc in npcs:
        fk = (npc.get("form_key") or "").strip().lower()
        if not fk:
            continue
        grouped.setdefault(fk, []).append(npc)

    active_by_fk: dict[str, dict[str, Any]] = {}
    archived_by_fk: dict[str, list[dict[str, Any]]] = {}
    active_uid_to_fk: dict[int, str] = {}

    for fk, items in grouped.items():
        if len(items) == 1:
            chosen = items[0]
            prior: list[dict[str, Any]] = []
        else:
            sorted_items = sorted(
                items,
                key=lambda n: (
                    int(n.get("migrant_generation", 0)),
                    int(n.get("uid", 0)),
                ),
            )
            chosen = sorted_items[-1]
            prior = sorted_items[:-1]
        active_by_fk[fk] = chosen
        active_uid_to_fk[int(chosen["uid"])] = fk
        if prior:
            archived_by_fk[fk] = [
                {
                    "uid": int(p["uid"]),
                    "generation": int(p.get("migrant_generation", 0)),
                    "name_ru": p.get("name_ru", ""),
                    "alive": bool(p.get("alive", False)),
                    "death_info": p.get("death_info"),
                }
                for p in prior
            ]
    return active_by_fk, archived_by_fk, active_uid_to_fk


def sync_entity_graph(
    snapshot_path: Path,
    source_db: Path,
    target_db: Path,
    out_dir: Path,
    allow_live_data: bool = False,
    in_place: bool = False,
    sandbox_manifest_path: Path | None = None,
) -> dict[str, Any]:
    t0 = time.perf_counter()
    if is_inside_live_data_dir(target_db, source_db) and not allow_live_data:
        raise PermissionError(
            f"Refusing to write inside live Data/ or source DB ({target_db}). "
            "Use a staged output path or pass --allow-live-data."
        )

    if not in_place or not target_db.is_file():
        clone_sqlite_db(source_db, target_db)

    snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
    idx = build_snapshot_indexes(snapshot)
    tmap = idx["terrains_by_id"]
    sim_ts = float(snapshot.get("tick", 0))

    active_by_fk, archived_by_fk, active_uid_to_fk = group_snapshot_npcs_by_form_key(
        snapshot.get("npcs", [])
    )

    con = sqlite3.connect(str(target_db), timeout=30.0)
    try:
        con.execute("PRAGMA journal_mode=WAL;")
        existing_nodes: dict[str, tuple[Any, ...]] = {
            row[0].lower(): row
            for row in con.execute(
                "SELECT node_id, name, normalized_name, editor_id, gender, is_unique, "
                "is_alive, location, factions_json, aliases_json, metadata_json FROM nodes"
            ).fetchall()
        }

        upsert_rows: list[tuple[Any, ...]] = []
        reincarnated_count = len(archived_by_fk)
        migrant_slots_synced = 0

        for fk, npc in active_by_fk.items():
            prev = existing_nodes.get(fk)
            cur_tid = npc.get("current_terrain", "")
            home_tid = npc.get("home_terrain", "")
            cur_loc_ru = tmap.get(cur_tid, {}).get("name_ru") or cur_tid
            home_loc_ru = tmap.get(home_tid, {}).get("name_ru") or home_tid
            name_ru = (npc.get("name_ru") or "").strip() or fk
            name_en = (npc.get("name_en") or "").strip()
            norm_ru = normalize_name_key(name_ru)
            editor_id = npc.get("editor_id") or (prev[3] if prev else "")
            gender = (npc.get("gender") or (prev[4] if prev else "U") or "U").upper()
            is_alive_int = 1 if npc.get("alive", True) else 0
            is_migrant = bool(npc.get("is_migrant", False))
            if is_migrant:
                migrant_slots_synced += 1

            # Factions union
            factions: list[str] = []
            if prev and prev[8]:
                try:
                    factions = list(json.loads(prev[8]))
                except json.JSONDecodeError:
                    factions = []
            if is_migrant:
                # Clear stale non-skylive factions and old hold memberships on reincarnation
                factions = [f for f in factions if not f.startswith("role:") and not f.startswith("Hold_")]
            for tag in (npc.get("faction_id", ""), f"role:{npc.get('role', 'citizen')}"):
                if tag and tag not in factions:
                    factions.append(tag)

            # Aliases
            aliases: list[str] = []
            if prev and prev[9] and not is_migrant:
                try:
                    aliases = list(json.loads(prev[9]))
                except json.JSONDecodeError:
                    aliases = []
            if name_en and name_en != name_ru and name_en not in aliases:
                aliases.append(name_en)
            first_tok = name_ru.split()[0] if " " in name_ru else ""
            if first_tok and len(first_tok) >= 3 and first_tok not in aliases:
                aliases.append(first_tok)

            # Metadata merge
            meta: dict[str, Any] = {}
            if prev and prev[10]:
                try:
                    meta = json.loads(prev[10])
                except json.JSONDecodeError:
                    meta = {}
            if not isinstance(meta, dict):
                meta = {}
            meta["skylive"] = {
                "uid": int(npc["uid"]),
                "role": npc.get("role", "citizen"),
                "level": int(npc.get("level", 1)),
                "gear_tier": int(npc.get("gear_tier", 1)),
                "gold": int(npc.get("gold", 0)),
                "debt_gold": int(npc.get("debt_gold", 0)),
                "fame": int(npc.get("fame", 0)),
                "kills": int(npc.get("kills", 0)),
                "completed_contracts": int(npc.get("completed_contracts", 0)),
                "expeditions_completed": int(npc.get("expeditions_completed", 0)),
                "faction_id": npc.get("faction_id", ""),
                "home_terrain_id": home_tid,
                "home_terrain_ru": home_loc_ru,
                "current_terrain_id": cur_tid,
                "is_migrant": is_migrant,
                "migrant_slot_id": int(npc.get("migrant_slot_id", -1)),
                "migrant_generation": int(npc.get("migrant_generation", 0)),
                "death_info": npc.get("death_info"),
                "world_date_ru": idx["date_ru"],
            }
            if fk in archived_by_fk:
                meta["previous_generations"] = archived_by_fk[fk]

            canonical_node_id = prev[0] if prev else canonical_form_key(npc.get("form_key", fk))
            upsert_rows.append(
                (
                    canonical_node_id,
                    name_ru,
                    norm_ru,
                    editor_id,
                    gender,
                    1,  # is_unique
                    is_alive_int,
                    cur_loc_ru,
                    json.dumps(factions, ensure_ascii=False),
                    json.dumps(aliases, ensure_ascii=False),
                    json.dumps(meta, ensure_ascii=False),
                )
            )

        con.executemany(
            """
            INSERT INTO nodes(
                node_id, name, normalized_name, editor_id, gender,
                is_unique, is_alive, location, factions_json, aliases_json, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                name = excluded.name,
                normalized_name = excluded.normalized_name,
                editor_id = excluded.editor_id,
                gender = excluded.gender,
                is_unique = excluded.is_unique,
                is_alive = excluded.is_alive,
                location = excluded.location,
                factions_json = excluded.factions_json,
                aliases_json = excluded.aliases_json,
                metadata_json = excluded.metadata_json
            """,
            upsert_rows,
        )

        # Build canonical node_id map (preserving exact case if existing row had it)
        fk_to_node_id: dict[str, str] = {
            row[0].lower(): row[0]
            for row in con.execute("SELECT node_id FROM nodes").fetchall()
        }

        # Idempotently purge prior SkyLive edges before rebuilding
        con.execute("DELETE FROM edges WHERE source IN ('skylive_rel', 'skylive_loc', 'skylive_rumor')")

        edges_by_id: dict[str, tuple[Any, ...]] = {}
        rel_edge_count = 0
        loc_edge_count = 0
        rumor_edge_count = 0

        def add_edge(
            edge_id: str,
            src: str,
            dst: str,
            edge_type: str,
            quest_id: str,
            role: str,
            direct_part: int,
            location: str,
            group_size: int,
            source: str,
            metadata: dict[str, Any],
        ) -> bool:
            if src == dst or edge_id in edges_by_id:
                return False
            edges_by_id[edge_id] = (
                edge_id,
                src,
                dst,
                edge_type,
                quest_id,
                role,
                direct_part,
                location,
                group_size,
                sim_ts,
                source,
                json.dumps(metadata, ensure_ascii=False),
            )
            return True

        # A. Direct relationship + debt edges (bidirectional)
        for fk, npc in active_by_fk.items():
            src_nid = fk_to_node_id.get(fk)
            if not src_nid:
                continue
            home_ru = tmap.get(npc.get("home_terrain", ""), {}).get("name_ru", "")

            for rel in npc.get("relationships") or []:
                tuid = int(rel.get("target_uid") or 0)
                dst_fk = active_uid_to_fk.get(tuid)
                if not dst_fk:
                    continue
                dst_nid = fk_to_node_id.get(dst_fk)
                if not dst_nid or dst_nid == src_nid:
                    continue
                kind = (rel.get("kind") or "Friend").strip()
                role_lbl = kind.lower()
                pair = sorted([src_nid, dst_nid])
                eid_fwd = f"skylive_rel:{pair[0]}:{pair[1]}:{role_lbl}:f"
                eid_rev = f"skylive_rel:{pair[0]}:{pair[1]}:{role_lbl}:r"
                meta = {"kind": kind, "origin": "worldgen_10y"}
                if add_edge(eid_fwd, src_nid, dst_nid, "relationship", "skylive_worldgen", role_lbl, 1, home_ru, 2, "skylive_rel", meta):
                    rel_edge_count += 1
                if add_edge(eid_rev, dst_nid, src_nid, "relationship", "skylive_worldgen", role_lbl, 1, home_ru, 2, "skylive_rel", meta):
                    rel_edge_count += 1

            cred_uid = int(npc.get("creditor_uid") or 0)
            debt = int(npc.get("debt_gold") or 0)
            if debt > 0 and cred_uid in active_uid_to_fk:
                cred_nid = fk_to_node_id.get(active_uid_to_fk[cred_uid])
                if cred_nid and cred_nid != src_nid:
                    eid_d = f"skylive_rel:debt:{src_nid}->{cred_nid}"
                    eid_c = f"skylive_rel:debt:{cred_nid}->{src_nid}"
                    dmeta = {"debt_gold": debt, "origin": "worldgen_10y"}
                    if add_edge(eid_d, src_nid, cred_nid, "relationship", "skylive_debt", "creditor", 1, home_ru, 2, "skylive_rel", dmeta):
                        rel_edge_count += 1
                    if add_edge(eid_c, cred_nid, src_nid, "relationship", "skylive_debt", "debtor", 1, home_ru, 2, "skylive_rel", dmeta):
                        rel_edge_count += 1

        # B. Co-resident same_location edges (bidirectional via top civic anchors per settlement)
        living_by_terrain: dict[str, list[tuple[str, dict[str, Any]]]] = {}
        for fk, npc in active_by_fk.items():
            if not npc.get("alive", True):
                continue
            htid = npc.get("home_terrain", "")
            if htid and fk in fk_to_node_id:
                living_by_terrain.setdefault(htid, []).append((fk_to_node_id[fk], npc))

        for htid, residents in sorted(living_by_terrain.items()):
            if len(residents) < 2:
                continue
            loc_ru = tmap.get(htid, {}).get("name_ru") or htid
            ranked = sorted(
                residents,
                key=lambda item: (
                    -int(item[1].get("fame", 0)),
                    -int(item[1].get("completed_contracts", 0)),
                    item[0],
                ),
            )
            anchors = ranked[: min(4, len(ranked))]
            peers = ranked[: min(30, len(ranked))]
            gsize = len(residents)
            for anc_nid, _anc_npc in anchors:
                for peer_nid, _peer_npc in peers:
                    if anc_nid == peer_nid:
                        continue
                    pair = sorted([anc_nid, peer_nid])
                    eid_a = f"skylive_loc:{htid}:{pair[0]}->{pair[1]}"
                    eid_b = f"skylive_loc:{htid}:{pair[1]}->{pair[0]}"
                    lmeta = {"terrain_id": htid}
                    if add_edge(eid_a, anc_nid, peer_nid, "same_location", "", "co_resident", 0, loc_ru, gsize, "skylive_loc", lmeta):
                        loc_edge_count += 1
                    if add_edge(eid_b, peer_nid, anc_nid, "same_location", "", "co_resident", 0, loc_ru, gsize, "skylive_loc", lmeta):
                        loc_edge_count += 1

        # C. Rumor edges (`heard_rumor` connecting local residents to NPCs named in rumors)
        name_lookup: list[tuple[re.Pattern[str], str]] = []
        for fk, npc in active_by_fk.items():
            if fk not in fk_to_node_id:
                continue
            nru = (npc.get("name_ru") or "").strip()
            if " " in nru or len(nru) >= 7:
                pat = re.compile(rf"(?<![А-Яа-яЁё]){re.escape(nru)}(?![А-Яа-яЁё])")
                name_lookup.append((pat, fk_to_node_id[fk]))

        rumors_by_t = idx["rumors_by_terrain"]
        for tid, rumors in rumors_by_t.items():
            residents = living_by_terrain.get(tid, [])
            if not residents:
                continue
            loc_ru = tmap.get(tid, {}).get("name_ru") or tid
            listeners = sorted(
                residents,
                key=lambda item: (-int(item[1].get("fame", 0)), item[0]),
            )[:4]
            for ridx, rtext in enumerate(rumors[:8]):
                subjects: list[str] = []
                for pat, subj_nid in name_lookup:
                    if pat.search(rtext):
                        subjects.append(subj_nid)
                        if len(subjects) >= 3:
                            break
                for subj_nid in subjects:
                    for list_nid, _ in listeners:
                        if list_nid == subj_nid:
                            continue
                        eid_l = f"skylive_rumor:{tid}:{ridx}:{list_nid}->{subj_nid}"
                        eid_s = f"skylive_rumor:{tid}:{ridx}:{subj_nid}->{list_nid}"
                        rmeta = {"rumor": rtext[:200], "terrain_id": tid}
                        if add_edge(eid_l, list_nid, subj_nid, "heard_rumor", "", "rumor_subject", 0, loc_ru, len(listeners) + 1, "skylive_rumor", rmeta):
                            rumor_edge_count += 1
                        if add_edge(eid_s, subj_nid, list_nid, "heard_rumor", "", "rumor_listener", 0, loc_ru, len(listeners) + 1, "skylive_rumor", rmeta):
                            rumor_edge_count += 1

        con.executemany(
            """
            INSERT INTO edges(
                edge_id, src, dst, edge_type, quest_id, role,
                direct_participant, location, group_size, timestamp, source, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(edge_id) DO UPDATE SET
                edge_type = excluded.edge_type,
                quest_id = excluded.quest_id,
                role = excluded.role,
                direct_participant = excluded.direct_participant,
                location = excluded.location,
                group_size = excluded.group_size,
                timestamp = excluded.timestamp,
                source = excluded.source,
                metadata_json = excluded.metadata_json
            """,
            list(edges_by_id.values()),
        )
        # Optional sandbox manifest purge: banish replaced stock NPCs & suppressed quests, collapse 000Axx dups
        if sandbox_manifest_path and sandbox_manifest_path.is_file():
            try:
                sm = json.loads(sandbox_manifest_path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                sm = {}
            banished_fks: set[str] = set()
            for rr in sm.get("resident_replacements") or []:
                sn = rr.get("stock_npc") if isinstance(rr, dict) else None
                if isinstance(sn, dict) and sn.get("form_key"):
                    banished_fks.add(str(sn["form_key"]).strip().lower())
            for b in sm.get("banish_stock_refs") or []:
                bfk = str(b.get("form_key") if isinstance(b, dict) else b or "").strip().lower()
                if bfk:
                    banished_fks.add(bfk)
            suppressed_q: set[str] = {"MS01", "MG01", "CWSiege"}
            for sq in sm.get("suppressed_skyrim_quests") or []:
                if isinstance(sq, dict) and sq.get("edid"):
                    suppressed_q.add(str(sq["edid"]))

            # Mark banished nodes dead & prune edges referencing them or suppressed quests
            all_node_rows = con.execute("SELECT node_id, metadata_json FROM nodes").fetchall()
            banished_nids: list[str] = []
            for nid_raw, m_raw in all_node_rows:
                nid_low = str(nid_raw).lower()
                if nid_low in banished_fks:
                    banished_nids.append(str(nid_raw))
                    try:
                        mobj = json.loads(m_raw or "{}")
                        if not isinstance(mobj, dict):
                            mobj = {}
                    except json.JSONDecodeError:
                        mobj = {}
                    mobj["banished_by_skylive"] = True
                    con.execute(
                        "UPDATE nodes SET is_alive = 0, metadata_json = ? WHERE node_id = ?",
                        (json.dumps(mobj, ensure_ascii=False), nid_raw),
                    )
                elif nid_low.startswith(("skylive_sandbox.esp:000a", "skylivesandbox.esp:000a")):
                    con.execute("DELETE FROM edges WHERE src = ? OR dst = ?", (nid_raw, nid_raw))
                    con.execute("DELETE FROM nodes WHERE node_id = ?", (nid_raw,))
            for bnid in banished_nids:
                con.execute("DELETE FROM edges WHERE src = ? OR dst = ?", (bnid, bnid))
            for sq_edid in suppressed_q:
                con.execute("DELETE FROM edges WHERE source = 'esm_qust' AND quest_id = ?", (sq_edid,))

        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        con.execute("PRAGMA journal_mode=DELETE;")
        con.commit()

        total_nodes = int(con.execute("SELECT COUNT(*) FROM nodes").fetchone()[0])
        total_edges = int(con.execute("SELECT COUNT(*) FROM edges").fetchone()[0])
    finally:
        con.close()

    elapsed_ms = (time.perf_counter() - t0) * 1000.0
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "world_date_ru": idx["date_ru"],
        "source_db": str(source_db),
        "target_db": str(target_db),
        "nodes_total": total_nodes,
        "nodes_upserted": len(upsert_rows),
        "migrant_slots_synced": migrant_slots_synced,
        "reincarnated_slots_archived": reincarnated_count,
        "edges_total": total_edges,
        "skylive_edges_written": len(edges_by_id),
        "skylive_rel_edges": rel_edge_count,
        "skylive_loc_edges": loc_edge_count,
        "skylive_rumor_edges": rumor_edge_count,
        "elapsed_ms": round(elapsed_ms, 2),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "graph_sync_report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Clone and sync SkyrimNet entity_graph.db with SkyLive snapshot")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument(
        "--source-db",
        default="Data/SKSE/Plugins/SkyrimNet/tools/entity-guardrail-proxy/entity_graph.db",
    )
    p.add_argument("--target-db", default="")
    p.add_argument("--out-dir", default="src/skylive/output/stage2")
    p.add_argument("--allow-live-data", action="store_true")
    p.add_argument("--in-place", action="store_true")
    p.add_argument("--sandbox-manifest", default="")
    ns = p.parse_args(argv)
    if not ns.target_db:
        ns.target_db = str(Path(ns.out_dir) / "entity_graph_skylive.db")
    return ns


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    rep = sync_entity_graph(
        snapshot_path=Path(args.snapshot),
        source_db=Path(args.source_db),
        target_db=Path(args.target_db),
        out_dir=Path(args.out_dir),
        allow_live_data=args.allow_live_data,
        in_place=args.in_place,
        sandbox_manifest_path=Path(args.sandbox_manifest) if args.sandbox_manifest else None,
    )
    print(
        f"entity_graph synced ({rep['elapsed_ms']}ms): nodes={rep['nodes_total']} (upserted={rep['nodes_upserted']}, "
        f"migrant_slots={rep['migrant_slots_synced']}, archived={rep['reincarnated_slots_archived']}) | "
        f"edges={rep['edges_total']} (rel={rep['skylive_rel_edges']}, loc={rep['skylive_loc_edges']}, "
        f"rumor={rep['skylive_rumor_edges']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
