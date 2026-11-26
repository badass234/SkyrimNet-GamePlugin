#!/usr/bin/env python3
"""SkyLive Stage 5: Live runtime event bridge for SkyrimNet, entity_graph, and SkyPatcher."""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from skylive_bio_common import (  # noqa: E402
    build_deterministic_blocks,
    build_snapshot_indexes,
    canonical_form_key,
    compute_facts_hash,
    form_hex_suffix,
    form_key_to_skypatcher,
    normalize_name_key,
    race_ru,
    render_prompt_card,
    role_ru,
    transliterate_to_latin_slug,
    validate_prompt_blocks,
)
from skylive_destiny_gen import (  # noqa: E402
    DEFAULT_DIALOGUE_PROMPT,
    DEFAULT_GODS_SKNPACK,
    DEFAULT_INSTRUCTIONS_PROMPT,
    DEFAULT_OPENROUTER_YAML,
    apply_patron_state_update,
    assert_safe_destiny_target,
    atomic_write_text,
    build_initial_placeholder_hints,
    build_patron_runtime_hints,
    candidate_node_ids,
    evaluate_destiny_progression,
    generate_destiny_dossier,
    load_dossier,
    normalize_sandbox_form_key,
    render_patron_voice_submodule,
    render_player_destiny_submodule,
    render_world_echoes_submodule,
    reweave_dossier_on_anchor_deaths,
    sanitize_inja_literal,
    sanitize_inja_text,
    write_destiny_outputs,
)
from skyrimnet_memory_reset import (  # noqa: E402
    ensure_safe_target_db,
    find_newest_skyrimnet_db,
    purge_reincarnated_slots,
)
from sync_entity_graph import clone_sqlite_db  # noqa: E402


_MAJOR_SETTLEMENTS_RU = frozenset({
    "Вайтран",
    "Солитьюд",
    "Виндхельм",
    "Рифтен",
    "Маркарт",
    "Данстар",
    "Фолкрит",
    "Морфал",
    "Винтерхолд",
    "Воронья Скала",
    "Ривервуд",
    "Айварстед",
    "Рорикстед",
    "Драконий Мост",
})

_DEFAULT_CONVERSATION_LOG = (
    TOOLS_DIR.parents[2] / "Data" / "SKSE" / "Plugins" / "SkyrimNet" / "logs" / "conversation_log.log"
)
_DEFAULT_SANDBOX_MANIFEST_LIVE = (
    TOOLS_DIR.parents[2] / "Data" / "SKSE" / "Plugins" / "SkyLive" / "skylive_sandbox_manifest.json"
)
_DEFAULT_SANDBOX_MANIFEST_STAGE3 = (
    TOOLS_DIR.parents[2] / "src" / "skylive" / "output" / "stage3" / "skylive_sandbox_manifest.json"
)

_DESTINY_MGR_LOCK = threading.Lock()
_DESTINY_IO_LOCKS: dict[str, threading.RLock] = {}
_GRAPH_DB_LOCKS: dict[str, threading.RLock] = {}
_DESTINY_JOBS: dict[tuple[str, str], threading.Thread] = {}
_DESTINY_PENDING: dict[tuple[str, str], dict[str, Any]] = {}
_DESTINY_RESULTS: dict[tuple[str, str], dict[str, Any]] = {}


def _get_io_lock(key_path: Path, lock_map: dict[str, threading.RLock]) -> threading.RLock:
    resolved = str(key_path.resolve())
    with _DESTINY_MGR_LOCK:
        lk = lock_map.get(resolved)
        if lk is None:
            lk = threading.RLock()
            lock_map[resolved] = lk
        return lk


def _post_proxy_reload(proxy_reload_url: str) -> bool:
    if not proxy_reload_url:
        return False
    try:
        req = urllib.request.Request(proxy_reload_url, data=b"", method="POST")
        with urllib.request.urlopen(req, timeout=2.0) as resp:
            return 200 <= resp.status < 300
    except Exception:
        return False


def wait_for_destiny_jobs(timeout: float = 15.0) -> bool:
    """Wait for any background destiny cascade/reweave worker threads to finish."""
    deadline = time.monotonic() + max(0.0, timeout)
    while True:
        with _DESTINY_MGR_LOCK:
            alive = [(k, t) for k, t in _DESTINY_JOBS.items() if t.is_alive()]
        if not alive:
            return True
        rem = deadline - time.monotonic()
        if rem <= 0:
            return False
        _, thread = alive[0]
        thread.join(timeout=min(0.25, rem))


def load_terrain_metadata(world_graph_path: Path | None) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Build lookup maps by `terrain_id` and by Russian settlement name."""
    by_id: dict[str, dict[str, Any]] = {}
    ru_to_en: dict[str, str] = {}
    if world_graph_path and world_graph_path.is_file():
        try:
            wg = json.loads(world_graph_path.read_text(encoding="utf-8"))
            for t in wg.get("smart_terrains", []):
                tid = str(t.get("id") or "").strip()
                if not tid:
                    continue
                by_id[tid] = t
                tru = str(t.get("name_ru") or "").strip()
                ten = str(t.get("name_en") or "").strip()
                if tru and ten:
                    ru_to_en[tru] = ten
        except (OSError, json.JSONDecodeError):
            pass
    return by_id, ru_to_en


def load_faction_names_ru(snapshot_path: Path | None) -> dict[str, str]:
    if snapshot_path and snapshot_path.is_file():
        try:
            snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
            return {str(k): str(v) for k, v in (snap.get("faction_names_ru") or {}).items()}
        except (OSError, json.JSONDecodeError):
            pass
    return {}


def default_bridge_state() -> dict[str, Any]:
    return {
        "event_log_path": "",
        "byte_offset": 0,
        "last_seq": 0,
        "total_events_processed": 0,
        "world_date_ru": "",
        "recent_live_rumors": [],
        "recent_deaths": [],
        "recent_contracts": [],
        "recent_arrivals": [],
        "terrain_rumors": {},
        "destiny": {
            "active_save_id": "",
            "dead_form_keys": [],
            "latest_patron_state": {},
        },
    }


def load_bridge_state(path: Path) -> dict[str, Any]:
    st = default_bridge_state()
    if path.is_file():
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                st.update(raw)
        except (OSError, json.JSONDecodeError):
            pass
    return st


def read_incremental_jsonl(
    event_log_path: Path | None,
    state: dict[str, Any],
) -> tuple[list[dict[str, Any]], int, int]:
    """Read complete newly appended JSONL lines starting from persisted `byte_offset`."""
    if event_log_path is None or not event_log_path.is_file():
        return [], 0, int(state.get("last_seq", 0))

    resolved = str(event_log_path.resolve())
    file_size = event_log_path.stat().st_size
    offset = int(state.get("byte_offset", 0))
    last_seq = int(state.get("last_seq", 0))

    if state.get("event_log_path") != resolved:
        offset = 0
        last_seq = 0
        state["event_log_path"] = resolved
    elif file_size < offset:
        # Log file rotated or truncated
        offset = 0
        last_seq = 0

    if file_size <= offset:
        return [], offset, last_seq

    with event_log_path.open("rb") as f:
        f.seek(offset)
        raw_bytes = f.read()

    last_nl = raw_bytes.rfind(b"\n")
    if last_nl < 0:
        return [], offset, last_seq

    complete_bytes = raw_bytes[: last_nl + 1]
    new_offset = offset + len(complete_bytes)
    events: list[dict[str, Any]] = []
    for raw_line in complete_bytes.decode("utf-8", errors="replace").splitlines():
        s = raw_line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            continue
        if not isinstance(obj, dict):
            continue
        seq = int(obj.get("seq") or 0)
        if seq > 0 and seq <= last_seq:
            continue
        if seq > last_seq:
            last_seq = seq
        events.append(obj)
    return events, new_offset, last_seq


def _append_ring(items: list[str], entry: str, cap: int) -> None:
    clean = sanitize_inja_text(entry)
    if not clean:
        return
    if clean in items:
        items.remove(clean)
    items.insert(0, clean)
    del items[cap:]


def _ensure_entity_graph_schema(con: sqlite3.Connection) -> None:
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS nodes (
            node_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            normalized_name TEXT NOT NULL,
            editor_id TEXT,
            gender TEXT NOT NULL,
            is_unique INTEGER NOT NULL,
            is_alive INTEGER NOT NULL,
            location TEXT,
            factions_json TEXT,
            aliases_json TEXT,
            metadata_json TEXT
        )
        """
    )
    con.execute(
        """
        CREATE TABLE IF NOT EXISTS edges (
            edge_id TEXT PRIMARY KEY,
            src TEXT NOT NULL,
            dst TEXT NOT NULL,
            edge_type TEXT NOT NULL,
            quest_id TEXT,
            role TEXT,
            direct_participant INTEGER NOT NULL,
            location TEXT,
            group_size INTEGER NOT NULL,
            timestamp REAL NOT NULL,
            source TEXT,
            metadata_json TEXT
        )
        """
    )
    con.execute("CREATE INDEX IF NOT EXISTS idx_nodes_norm ON nodes(normalized_name);")
    con.execute("CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src);")
    con.execute("CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst);")
    con.execute("CREATE INDEX IF NOT EXISTS idx_edges_quest ON edges(quest_id);")


def _resolve_existing_node_id(con: sqlite3.Connection, fk_map: dict[str, str], form_key: str) -> str | None:
    for cand in candidate_node_ids(form_key):
        hit = fk_map.get(cand.lower())
        if hit:
            return hit
    return None


def _upsert_bidir_edge(
    con: sqlite3.Connection,
    *,
    prefix: str,
    node_a: str,
    node_b: str,
    edge_type: str,
    quest_id: str,
    role_ab: str,
    role_ba: str,
    direct_participant: int,
    location: str,
    group_size: int,
    timestamp: float,
    source: str,
    metadata: dict[str, Any],
) -> int:
    if not node_a or not node_b or node_a == node_b:
        return 0
    meta_str = json.dumps(metadata, ensure_ascii=False)
    rows = [
        (
            f"{prefix}:{node_a}->{node_b}",
            node_a,
            node_b,
            edge_type,
            quest_id,
            role_ab,
            direct_participant,
            location,
            group_size,
            timestamp,
            source,
            meta_str,
        ),
        (
            f"{prefix}:{node_b}->{node_a}",
            node_b,
            node_a,
            edge_type,
            quest_id,
            role_ba,
            direct_participant,
            location,
            group_size,
            timestamp,
            source,
            meta_str,
        ),
    ]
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
        rows,
    )
    return 2


def update_entity_graph_incremental(
    graph_db: Path,
    events: list[dict[str, Any]],
    *,
    fallback_graph_db: Path | None = None,
    allow_live_data: bool = False,
) -> dict[str, int]:
    """Incrementally apply live deaths, reincarnations, feuds, and rumors to `entity_graph_skylive.db`."""
    stats = {
        "nodes_marked_dead": 0,
        "migrants_reincarnated": 0,
        "edges_upserted": 0,
        "stale_edges_deleted": 0,
    }
    ensure_safe_target_db(graph_db, source_db=fallback_graph_db, allow_live_data=allow_live_data)

    if not graph_db.is_file() and fallback_graph_db and fallback_graph_db.is_file():
        clone_sqlite_db(fallback_graph_db, graph_db)

    if not graph_db.is_file():
        graph_db.parent.mkdir(parents=True, exist_ok=True)
        con_init = sqlite3.connect(str(graph_db), timeout=30.0)
        try:
            _ensure_entity_graph_schema(con_init)
            con_init.commit()
        finally:
            con_init.close()

    if not events:
        return stats

    with _get_io_lock(graph_db, _GRAPH_DB_LOCKS):
        con = sqlite3.connect(str(graph_db), timeout=30.0)
        try:
            con.execute("PRAGMA journal_mode=WAL;")
            _ensure_entity_graph_schema(con)

            fk_map: dict[str, str] = {
                row[0].lower(): row[0] for row in con.execute("SELECT node_id FROM nodes").fetchall()
            }

            con.execute("BEGIN")
            try:
                for ev in events:
                    etype = str(ev.get("event") or "")
                    tick_ts = float(ev.get("tick") or 0.0)
                    date_ru = str(ev.get("date_ru") or "")

                    if etype == "npc_death":
                        v_fk = str(ev.get("victim_form_key") or "")
                        v_nid = _resolve_existing_node_id(con, fk_map, v_fk)
                        loc_ru = str(ev.get("terrain_ru") or "").strip()
                        killer_fk = str(ev.get("killer_form_key") or "")
                        killer_desc = str(ev.get("killer_desc_ru") or "")

                        if v_nid:
                            row = con.execute(
                                "SELECT location, metadata_json FROM nodes WHERE node_id = ?",
                                (v_nid,),
                            ).fetchone()
                            meta: dict[str, Any] = {}
                            if row and row[1]:
                                try:
                                    meta = json.loads(row[1])
                                except json.JSONDecodeError:
                                    meta = {}
                            if not isinstance(meta, dict):
                                meta = {}
                            sl_meta = meta.get("skylive")
                            if not isinstance(sl_meta, dict):
                                sl_meta = {}
                            sl_meta["death_info"] = {
                                "death_tick": int(tick_ts),
                                "death_date_ru": date_ru,
                                "killer_form_key": killer_fk,
                                "killer_desc_ru": killer_desc,
                                "terrain_ru": loc_ru,
                            }
                            sl_meta["world_date_ru"] = date_ru or sl_meta.get("world_date_ru", "")
                            meta["skylive"] = sl_meta
                            new_loc = loc_ru or (row[0] if row else "")
                            con.execute(
                                "UPDATE nodes SET is_alive = 0, location = ?, metadata_json = ? WHERE node_id = ?",
                                (new_loc, json.dumps(meta, ensure_ascii=False), v_nid),
                            )
                            stats["nodes_marked_dead"] += 1

                        # BloodFeud edges against known killer
                        kil_nid = _resolve_existing_node_id(con, fk_map, killer_fk) if killer_fk else None
                        feud_nids: list[str] = []
                        for holder in ev.get("blood_feud_holders") or []:
                            av_nid = _resolve_existing_node_id(con, fk_map, str(holder.get("form_key") or ""))
                            if not av_nid:
                                continue
                            feud_nids.append(av_nid)
                            if kil_nid and kil_nid != av_nid:
                                stats["edges_upserted"] += _upsert_bidir_edge(
                                    con,
                                    prefix="skylive_live_rel:feud",
                                    node_a=av_nid,
                                    node_b=kil_nid,
                                    edge_type="relationship",
                                    quest_id="skylive_live_feud",
                                    role_ab="blood_feud",
                                    role_ba="blood_feud_target",
                                    direct_participant=1,
                                    location=loc_ru,
                                    group_size=2,
                                    timestamp=tick_ts,
                                    source="skylive_live_rel",
                                    metadata={"origin": "runtime", "victim": ev.get("victim_name_ru", ""), "date_ru": date_ru},
                                )

                        # Propagate death rumor edges among living locals at loc_ru
                        if loc_ru:
                            locals_rows = con.execute(
                                "SELECT node_id FROM nodes WHERE is_alive = 1 AND location = ? LIMIT 8",
                                (loc_ru,),
                            ).fetchall()
                            local_nids = [r[0] for r in locals_rows if r[0]]
                            for nid in feud_nids:
                                if nid not in local_nids:
                                    local_nids.append(nid)
                            if len(local_nids) >= 2:
                                anchor = local_nids[0]
                                for peer in local_nids[1:6]:
                                    stats["edges_upserted"] += _upsert_bidir_edge(
                                        con,
                                        prefix=f"skylive_live_rumor:death_{int(tick_ts)}",
                                        node_a=anchor,
                                        node_b=peer,
                                        edge_type="heard_rumor",
                                        quest_id="skylive_live_rumor",
                                        role_ab="death_rumor",
                                        role_ba="death_rumor",
                                        direct_participant=0,
                                        location=loc_ru,
                                        group_size=min(6, len(local_nids)),
                                        timestamp=tick_ts,
                                        source="skylive_live_rumor",
                                        metadata={"victim": ev.get("victim_name_ru", ""), "date_ru": date_ru},
                                    )

                    elif etype == "migrant_reincarnation":
                        fk = str(ev.get("form_key") or "")
                        slot_id = int(ev.get("slot_id", -1))
                        gen = int(ev.get("generation", 1))
                        new_name = str(ev.get("new_name_ru") or "").strip() or f"Переселенец #{slot_id + 1}"
                        gender = str(ev.get("gender") or "U").upper()[:1] or "U"
                        role = str(ev.get("role") or "citizen")
                        faction_id = str(ev.get("faction_id") or "")
                        home_ru = str(ev.get("home_terrain_ru") or ev.get("home_terrain_id") or "Скайрим")
                        home_id = str(ev.get("home_terrain_id") or "")
                        editor_id = f"SkyLive_Migrant_{slot_id + 1:04d}" if slot_id >= 0 else ""

                        slot_nid = _resolve_existing_node_id(con, fk_map, fk) or normalize_sandbox_form_key(fk)
                        prev_row = con.execute(
                            "SELECT editor_id, metadata_json FROM nodes WHERE node_id = ?",
                            (slot_nid,),
                        ).fetchone()
                        meta = {}
                        if prev_row and prev_row[1]:
                            try:
                                meta = json.loads(prev_row[1])
                            except json.JSONDecodeError:
                                meta = {}
                        if not isinstance(meta, dict):
                            meta = {}
                        if prev_row and prev_row[0]:
                            editor_id = prev_row[0]

                        prev_gens = meta.get("previous_generations")
                        if not isinstance(prev_gens, list):
                            prev_gens = []
                        prev_name = str(ev.get("prev_name_ru") or "").strip()
                        prev_uid = int(ev.get("prev_uid") or 0)
                        prev_gen = int(ev.get("prev_generation") or 0)
                        if prev_name or prev_uid:
                            prev_gens.append(
                                {
                                    "uid": prev_uid,
                                    "generation": prev_gen,
                                    "name_ru": prev_name,
                                    "alive": False,
                                    "replaced_at_tick": int(tick_ts),
                                }
                            )
                        meta["previous_generations"] = prev_gens
                        meta["skylive"] = {
                            "uid": int(ev.get("new_uid") or 0),
                            "role": role,
                            "level": int(ev.get("level") or 1),
                            "gear_tier": 1,
                            "gold": int(ev.get("gold") or 30),
                            "debt_gold": 0,
                            "fame": 0,
                            "kills": 0,
                            "completed_contracts": 0,
                            "expeditions_completed": 0,
                            "faction_id": faction_id,
                            "home_terrain_id": home_id,
                            "home_terrain_ru": home_ru,
                            "current_terrain_id": home_id,
                            "is_migrant": True,
                            "migrant_slot_id": slot_id,
                            "migrant_generation": gen,
                            "death_info": None,
                            "world_date_ru": date_ru,
                        }

                        # Delete stale SkyLive edges from prior slot occupant
                        cur_del = con.execute(
                            "DELETE FROM edges WHERE (src = ? OR dst = ?) AND source LIKE 'skylive_%'",
                            (slot_nid, slot_nid),
                        )
                        stats["stale_edges_deleted"] += cur_del.rowcount if cur_del.rowcount >= 0 else 0

                        factions = [t for t in (faction_id, f"role:{role}") if t]
                        aliases: list[str] = []
                        if " " in new_name:
                            first_tok = new_name.split()[0]
                            if len(first_tok) >= 3:
                                aliases.append(first_tok)

                        con.execute(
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
                            (
                                slot_nid,
                                new_name,
                                normalize_name_key(new_name),
                                editor_id,
                                gender,
                                1,
                                1,
                                home_ru,
                                json.dumps(factions, ensure_ascii=False),
                                json.dumps(aliases, ensure_ascii=False),
                                json.dumps(meta, ensure_ascii=False),
                            ),
                        )
                        fk_map[slot_nid.lower()] = slot_nid
                        stats["migrants_reincarnated"] += 1

                        # Link new migrant with living co-residents at destination settlement
                        peer_rows = con.execute(
                            "SELECT node_id FROM nodes WHERE is_alive = 1 AND location = ? AND node_id != ? LIMIT 4",
                            (home_ru, slot_nid),
                        ).fetchall()
                        for (peer_nid,) in peer_rows:
                            stats["edges_upserted"] += _upsert_bidir_edge(
                                con,
                                prefix=f"skylive_live_loc:gen{gen}",
                                node_a=slot_nid,
                                node_b=peer_nid,
                                edge_type="same_location",
                                quest_id="skylive_live_migration",
                                role_ab="co_resident",
                                role_ba="co_resident",
                                direct_participant=0,
                                location=home_ru,
                                group_size=4,
                                timestamp=tick_ts,
                                source="skylive_live_loc",
                                metadata={"generation": gen, "date_ru": date_ru},
                            )

                    elif etype in ("contract_completed", "chronicle_entry"):
                        loc_ru = str(ev.get("terrain_ru") or ev.get("issuer_terrain_ru") or "").strip()
                        nids: list[str] = []
                        for fk in ev.get("involved_form_keys") or []:
                            hit = _resolve_existing_node_id(con, fk_map, str(fk))
                            if hit and hit not in nids:
                                nids.append(hit)
                        if loc_ru and len(nids) < 4:
                            for (lnid,) in con.execute(
                                "SELECT node_id FROM nodes WHERE is_alive = 1 AND location = ? LIMIT 4",
                                (loc_ru,),
                            ).fetchall():
                                if lnid not in nids:
                                    nids.append(lnid)
                                if len(nids) >= 4:
                                    break
                        if len(nids) >= 2:
                            anchor = nids[0]
                            tag_id = int(ev.get("chronicle_id") or ev.get("task_id") or ev.get("seq") or 0)
                            for peer in nids[1:4]:
                                stats["edges_upserted"] += _upsert_bidir_edge(
                                    con,
                                    prefix=f"skylive_live_rumor:{etype}_{tag_id}",
                                    node_a=anchor,
                                    node_b=peer,
                                    edge_type="heard_rumor",
                                    quest_id="skylive_live_rumor",
                                    role_ab="world_rumor",
                                    role_ba="world_rumor",
                                    direct_participant=0,
                                    location=loc_ru,
                                    group_size=min(6, len(nids) + 2),
                                    timestamp=tick_ts,
                                    source="skylive_live_rumor",
                                    metadata={"date_ru": date_ru},
                                )

                con.commit()
            except Exception:
                con.rollback()
                raise
        finally:
            con.close()
    return stats


def _find_old_slot_prompt(char_dir: Path, slot_id: int) -> Path | None:
    if slot_id < 0 or not char_dir.is_dir():
        return None
    needle = f"SkyLive Migrant Slot={slot_id} "
    for pfile in char_dir.glob("*.prompt"):
        try:
            first_line = pfile.open("r", encoding="utf-8", errors="replace").readline()
        except OSError:
            continue
        if needle in first_line:
            return pfile
    return None


def apply_reincarnation_cards_and_ini(
    reinc_events: list[dict[str, Any]],
    death_events: list[dict[str, Any]],
    *,
    manifest_path: Path,
    char_dir: Path,
    skypatcher_ini_path: Path,
    terrains_by_id: dict[str, dict[str, Any]],
    faction_names_ru: dict[str, str],
) -> dict[str, Any]:
    """Swap migrant `.prompt` cards cleanly and refresh SkyPatcher active migrant INI."""
    now_iso = datetime.now(timezone.utc).isoformat()
    if manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    else:
        manifest = {
            "generated_at": now_iso,
            "world_date_ru": "",
            "total_slots_seen": 0,
            "active_living_migrants": 0,
            "reincarnations_detected": 0,
            "skypatcher_ini": str(skypatcher_ini_path),
            "slots": [],
        }

    slots: list[dict[str, Any]] = list(manifest.get("slots") or [])
    by_slot_id: dict[int, dict[str, Any]] = {}
    by_fk: dict[str, dict[str, Any]] = {}
    for entry in slots:
        sid = int(entry.get("slot_id", -1))
        fk = normalize_sandbox_form_key(str(entry.get("form_key") or ""))
        if sid >= 0:
            by_slot_id[sid] = entry
        if fk:
            by_fk[fk] = entry

    used_filenames: set[str] = {
        p.name.lower() for p in char_dir.glob("*.prompt")
    } if char_dir.is_dir() else set()
    char_dir.mkdir(parents=True, exist_ok=True)

    swapped = 0
    for ev in death_events:
        if not ev.get("is_migrant"):
            continue
        sid = int(ev.get("migrant_slot_id", -1))
        fk = normalize_sandbox_form_key(str(ev.get("victim_form_key") or ""))
        target_entry = by_slot_id.get(sid) or by_fk.get(fk)
        if target_entry is not None:
            target_entry["alive"] = False

    for ev in reinc_events:
        slot_id = int(ev.get("slot_id", -1))
        gen = int(ev.get("generation", 1))
        fk = normalize_sandbox_form_key(str(ev.get("form_key") or ""))
        uid = int(ev.get("new_uid") or 0)
        name_ru = str(ev.get("new_name_ru") or "").strip()
        race = str(ev.get("race") or "Nord")
        gender = (str(ev.get("gender") or "M").upper()[:1]) or "M"
        role = str(ev.get("role") or "citizen")
        level = int(ev.get("level") or 1)
        gold = int(ev.get("gold") or 30)
        faction_id = str(ev.get("faction_id") or "")
        home_tid = str(ev.get("home_terrain_id") or "")
        home_t = terrains_by_id.get(home_tid, {})
        home_ru = str(ev.get("home_terrain_ru") or home_t.get("name_ru") or home_tid or "Скайрим")
        date_ru = str(ev.get("date_ru") or manifest.get("world_date_ru") or "")

        prev_entry = by_slot_id.get(slot_id) or by_fk.get(fk)
        old_pfile_name = str(prev_entry.get("prompt_file") or "") if prev_entry else ""
        if old_pfile_name:
            old_path = char_dir / old_pfile_name
            if old_path.is_file():
                used_filenames.discard(old_path.name.lower())
                old_path.unlink()
        else:
            found_old = _find_old_slot_prompt(char_dir, slot_id)
            if found_old is not None and found_old.is_file():
                used_filenames.discard(found_old.name.lower())
                found_old.unlink()

        facts = {
            "uid": uid,
            "form_key": fk,
            "editor_id": f"SkyLive_Migrant_{slot_id + 1:04d}" if slot_id >= 0 else "",
            "name_ru": name_ru,
            "name_en": "",
            "race": race,
            "race_ru": race_ru(race, gender),
            "gender": gender,
            "alive": True,
            "is_migrant": True,
            "migrant_slot_id": slot_id,
            "migrant_generation": gen,
            "origin_province_ru": str(ev.get("origin_province_ru") or "соседние земли"),
            "arrival_reason_ru": str(ev.get("arrival_reason_ru") or "в поисках новой жизни"),
            "role": role,
            "role_ru": role_ru(role),
            "faction_id": faction_id,
            "faction_ru": faction_names_ru.get(faction_id, faction_id or "вольные жители"),
            "home_terrain_id": home_tid,
            "home_ru": home_ru,
            "current_terrain_id": home_tid,
            "current_ru": home_ru,
            "home_prosperity": 50,
            "home_threat": 0.1,
            "level": level,
            "gear_tier": 1,
            "gold": gold,
            "debt_gold": 0,
            "creditor_name": "",
            "fame": 0,
            "kills": 0,
            "completed_contracts": 0,
            "expeditions_completed": 0,
            "life_events": [
                {
                    "date_ru": date_ru,
                    "text_ru": f"Прибыл(а) в Скайрим из региона «{ev.get('origin_province_ru') or 'соседние земли'}»",
                }
            ],
            "relationships": [],
            "death_info": None,
            "local_rumors": [],
            "date_ru": date_ru,
        }
        facts_hash = compute_facts_hash(facts)
        blocks = build_deterministic_blocks(facts)
        ok, errs = validate_prompt_blocks(blocks)
        if not ok:
            raise ValueError(f"Live migrant block validation failed for {fk}: {errs}")

        hx3 = form_hex_suffix(fk, 3)
        hx6 = form_hex_suffix(fk, 6)
        slug = transliterate_to_latin_slug(name_ru, fallback="migrant")
        cand = f"{slug}_{hx3}.prompt"
        if cand.lower() in used_filenames:
            cand = f"{slug}_{hx6}.prompt"
        while cand.lower() in used_filenames:
            cand = f"{slug}_{hx6}_{len(used_filenames)}.prompt"
        used_filenames.add(cand.lower())

        header = f"SkyLive Migrant Slot={slot_id} Gen={gen} Form={fk}"
        atomic_write_text(char_dir / cand, render_prompt_card(blocks, header_comment=header))
        ev["new_bio_template_name"] = Path(cand).stem

        new_entry = {
            "form_key": fk,
            "slot_id": slot_id,
            "generation": gen,
            "uid": uid,
            "editor_id": facts["editor_id"],
            "name_ru": name_ru,
            "alive": True,
            "race": race,
            "gender": gender,
            "role": role,
            "home_terrain": home_tid,
            "prompt_file": cand,
            "facts_hash": facts_hash,
        }
        if prev_entry is not None:
            prev_entry.clear()
            prev_entry.update(new_entry)
        else:
            slots.append(new_entry)
            if slot_id >= 0:
                by_slot_id[slot_id] = new_entry
            if fk:
                by_fk[fk] = new_entry
        swapped += 1

    # Rebuild SkyPatcher INI whenever any death or reincarnation touched migrant slots
    active_count = 0
    latest_date_ru = str(
        (reinc_events[-1].get("date_ru") if reinc_events else "")
        or manifest.get("world_date_ru")
        or ""
    )
    ini_lines = [
        f"; SkyLive Active Migrant Russian Names (date={latest_date_ru})",
        "; Updated dynamically by SkyLive Stage 5 bridge",
    ]
    for entry in sorted(slots, key=lambda s: int(s.get("slot_id", 0))):
        if not entry.get("alive", False):
            continue
        fk = str(entry.get("form_key") or "")
        name_ru = str(entry.get("name_ru") or "").strip()
        if not fk or not name_ru:
            continue
        esp_name, hex6 = form_key_to_skypatcher(fk)
        safe_name = name_ru.replace("~", "-").replace("\r", " ").replace("\n", " ").strip()
        ini_lines.append(f"filterByNpcs={esp_name}|{hex6}:fullName=~{safe_name}~")
        active_count += 1

    atomic_write_text(skypatcher_ini_path, "\n".join(ini_lines) + "\n")
    manifest["generated_at"] = now_iso
    if latest_date_ru:
        manifest["world_date_ru"] = latest_date_ru
    manifest["total_slots_seen"] = len(slots)
    manifest["active_living_migrants"] = active_count
    manifest["reincarnations_detected"] = swapped
    manifest["skypatcher_ini"] = str(skypatcher_ini_path)
    manifest["slots"] = slots
    atomic_write_text(manifest_path, json.dumps(manifest, ensure_ascii=False, indent=2) + "\n")
    return {"cards_swapped": swapped, "active_living_migrants": active_count}


def render_world_context_from_live_or_snapshot(
    live_state: dict[str, Any] | None,
    fallback_snapshot: dict[str, Any] | None,
    faction_names_ru: dict[str, str],
) -> str:
    """Render updated `0135_skylive_world_context.prompt` safe for SkyrimNet Inja."""
    if live_state and isinstance(live_state.get("stats"), dict):
        st = live_state["stats"]
        date_ru = sanitize_inja_text(live_state.get("date_ru") or "17 Последнего зерна, 4Э 211")
        living_now = int(st.get("living_named", 0))
        base_deaths = int(st.get("baseline_deaths", 0))
        migrants = int(st.get("total_migrants_arrived", 0))
        battles = int(st.get("battles_fought", 0))
        dragons = int(st.get("dragon_raids", 0))
        expeditions = int(st.get("expeditions_completed", 0))
        contracts = int(st.get("completed_tasks", 0))

        hero_lines = [
            f"- {sanitize_inja_text(h.get('name_ru'))} ({role_ru(str(h.get('role', 'citizen')))}, "
            f"ур. {int(h.get('level', 1))}, известность {int(h.get('fame', 0))}, "
            f"база: {sanitize_inja_text(h.get('home_terrain_ru') or h.get('home_terrain_id'))})"
            for h in (live_state.get("top_fame_npcs") or [])[:6]
        ]
        hub_lines = [
            f"- {sanitize_inja_text(t.get('name_ru'))}: казна {int(t.get('treasury_gold', 0))} зол., "
            f"процветание {int(t.get('prosperity', 0))}%, владелец — {sanitize_inja_text(t.get('owner_ru'))}"
            for t in (live_state.get("top_economic_terrains") or [])[:5]
        ]
        rumor_lines = [
            f"- {sanitize_inja_text(r.get('summary_ru'))}"
            for r in (live_state.get("recent_rumors") or [])[:6]
            if r.get("summary_ru")
        ]
    elif fallback_snapshot:
        idx = build_snapshot_indexes(fallback_snapshot)
        st = fallback_snapshot.get("stats") or {}
        date_ru = sanitize_inja_text(idx["date_ru"])
        living_now = int(st.get("final_living_named", 0))
        base_deaths = int(st.get("baseline_deaths", 0))
        migrants = int(st.get("total_migrants_arrived", 0))
        battles = int(st.get("battles_fought", 0))
        dragons = int(st.get("dragon_raids", 0))
        expeditions = int(st.get("expeditions_completed", 0))
        contracts = int(st.get("completed_tasks", 0))

        living_npcs = [n for n in fallback_snapshot.get("npcs", []) if n.get("alive")]
        heroes = sorted(
            living_npcs,
            key=lambda n: (-int(n.get("fame", 0)), -int(n.get("completed_contracts", 0)), int(n.get("uid", 0))),
        )[:6]
        hero_lines = [
            f"- {sanitize_inja_text(h.get('name_ru'))} ({role_ru(str(h.get('role', 'citizen')))}, "
            f"ур. {int(h.get('level', 1))}, известность {int(h.get('fame', 0))}, "
            f"база: {sanitize_inja_text(idx['terrains_by_id'].get(h.get('home_terrain', ''), {}).get('name_ru', ''))})"
            for h in heroes
        ]
        settled = [
            t for t in (fallback_snapshot.get("smart_terrains") or [])
            if t.get("type") in ("City", "Town") and int(t.get("treasury_gold", 0)) > 0
        ]
        hub_lines = [
            f"- {sanitize_inja_text(t.get('name_ru'))}: казна {int(t.get('treasury_gold', 0))} зол., "
            f"процветание {int(t.get('prosperity', 0))}%, "
            f"владелец — {sanitize_inja_text(faction_names_ru.get(t.get('owner_faction_id', ''), ''))}"
            for t in sorted(settled, key=lambda t: -int(t.get("treasury_gold", 0)))[:5]
        ]
        rumors_seen: list[str] = []
        for tr in fallback_snapshot.get("terrain_rumors", []):
            for r in tr.get("rumors") or []:
                s = sanitize_inja_text(r)
                if s and s not in rumors_seen:
                    rumors_seen.append(s)
                if len(rumors_seen) >= 6:
                    break
            if len(rumors_seen) >= 6:
                break
        rumor_lines = [f"- {r}" for r in rumors_seen]
    else:
        return (
            "{% if render_mode == \"full\" or render_mode == \"action\" %}\n"
            "## Хроника живого мира SkyLive\n"
            "Мир живёт в автономном режиме.\n"
            "{% endif %}\n"
        )

    lines = [
        '{% if render_mode == "full" or render_mode == "action" %}',
        "## Хроника живого мира SkyLive",
        f"Текущая дата в мире: {date_ru}. За минувшие годы и дни Скайрим живёт собственной историей:",
        f"- Именных жителей в провинции: {living_now} (погибло прежних именных: {base_deaths}, прибыло переселенцев: {migrants}).",
        f"- Произошло {battles} крупных стычек на дорогах и в руинах, {dragons} драконьих налётов, {expeditions} автономных экспедиций и выполнено {contracts} мировых контрактов.",
    ]
    if hero_lines:
        lines.extend(["", "### Прославленные авантюристы и заметные фигуры:", *hero_lines])
    if hub_lines:
        lines.extend(["", "### Крупнейшие оплоты экономики:", *hub_lines])
    if rumor_lines:
        lines.extend(["", "### Последние слухи, дошедшие до таверн:", *rumor_lines])
    lines.append("{% endif %}")
    return "\n".join(lines) + "\n"


def render_live_rumors_submodule(
    state: dict[str, Any],
    live_state: dict[str, Any] | None,
    ru_to_en: dict[str, str],
    fallback_snapshot: dict[str, Any] | None = None,
    terrains_by_id: dict[str, dict[str, Any]] | None = None,
) -> str:
    """Build location-aware SkyrimNet Inja submodule `0136_skylive_live_rumors.prompt`."""
    date_ru = sanitize_inja_text(
        (live_state or {}).get("date_ru")
        or state.get("world_date_ru")
        or (fallback_snapshot or {}).get("date_ru")
        or "текущие дни"
    )
    deaths = [sanitize_inja_text(x) for x in (state.get("recent_deaths") or [])[:5] if x]
    arrivals = [sanitize_inja_text(x) for x in (state.get("recent_arrivals") or [])[:5] if x]
    contracts = [sanitize_inja_text(x) for x in (state.get("recent_contracts") or [])[:5] if x]
    rumors = [sanitize_inja_text(x) for x in (state.get("recent_live_rumors") or [])[:6] if x]
    if not rumors and live_state:
        rumors = [
            sanitize_inja_text(r.get("summary_ru"))
            for r in (live_state.get("recent_rumors") or [])[:6]
            if r.get("summary_ru")
        ]
    if not rumors and fallback_snapshot:
        for tr in fallback_snapshot.get("terrain_rumors") or []:
            for item in tr.get("rumors") or []:
                s = sanitize_inja_text(item)
                if s and s not in rumors:
                    rumors.append(s)
                if len(rumors) >= 6:
                    break
            if len(rumors) >= 6:
                break

    lines: list[str] = [
        '{% if render_mode == "full" or render_mode == "action" or render_mode == "thoughts" %}',
        "{% if actorUUID and actorUUID != 0 and not is_player(actorUUID) %}",
        f"## Свежие вести живого мира SkyLive ({date_ru})",
    ]
    if deaths:
        lines.append("### Недавние потери:")
        lines.extend(f"- {d}" for d in deaths)
    if arrivals:
        lines.append("### Новые переселенцы:")
        lines.extend(f"- {a}" for a in arrivals)
    if contracts:
        lines.append("### Выполненные контракты:")
        lines.extend(f"- {c}" for c in contracts)
    if rumors:
        lines.append("### Дорожные и тавернные слухи:")
        lines.extend(f"- {r}" for r in rumors)

    # Merge local rumors from live_state & ring buffer by Russian settlement name
    local_blocks: list[tuple[str, str, list[str], list[str]]] = []
    seen_ru: set[str] = set()
    state_tmap = state.get("terrain_rumors") or {}
    live_tmap = (live_state or {}).get("terrain_rumors") or {}

    for _tid, entry in live_tmap.items():
        tru = sanitize_inja_text(entry.get("name_ru"))
        if not tru or tru in seen_ru:
            continue
        ten = sanitize_inja_text(entry.get("name_en") or ru_to_en.get(tru, ""))
        r_list: list[str] = []
        for item in (state_tmap.get(tru) or []) + list(entry.get("recent_rumors") or []):
            s = sanitize_inja_text(item)
            if s and s not in r_list:
                r_list.append(s)
        c_list = [
            f"{sanitize_inja_text(c.get('title_ru'))} (награда {int(c.get('reward_gold', 0))} зол.)"
            for c in (entry.get("open_contracts") or [])[:3]
            if c.get("title_ru")
        ]
        if r_list or c_list:
            seen_ru.add(tru)
            local_blocks.append((tru, ten, r_list[:4], c_list))

    for tru, items in state_tmap.items():
        clean_ru = sanitize_inja_text(tru)
        if not clean_ru or clean_ru in seen_ru or not items:
            continue
        seen_ru.add(clean_ru)
        local_blocks.append((clean_ru, sanitize_inja_text(ru_to_en.get(clean_ru, "")), [sanitize_inja_text(x) for x in items[:4]], []))

    if not local_blocks and fallback_snapshot:
        tmap = terrains_by_id or {}
        tasks_by_tid: dict[str, list[str]] = {}
        for task in fallback_snapshot.get("active_tasks") or []:
            itid = str(task.get("issuer_terrain") or "")
            if itid and task.get("title_ru"):
                tasks_by_tid.setdefault(itid, []).append(
                    f"{sanitize_inja_text(task.get('title_ru'))} (награда {int(task.get('reward_gold', 0))} зол.)"
                )
        for tr in fallback_snapshot.get("terrain_rumors") or []:
            tid = str(tr.get("terrain_id") or "")
            tru = sanitize_inja_text(tr.get("terrain_name_ru") or tmap.get(tid, {}).get("name_ru") or "")
            if not tru or tru in seen_ru:
                continue
            ten = sanitize_inja_text(tmap.get(tid, {}).get("name_en") or ru_to_en.get(tru, ""))
            r_list = [sanitize_inja_text(x) for x in (tr.get("rumors") or [])[:4] if x]
            c_list = (tasks_by_tid.get(tid) or [])[:3]
            if r_list or c_list:
                seen_ru.add(tru)
                local_blocks.append((tru, ten, r_list, c_list))

    local_blocks.sort(
        key=lambda item: (1 if item[0] in _MAJOR_SETTLEMENTS_RU else 0, len(item[2]) + len(item[3]), item[0]),
        reverse=True,
    )
    local_blocks = local_blocks[:24]

    if local_blocks:
        lines.append("{% set curLoc = get_location(actorUUID) %}")
        lines.append('{% if curLoc != "" and curLoc != "Unknown" %}')
        for tru, ten, r_list, c_list in local_blocks:
            lit_ru = sanitize_inja_literal(tru)
            lit_en = sanitize_inja_literal(ten)
            if lit_en and lit_en.lower() != lit_ru.lower():
                lines.append(f'{{% if contains(curLoc, "{lit_ru}") or contains(curLoc, "{lit_en}") %}}')
            else:
                lines.append(f'{{% if contains(curLoc, "{lit_ru}") %}}')
            lines.append(f"### Местные вести и дела («{tru}»):")
            for r in r_list:
                lines.append(f"- Слух: {r}")
            for c in c_list:
                lines.append(f"- Открытый контракт: {c}")
            lines.append("{% endif %}")
        lines.append("{% endif %}")

    lines.append("{% endif %}")
    lines.append("{% endif %}")
    return "\n".join(lines) + "\n"


def _resolve_sandbox_manifest(explicit_path: Path | None) -> Path | None:
    if explicit_path is not None:
        return explicit_path
    for cand in (_DEFAULT_SANDBOX_MANIFEST_LIVE, _DEFAULT_SANDBOX_MANIFEST_STAGE3):
        if cand.is_file():
            return cand
    return None


def _derive_runtime_dir(
    event_log_path: Path | None,
    live_state_path: Path | None,
    stage_dir: Path,
) -> Path:
    if event_log_path is not None:
        return event_log_path.parent
    if live_state_path is not None:
        return live_state_path.parent
    rt = stage_dir / "runtime"
    return rt if rt.is_dir() else stage_dir


def _run_with_graph_lock(graph_db_path: Path | None, fn: Callable[[], Any]) -> Any:
    if graph_db_path is None:
        return fn()
    with _get_io_lock(graph_db_path, _GRAPH_DB_LOCKS):
        return fn()


def _apply_pending_and_save_locked(
    dossier: dict[str, Any],
    *,
    pending_bucket: dict[str, Any],
    destiny_dir: Path,
    patron_hints_path: Path,
    sub_dir: Path,
    char_dir: Path,
    graph_db_path: Path | None,
    allow_live_data: bool,
    world_graph_path: Path | None,
    snapshot_path: Path | None,
    live_state_path: Path | None,
    sandbox_manifest_path: Path | None,
    openrouter_yaml_path: Path | None,
    dialogue_prompt_path: Path | None,
    instructions_prompt_path: Path | None,
    gods_sknpack_path: Path | None,
    destiny_model: str,
    offline_destiny: bool,
    destiny_llm_fn: Any,
    conversation_log_path: Path | None,
    skyrimnet_db_path: Path | None,
    proxy_reload_url: str,
) -> dict[str, Any]:
    for psu in pending_bucket.get("patron_updates") or []:
        apply_patron_state_update(dossier, psu)
    whispers = pending_bucket.get("whispers") or []
    if whispers:
        p_info = dossier.setdefault("patron", {})
        p_info["last_whisper_tick"] = int(whispers[-1].get("tick") or p_info.get("last_whisper_tick") or 0)
        p_info["whispers_count"] = int(p_info.get("whispers_count") or 0) + len(whispers)

    deaths = pending_bucket.get("deaths") or []
    if deaths:
        reweave_dossier_on_anchor_deaths(
            dossier,
            deaths,
            world_graph_path=world_graph_path,
            snapshot_path=snapshot_path,
            live_state_path=live_state_path,
            graph_db_path=graph_db_path,
            sandbox_manifest_path=sandbox_manifest_path,
            openrouter_yaml_path=openrouter_yaml_path,
            dialogue_prompt_path=dialogue_prompt_path,
            instructions_prompt_path=instructions_prompt_path,
            gods_sknpack_path=gods_sknpack_path,
            destiny_model=destiny_model,
            offline=offline_destiny,
            llm_fn=destiny_llm_fn,
        )

    evaluate_destiny_progression(
        dossier,
        location_probes=pending_bucket.get("probes") or [],
        whisper_events=whispers,
        conversation_log_path=conversation_log_path,
        skyrimnet_db_path=skyrimnet_db_path,
    )

    def _write() -> dict[str, Any]:
        return write_destiny_outputs(
            dossier,
            destiny_dir=destiny_dir,
            patron_hints_path=patron_hints_path,
            submodules_dir=sub_dir,
            characters_dir=char_dir,
            graph_db_path=graph_db_path,
            allow_live_data=allow_live_data,
        )

    res = _run_with_graph_lock(graph_db_path, _write)
    if proxy_reload_url and res.get("graph_touched"):
        res["proxy_reloaded"] = _post_proxy_reload(proxy_reload_url)
    return res


def _drain_pending_and_finish_job(
    job_key: tuple[str, str],
    io_lock: threading.RLock,
    initial_dossier: dict[str, Any] | None,
    *,
    destiny_dir: Path,
    save_id: str,
    status_label: str,
    save_kwargs: dict[str, Any],
) -> None:
    """Drain all buffered destiny updates and clear active job entry atomically."""
    last_res: dict[str, Any] = {}
    cur_dossier = initial_dossier
    while True:
        with io_lock:
            with _DESTINY_MGR_LOCK:
                pb = _DESTINY_PENDING.pop(job_key, None)
                if pb is None and cur_dossier is None:
                    _DESTINY_JOBS.pop(job_key, None)
                    _DESTINY_RESULTS[job_key] = {"status": status_label, **last_res}
                    return
            target = cur_dossier if cur_dossier is not None else load_dossier(destiny_dir, save_id)
            if target is not None:
                last_res = _apply_pending_and_save_locked(
                    target,
                    pending_bucket=pb or {"patron_updates": [], "probes": [], "whispers": [], "deaths": []},
                    destiny_dir=destiny_dir,
                    **save_kwargs,
                )
            cur_dossier = None
            with _DESTINY_MGR_LOCK:
                if job_key not in _DESTINY_PENDING:
                    _DESTINY_JOBS.pop(job_key, None)
                    _DESTINY_RESULTS[job_key] = {"status": status_label, **last_res}
                    return


def _handle_destiny_runtime(
    *,
    state: dict[str, Any],
    init_events: list[dict[str, Any]],
    patron_state_events: list[dict[str, Any]],
    location_probe_events: list[dict[str, Any]],
    whisper_events: list[dict[str, Any]],
    death_events: list[dict[str, Any]],
    new_game_reset: bool,
    destiny_dir: Path,
    patron_hints_path: Path,
    sub_dir: Path,
    char_dir: Path,
    graph_db_path: Path,
    world_graph_path: Path | None,
    snapshot_path: Path | None,
    live_state_path: Path | None,
    sandbox_manifest_path: Path | None,
    conversation_log_path: Path | None,
    skyrimnet_db_path: Path | None,
    openrouter_yaml_path: Path | None,
    dialogue_prompt_path: Path | None,
    instructions_prompt_path: Path | None,
    gods_sknpack_path: Path | None,
    destiny_model: str,
    offline_destiny: bool,
    destiny_llm_fn: Any,
    destiny_async: bool,
    allow_live_data: bool,
    proxy_reload_url: str,
) -> dict[str, Any]:
    destiny_state = state.setdefault(
        "destiny",
        {"active_save_id": "", "dead_form_keys": [], "latest_patron_state": {}},
    )
    if new_game_reset and not init_events:
        destiny_state["active_save_id"] = ""
        destiny_state["latest_patron_state"] = {}
        destiny_state["dead_form_keys"] = []
        p0137 = sub_dir / "0137_skylive_player_destiny.prompt"
        p0138 = sub_dir / "0138_skylive_patron_voice.prompt"
        p0139 = sub_dir / "0139_skylive_destiny_world_echoes.prompt"
        for tpath in (patron_hints_path, p0137, p0138, p0139):
            assert_safe_destiny_target(tpath, allow_live_data=allow_live_data)
        io_lock = _get_io_lock(destiny_dir, _DESTINY_IO_LOCKS)
        with io_lock:
            for pfile in (p0137, p0138, p0139):
                atomic_write_text(pfile, "{# SkyLive destiny awaiting new game initialization #}\n")
            reset_hints = {
                "destiny_save_id": "",
                "patron_deity_key": "",
                "patron_entity_name": "",
                "patron_display_name_ru": "",
                "patron_voice_id": "",
                "current_chapter_index": 1,
                "dossier_ready": False,
                "anchor_location_edids": [],
                "anchor_location_names_ru": [],
                "anchor_terrain_ids": [],
                "cue_faithful_ru": "",
                "cue_unaligned_ru": "",
                "cue_abandoned_ru": "",
                "cue_apostate_ru": "",
            }
            atomic_write_text(patron_hints_path, json.dumps(reset_hints, ensure_ascii=False, indent=2) + "\n")

    dead_list: list[str] = list(destiny_state.get("dead_form_keys") or [])
    for dev in death_events:
        vfk = str(dev.get("victim_form_key") or "").strip()
        if vfk and vfk not in dead_list:
            dead_list.append(vfk)
    destiny_state["dead_form_keys"] = dead_list[-500:]

    if patron_state_events:
        destiny_state["latest_patron_state"] = dict(patron_state_events[-1])

    summary: dict[str, Any] = {
        "active_save_id": str(destiny_state.get("active_save_id") or ""),
        "dossier_ready": False,
        "unlocked_chapters": [],
        "current_chapter_index": 0,
        "job_queued": False,
        "reweaves": 0,
        "prompts_updated": [],
    }

    eff_manifest = _resolve_sandbox_manifest(sandbox_manifest_path)
    save_kwargs: dict[str, Any] = {
        "patron_hints_path": patron_hints_path,
        "sub_dir": sub_dir,
        "char_dir": char_dir,
        "graph_db_path": graph_db_path,
        "allow_live_data": allow_live_data,
        "world_graph_path": world_graph_path,
        "snapshot_path": snapshot_path,
        "live_state_path": live_state_path,
        "sandbox_manifest_path": eff_manifest,
        "openrouter_yaml_path": openrouter_yaml_path,
        "dialogue_prompt_path": dialogue_prompt_path,
        "instructions_prompt_path": instructions_prompt_path,
        "gods_sknpack_path": gods_sknpack_path,
        "destiny_model": destiny_model,
        "offline_destiny": offline_destiny,
        "destiny_llm_fn": destiny_llm_fn,
        "conversation_log_path": conversation_log_path,
        "skyrimnet_db_path": skyrimnet_db_path,
        "proxy_reload_url": proxy_reload_url,
    }

    if init_events:
        init_ev = dict(init_events[-1])
        save_id = str(init_ev.get("destiny_save_id") or "default").strip() or "default"
        destiny_state["active_save_id"] = save_id
        summary["active_save_id"] = save_id

        io_lock = _get_io_lock(destiny_dir, _DESTINY_IO_LOCKS)
        job_key = (str(destiny_dir.resolve()), save_id)

        with io_lock:
            existing = load_dossier(destiny_dir, save_id)
        if existing and existing.get("dossier_ready"):
            with io_lock:
                pending_bucket = {
                    "patron_updates": patron_state_events,
                    "probes": location_probe_events,
                    "whispers": whisper_events,
                    "deaths": death_events,
                }
                write_res = _apply_pending_and_save_locked(
                    existing,
                    pending_bucket=pending_bucket,
                    destiny_dir=destiny_dir,
                    **save_kwargs,
                )
                prog = existing.get("progression") or {}
                summary["dossier_ready"] = True
                summary["unlocked_chapters"] = list(prog.get("unlocked_chapters") or [])
                summary["current_chapter_index"] = int(prog.get("current_chapter_index") or 1)
                summary["prompts_updated"] = write_res.get("prompts_updated") or []
            return summary

        p0137 = sub_dir / "0137_skylive_player_destiny.prompt"
        p0138 = sub_dir / "0138_skylive_patron_voice.prompt"
        p0139 = sub_dir / "0139_skylive_destiny_world_echoes.prompt"
        for tpath in (patron_hints_path, p0137, p0138, p0139, destiny_dir / ".keep"):
            assert_safe_destiny_target(tpath, allow_live_data=allow_live_data)

        placeholder = build_initial_placeholder_hints(init_ev, gods_sknpack_path=gods_sknpack_path)
        atomic_write_text(patron_hints_path, json.dumps(placeholder, ensure_ascii=False, indent=2) + "\n")
        for pfile in (p0137, p0138, p0139):
            atomic_write_text(pfile, "{# SkyLive destiny generation in progress #}\n")
        summary["prompts_updated"] = [str(p0137), str(p0138), str(p0139)]

        with _DESTINY_MGR_LOCK:
            bucket = _DESTINY_PENDING.setdefault(
                job_key,
                {"patron_updates": [], "probes": [], "whispers": [], "deaths": []},
            )
            bucket["patron_updates"].extend(patron_state_events)
            bucket["probes"].extend(location_probe_events)
            bucket["whispers"].extend(whisper_events)
            bucket["deaths"].extend(death_events)
            already_running = job_key in _DESTINY_JOBS and _DESTINY_JOBS[job_key].is_alive()

        dead_snapshot = set(dead_list)

        def _bg_generate() -> None:
            try:
                dossier = generate_destiny_dossier(
                    init_ev,
                    world_graph_path=world_graph_path,
                    snapshot_path=snapshot_path,
                    live_state_path=live_state_path,
                    graph_db_path=graph_db_path,
                    sandbox_manifest_path=eff_manifest,
                    openrouter_yaml_path=openrouter_yaml_path,
                    dialogue_prompt_path=dialogue_prompt_path,
                    instructions_prompt_path=instructions_prompt_path,
                    gods_sknpack_path=gods_sknpack_path,
                    destiny_model=destiny_model,
                    offline=offline_destiny,
                    llm_fn=destiny_llm_fn,
                    dead_form_keys=dead_snapshot,
                )
                _drain_pending_and_finish_job(
                    job_key,
                    io_lock,
                    dossier,
                    destiny_dir=destiny_dir,
                    save_id=save_id,
                    status_label="ready",
                    save_kwargs=save_kwargs,
                )
            except Exception as exc:
                with _DESTINY_MGR_LOCK:
                    _DESTINY_JOBS.pop(job_key, None)
                    _DESTINY_RESULTS[job_key] = {"status": "error", "error": type(exc).__name__}

        if not already_running:
            if destiny_async:
                t = threading.Thread(target=_bg_generate, name=f"skylive-destiny-{save_id[:16]}", daemon=True)
                with _DESTINY_MGR_LOCK:
                    _DESTINY_JOBS[job_key] = t
                t.start()
                summary["job_queued"] = True
            else:
                _bg_generate()
                with io_lock:
                    d_done = load_dossier(destiny_dir, save_id)
                if d_done:
                    prog = d_done.get("progression") or {}
                    summary["dossier_ready"] = True
                    summary["unlocked_chapters"] = list(prog.get("unlocked_chapters") or [])
                    summary["current_chapter_index"] = int(prog.get("current_chapter_index") or 1)
        else:
            summary["job_queued"] = True
        return summary

    active_save_id = str(destiny_state.get("active_save_id") or "")
    save_switched = False
    ev_save_id = ""
    for ev in reversed(patron_state_events + location_probe_events + whisper_events):
        cand_id = str(ev.get("destiny_save_id") or "").strip()
        if cand_id:
            ev_save_id = cand_id
            break

    io_lock = _get_io_lock(destiny_dir, _DESTINY_IO_LOCKS)
    if ev_save_id and ev_save_id != active_save_id:
        with io_lock:
            switched_dossier = load_dossier(destiny_dir, ev_save_id)
        if switched_dossier and switched_dossier.get("dossier_ready"):
            active_save_id = ev_save_id
            destiny_state["active_save_id"] = ev_save_id
            summary["active_save_id"] = ev_save_id
            save_switched = True

    if not active_save_id:
        return summary

    job_key = (str(destiny_dir.resolve()), active_save_id)
    with _DESTINY_MGR_LOCK:
        running_t = _DESTINY_JOBS.get(job_key)
        is_running = bool(running_t and running_t.is_alive())
        if is_running:
            bucket = _DESTINY_PENDING.setdefault(
                job_key,
                {"patron_updates": [], "probes": [], "whispers": [], "deaths": []},
            )
            bucket["patron_updates"].extend(patron_state_events)
            bucket["probes"].extend(location_probe_events)
            bucket["whispers"].extend(whisper_events)
            bucket["deaths"].extend(death_events)

    if is_running:
        summary["job_queued"] = True
        return summary

    with io_lock:
        dossier = load_dossier(destiny_dir, active_save_id)
        if not dossier:
            return summary

        # Check whether any living anchor NPC died in death_events
        anchors_hit = False
        if death_events:
            for dev in death_events:
                vfk = str(dev.get("victim_form_key") or "")
                v_cands = {c.lower() for c in candidate_node_ids(vfk)}
                v_name = normalize_name_key(str(dev.get("victim_name_ru") or ""))
                for anc in dossier.get("anchor_npcs") or []:
                    if not anc.get("alive", True):
                        continue
                    a_cands = {c.lower() for c in ([anc.get("form_key", "")] + list(anc.get("alt_form_keys") or []))}
                    if (v_cands & a_cands) or (v_name and v_name == normalize_name_key(str(anc.get("name_ru") or ""))):
                        anchors_hit = True
                        break
                if anchors_hit:
                    break

        if anchors_hit and destiny_async:
            with _DESTINY_MGR_LOCK:
                bucket = _DESTINY_PENDING.setdefault(
                    job_key,
                    {"patron_updates": [], "probes": [], "whispers": [], "deaths": []},
                )
                bucket["patron_updates"].extend(patron_state_events)
                bucket["probes"].extend(location_probe_events)
                bucket["whispers"].extend(whisper_events)
                bucket["deaths"].extend(death_events)
                already = job_key in _DESTINY_JOBS and _DESTINY_JOBS[job_key].is_alive()

            def _bg_reweave() -> None:
                try:
                    _drain_pending_and_finish_job(
                        job_key,
                        io_lock,
                        None,
                        destiny_dir=destiny_dir,
                        save_id=active_save_id,
                        status_label="reweaved",
                        save_kwargs=save_kwargs,
                    )
                except Exception as exc:
                    with _DESTINY_MGR_LOCK:
                        _DESTINY_JOBS.pop(job_key, None)
                        _DESTINY_RESULTS[job_key] = {"status": "error", "error": type(exc).__name__}

            if not already:
                t = threading.Thread(target=_bg_reweave, name=f"skylive-reweave-{active_save_id[:16]}", daemon=True)
                with _DESTINY_MGR_LOCK:
                    _DESTINY_JOBS[job_key] = t
                t.start()
            summary["job_queued"] = True
            return summary

        state_changed = False
        for psu in patron_state_events:
            if apply_patron_state_update(dossier, psu):
                state_changed = True

        if whisper_events:
            p_info = dossier.setdefault("patron", {})
            p_info["last_whisper_tick"] = int(whisper_events[-1].get("tick") or p_info.get("last_whisper_tick") or 0)
            p_info["whispers_count"] = int(p_info.get("whispers_count") or 0) + len(whisper_events)
            state_changed = True

        prev_conv_off = int((dossier.get("progression") or {}).get("conversation_log_offset") or 0)
        prev_sn_eid = int((dossier.get("progression") or {}).get("skyrimnet_last_event_id") or 0)
        newly_unlocked = evaluate_destiny_progression(
            dossier,
            location_probes=location_probe_events,
            whisper_events=whisper_events,
            conversation_log_path=conversation_log_path,
            skyrimnet_db_path=skyrimnet_db_path,
        )
        prog = dossier.get("progression") or {}
        cursor_moved = (
            int(prog.get("conversation_log_offset") or 0) != prev_conv_off
            or int(prog.get("skyrimnet_last_event_id") or 0) != prev_sn_eid
        )

        if anchors_hit:
            rw_rep = reweave_dossier_on_anchor_deaths(
                dossier,
                death_events,
                world_graph_path=world_graph_path,
                snapshot_path=snapshot_path,
                live_state_path=live_state_path,
                graph_db_path=graph_db_path,
                sandbox_manifest_path=eff_manifest,
                openrouter_yaml_path=openrouter_yaml_path,
                dialogue_prompt_path=dialogue_prompt_path,
                instructions_prompt_path=instructions_prompt_path,
                gods_sknpack_path=gods_sknpack_path,
                destiny_model=destiny_model,
                offline=offline_destiny,
                llm_fn=destiny_llm_fn,
            )
            summary["reweaves"] = int(rw_rep.get("reweaves") or 0)
            state_changed = state_changed or summary["reweaves"] > 0

        if save_switched or state_changed or newly_unlocked or not (sub_dir / "0137_skylive_player_destiny.prompt").is_file():
            write_res = _run_with_graph_lock(
                graph_db_path,
                lambda: write_destiny_outputs(
                    dossier,
                    destiny_dir=destiny_dir,
                    patron_hints_path=patron_hints_path,
                    submodules_dir=sub_dir,
                    characters_dir=char_dir,
                    graph_db_path=graph_db_path,
                    allow_live_data=allow_live_data,
                ),
            )
            summary["prompts_updated"] = write_res.get("prompts_updated") or []
        elif cursor_moved:
            from skylive_destiny_gen import safe_save_id_slug

            d_path = destiny_dir / f"player_destiny_{safe_save_id_slug(active_save_id)}.json"
            assert_safe_destiny_target(d_path, allow_live_data=allow_live_data)
            atomic_write_text(d_path, json.dumps(dossier, ensure_ascii=False, indent=2) + "\n")

        summary["dossier_ready"] = bool(dossier.get("dossier_ready", True))
        summary["unlocked_chapters"] = list(prog.get("unlocked_chapters") or [])
        summary["current_chapter_index"] = int(prog.get("current_chapter_index") or 1)
    return summary


def run_bridge_once(
    *,
    event_log_path: Path | None,
    live_state_path: Path | None,
    snapshot_path: Path | None,
    world_graph_path: Path | None,
    stage_dir: Path,
    graph_db_path: Path,
    fallback_graph_db_path: Path | None,
    skyrimnet_db_path: Path | None = None,
    source_skyrimnet_db_path: Path | None = None,
    allow_live_data: bool = False,
    bundle_dir: Path | None = None,
    skypatcher_ini_path: Path | None = None,
    manifest_path: Path | None = None,
    watch_skyrimnet_dir: Path | None = None,
    proxy_reload_url: str = "",
    patron_hints_path: Path | None = None,
    destiny_dir: Path | None = None,
    sandbox_manifest_path: Path | None = None,
    conversation_log_path: Path | None = None,
    openrouter_yaml_path: Path | None = DEFAULT_OPENROUTER_YAML,
    dialogue_response_prompt_path: Path | None = DEFAULT_DIALOGUE_PROMPT,
    instructions_prompt_path: Path | None = DEFAULT_INSTRUCTIONS_PROMPT,
    gods_sknpack_path: Path | None = DEFAULT_GODS_SKNPACK,
    destiny_model: str = "",
    offline_destiny: bool = False,
    destiny_llm_fn: Any = None,
    destiny_async: bool = True,
) -> dict[str, Any]:
    """Execute one incremental synchronization pass across all Stage 5 channels."""
    ensure_safe_target_db(stage_dir, allow_live_data=allow_live_data)
    stage_dir.mkdir(parents=True, exist_ok=True)
    state_path = stage_dir / "bridge_state.json"
    state = load_bridge_state(state_path)

    terrains_by_id, ru_to_en = load_terrain_metadata(world_graph_path)
    faction_names_ru = load_faction_names_ru(snapshot_path)

    live_state: dict[str, Any] | None = None
    if live_state_path and live_state_path.is_file():
        try:
            live_state = json.loads(live_state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            live_state = None

    fallback_snapshot: dict[str, Any] | None = None
    if not live_state and snapshot_path and snapshot_path.is_file():
        try:
            fallback_snapshot = json.loads(snapshot_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            fallback_snapshot = None

    events, new_offset, new_last_seq = read_incremental_jsonl(event_log_path, state)
    state["byte_offset"] = new_offset
    state["last_seq"] = new_last_seq

    reinc_events: list[dict[str, Any]] = []
    death_events: list[dict[str, Any]] = []
    init_events: list[dict[str, Any]] = []
    patron_state_events: list[dict[str, Any]] = []
    location_probe_events: list[dict[str, Any]] = []
    whisper_events: list[dict[str, Any]] = []
    new_game_reset = False

    for ev in events:
        etype = str(ev.get("event") or "")
        date_ru = str(ev.get("date_ru") or "")
        if date_ru:
            state["world_date_ru"] = date_ru

        if etype == "world_boot":
            wb_mode = str(ev.get("mode") or "").lower()
            if wb_mode == "new_game":
                new_game_reset = True
            elif wb_mode == "load":
                new_game_reset = False
        elif etype == "npc_death":
            death_events.append(ev)
            tru = sanitize_inja_text(ev.get("terrain_ru") or "дороги Скайрима")
            msg = (
                f"{sanitize_inja_text(ev.get('victim_name_ru'))} пал(а) при «{tru}» "
                f"(причина: {sanitize_inja_text(ev.get('killer_desc_ru') or 'гибель')}) [{date_ru}]"
            )
            _append_ring(state["recent_deaths"], msg, 20)
            t_bucket = state["terrain_rumors"].setdefault(tru, [])
            _append_ring(t_bucket, msg, 6)
        elif etype == "migrant_reincarnation":
            reinc_events.append(ev)
            tru = sanitize_inja_text(ev.get("home_terrain_ru") or "Скайрим")
            msg = (
                f"{sanitize_inja_text(ev.get('new_name_ru'))} ({role_ru(str(ev.get('role') or 'citizen'))}) "
                f"прибыл(а) из региона «{sanitize_inja_text(ev.get('origin_province_ru') or 'соседние земли')}» в «{tru}»"
            )
            _append_ring(state["recent_arrivals"], msg, 15)
            t_bucket = state["terrain_rumors"].setdefault(tru, [])
            _append_ring(t_bucket, msg, 6)
        elif etype == "contract_completed":
            tru = sanitize_inja_text(ev.get("issuer_terrain_ru") or "Скайрим")
            msg = (
                f"{sanitize_inja_text(ev.get('completer_desc_ru') or 'Путник')} завершил(а) контракт "
                f"«{sanitize_inja_text(ev.get('title_ru'))}» (награда {int(ev.get('reward_gold') or 0)} зол.)"
            )
            _append_ring(state["recent_contracts"], msg, 15)
            t_bucket = state["terrain_rumors"].setdefault(tru, [])
            _append_ring(t_bucket, msg, 6)
        elif etype == "chronicle_entry":
            tru = sanitize_inja_text(ev.get("terrain_ru") or "")
            summary = sanitize_inja_text(ev.get("summary_ru") or "")
            if summary:
                _append_ring(state["recent_live_rumors"], summary, 30)
                if tru:
                    t_bucket = state["terrain_rumors"].setdefault(tru, [])
                    _append_ring(t_bucket, summary, 6)
        elif etype == "player_destiny_init":
            init_events.append(ev)
        elif etype == "patron_state_update":
            patron_state_events.append(ev)
        elif etype == "player_location_probe":
            location_probe_events.append(ev)
        elif etype == "patron_whisper_fired":
            whisper_events.append(ev)

    state["total_events_processed"] = int(state.get("total_events_processed", 0)) + len(events)
    if live_state and live_state.get("date_ru"):
        state["world_date_ru"] = live_state["date_ru"]
    elif fallback_snapshot and not state.get("world_date_ru"):
        state["world_date_ru"] = fallback_snapshot.get("date_ru", "")

    graph_stats = update_entity_graph_incremental(
        graph_db_path,
        events,
        fallback_graph_db=fallback_graph_db_path,
        allow_live_data=allow_live_data,
    )

    eff_bundle_dir = bundle_dir if bundle_dir is not None else (stage_dir / "skylive_skyrimnet_bundle")
    char_dir = eff_bundle_dir / "prompts" / "characters"
    sub_dir = eff_bundle_dir / "prompts" / "submodules" / "character_bio"
    eff_manifest_path = manifest_path if manifest_path is not None else (stage_dir / "migrant_manifest.json")
    eff_sp_ini_path = (
        skypatcher_ini_path
        if skypatcher_ini_path is not None
        else (stage_dir / "skypatcher" / "90_skylive_migrants_ru_names.ini")
    )

    ensure_safe_target_db(eff_bundle_dir / "prompts", allow_live_data=allow_live_data)
    ensure_safe_target_db(eff_sp_ini_path, allow_live_data=allow_live_data)
    ensure_safe_target_db(eff_manifest_path, allow_live_data=allow_live_data)

    card_stats = {"cards_swapped": 0, "active_living_migrants": 0}
    if reinc_events or death_events:
        card_stats = apply_reincarnation_cards_and_ini(
            reinc_events,
            death_events,
            manifest_path=eff_manifest_path,
            char_dir=char_dir,
            skypatcher_ini_path=eff_sp_ini_path,
            terrains_by_id=terrains_by_id,
            faction_names_ru=faction_names_ru,
        )

    destiny_active = bool(
        init_events
        or patron_state_events
        or location_probe_events
        or whisper_events
        or (state.get("destiny") or {}).get("active_save_id")
    )
    eff_skyrimnet_db = skyrimnet_db_path
    if eff_skyrimnet_db is None and (reinc_events or destiny_active) and watch_skyrimnet_dir is not None:
        eff_skyrimnet_db = find_newest_skyrimnet_db(watch_skyrimnet_dir)

    mem_report: dict[str, Any] = {"slots_processed": 0, "memories_deleted": 0}
    if reinc_events and eff_skyrimnet_db is not None:
        mem_report = purge_reincarnated_slots(
            eff_skyrimnet_db,
            reinc_events,
            source_db=source_skyrimnet_db_path,
            allow_live_data=allow_live_data,
        )

    world_ctx_text = render_world_context_from_live_or_snapshot(live_state, fallback_snapshot, faction_names_ru)
    atomic_write_text(sub_dir / "0135_skylive_world_context.prompt", world_ctx_text)

    rumors_text = render_live_rumors_submodule(
        state,
        live_state,
        ru_to_en,
        fallback_snapshot=fallback_snapshot,
        terrains_by_id=terrains_by_id,
    )
    atomic_write_text(sub_dir / "0136_skylive_live_rumors.prompt", rumors_text)

    runtime_dir = _derive_runtime_dir(event_log_path, live_state_path, stage_dir)
    eff_patron_hints_path = (
        patron_hints_path if patron_hints_path is not None else (runtime_dir / "patron_runtime_hints.json")
    )
    eff_destiny_dir = destiny_dir if destiny_dir is not None else (runtime_dir / "destiny")
    eff_conv_log = conversation_log_path
    if eff_conv_log is None and allow_live_data and _DEFAULT_CONVERSATION_LOG.is_file():
        eff_conv_log = _DEFAULT_CONVERSATION_LOG

    destiny_summary = _handle_destiny_runtime(
        state=state,
        init_events=init_events,
        patron_state_events=patron_state_events,
        location_probe_events=location_probe_events,
        whisper_events=whisper_events,
        death_events=death_events,
        new_game_reset=new_game_reset,
        destiny_dir=eff_destiny_dir,
        patron_hints_path=eff_patron_hints_path,
        sub_dir=sub_dir,
        char_dir=char_dir,
        graph_db_path=graph_db_path,
        world_graph_path=world_graph_path,
        snapshot_path=snapshot_path,
        live_state_path=live_state_path,
        sandbox_manifest_path=sandbox_manifest_path,
        conversation_log_path=eff_conv_log,
        skyrimnet_db_path=eff_skyrimnet_db,
        openrouter_yaml_path=openrouter_yaml_path,
        dialogue_prompt_path=dialogue_response_prompt_path,
        instructions_prompt_path=instructions_prompt_path,
        gods_sknpack_path=gods_sknpack_path,
        destiny_model=destiny_model,
        offline_destiny=offline_destiny,
        destiny_llm_fn=destiny_llm_fn,
        destiny_async=destiny_async,
        allow_live_data=allow_live_data,
        proxy_reload_url=proxy_reload_url,
    )

    atomic_write_text(state_path, json.dumps(state, ensure_ascii=False, indent=2) + "\n")

    proxy_reloaded = False
    if proxy_reload_url and (
        graph_stats["nodes_marked_dead"] > 0
        or graph_stats["migrants_reincarnated"] > 0
        or graph_stats["edges_upserted"] > 0
    ):
        proxy_reloaded = _post_proxy_reload(proxy_reload_url)

    prompts_updated = [
        str(sub_dir / "0135_skylive_world_context.prompt"),
        str(sub_dir / "0136_skylive_live_rumors.prompt"),
    ]
    for p in destiny_summary.get("prompts_updated") or []:
        if p not in prompts_updated:
            prompts_updated.append(p)

    return {
        "events_processed": len(events),
        "last_seq": state["last_seq"],
        "byte_offset": state["byte_offset"],
        "graph_stats": graph_stats,
        "card_stats": card_stats,
        "proxy_reloaded": proxy_reloaded,
        "memory_reset": {
            "slots_processed": mem_report.get("slots_processed", 0),
            "memories_deleted": mem_report.get("memories_deleted", 0),
            "events_deleted": mem_report.get("events_deleted", 0),
        },
        "prompts_updated": prompts_updated,
        "destiny": destiny_summary,
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="SkyLive Stage 5 Runtime SkyrimNet Bridge")
    p.add_argument("--event-log", default="src/skylive/output/stage5/runtime/runtime_events.jsonl")
    p.add_argument("--live-state", default="src/skylive/output/stage5/runtime/live_world_state.json")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument("--world-graph", default="src/skylive/data/world_graph.json")
    p.add_argument("--stage-dir", default="src/skylive/output/stage5")
    p.add_argument("--bundle-dir", default="")
    p.add_argument("--skypatcher-ini", default="")
    p.add_argument("--manifest-path", default="")
    p.add_argument("--graph-db", default="")
    p.add_argument("--fallback-graph-db", default="src/skylive/output/stage2/entity_graph_skylive.db")
    p.add_argument("--skyrimnet-db", default="")
    p.add_argument("--source-skyrimnet-db", default="")
    p.add_argument("--watch-skyrimnet-dir", default="")
    p.add_argument("--proxy-reload-url", default="")
    p.add_argument("--patron-hints", default="")
    p.add_argument("--destiny-dir", default="")
    p.add_argument("--sandbox-manifest", default="")
    p.add_argument("--conversation-log", default="")
    p.add_argument("--openrouter-yaml", default=str(DEFAULT_OPENROUTER_YAML))
    p.add_argument("--dialogue-prompt", default=str(DEFAULT_DIALOGUE_PROMPT))
    p.add_argument("--instructions-prompt", default=str(DEFAULT_INSTRUCTIONS_PROMPT))
    p.add_argument("--gods-sknpack", default=str(DEFAULT_GODS_SKNPACK))
    p.add_argument("--destiny-model", default="", help="Override OpenRouter model for destiny 4-stage cascade")
    p.add_argument("--offline-destiny", action="store_true", help="Disable live LLM HTTP calls for destiny generation")
    p.add_argument("--allow-live-data", action="store_true")
    p.add_argument("--watch", action="store_true", help="Continuously poll for runtime events")
    p.add_argument("--interval", type=float, default=2.0, help="Poll interval seconds in --watch mode")
    p.add_argument("--once", action="store_true", help="Run one sync pass and exit (default)")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    stage_dir = Path(args.stage_dir)
    graph_db = Path(args.graph_db) if args.graph_db else (stage_dir / "entity_graph_skylive.db")
    fallback_graph = Path(args.fallback_graph_db) if args.fallback_graph_db else None
    skyrimnet_db = Path(args.skyrimnet_db) if args.skyrimnet_db else None
    src_skyrimnet_db = Path(args.source_skyrimnet_db) if args.source_skyrimnet_db else None
    bundle_dir = Path(args.bundle_dir) if args.bundle_dir else None
    skypatcher_ini = Path(args.skypatcher_ini) if args.skypatcher_ini else None
    manifest_path = Path(args.manifest_path) if args.manifest_path else None
    watch_sn_dir = Path(args.watch_skyrimnet_dir) if args.watch_skyrimnet_dir else None
    patron_hints = Path(args.patron_hints) if args.patron_hints else None
    destiny_dir = Path(args.destiny_dir) if args.destiny_dir else None
    sandbox_manifest = Path(args.sandbox_manifest) if args.sandbox_manifest else None
    conv_log = Path(args.conversation_log) if args.conversation_log else None

    def _step() -> dict[str, Any]:
        return run_bridge_once(
            event_log_path=Path(args.event_log) if args.event_log else None,
            live_state_path=Path(args.live_state) if args.live_state else None,
            snapshot_path=Path(args.snapshot) if args.snapshot else None,
            world_graph_path=Path(args.world_graph) if args.world_graph else None,
            stage_dir=stage_dir,
            graph_db_path=graph_db,
            fallback_graph_db_path=fallback_graph,
            skyrimnet_db_path=skyrimnet_db,
            source_skyrimnet_db_path=src_skyrimnet_db,
            allow_live_data=bool(args.allow_live_data),
            bundle_dir=bundle_dir,
            skypatcher_ini_path=skypatcher_ini,
            manifest_path=manifest_path,
            watch_skyrimnet_dir=watch_sn_dir,
            proxy_reload_url=args.proxy_reload_url,
            patron_hints_path=patron_hints,
            destiny_dir=destiny_dir,
            sandbox_manifest_path=sandbox_manifest,
            conversation_log_path=conv_log,
            openrouter_yaml_path=Path(args.openrouter_yaml) if args.openrouter_yaml else None,
            dialogue_response_prompt_path=Path(args.dialogue_prompt) if args.dialogue_prompt else None,
            instructions_prompt_path=Path(args.instructions_prompt) if args.instructions_prompt else None,
            gods_sknpack_path=Path(args.gods_sknpack) if args.gods_sknpack else None,
            destiny_model=args.destiny_model,
            offline_destiny=bool(args.offline_destiny),
        )

    if args.watch and not args.once:
        print(f"SkyLive Stage 5 bridge watching {args.event_log} (interval={args.interval}s)...")
        try:
            while True:
                res = _step()
                if res["events_processed"] > 0:
                    print(
                        f"[bridge] events={res['events_processed']} | seq={res['last_seq']} | "
                        f"graph={res['graph_stats']} | cards={res['card_stats']}"
                    )
                time.sleep(max(0.2, float(args.interval)))
        except KeyboardInterrupt:
            wait_for_destiny_jobs(timeout=5.0)
            return 0
    else:
        res = _step()
        wait_for_destiny_jobs(timeout=90.0)
        print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
