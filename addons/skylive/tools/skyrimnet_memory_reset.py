#!/usr/bin/env python3
"""SkyLive Stage 5: Safe SkyrimNet SQLite memory purge on migrant slot reincarnation."""

from __future__ import annotations

import argparse
import json
import os
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from sync_entity_graph import clone_sqlite_db, is_inside_live_data_dir  # noqa: E402

SANDBOX_MOD_NAMES = ("skylivesandbox.esp", "skylive_sandbox.esp")


def ensure_safe_target_db(
    target_db: Path,
    *,
    source_db: Path | None = None,
    allow_live_data: bool = False,
) -> None:
    """Refuse writes targeting live game Data/ or overwriting source_db unless explicitly allowed."""
    if allow_live_data:
        return
    sentinel = source_db if source_db is not None else Path("/__skylive_no_source_sentinel__")
    if is_inside_live_data_dir(target_db, sentinel):
        raise PermissionError(
            f"Refusing to write inside live Data/ or source DB ({target_db}). "
            "Use a staged output path or pass --allow-live-data."
        )
    resolved = target_db.resolve()
    parts_low = [p.lower() for p in resolved.parts]
    if "data" in parts_low:
        idx = len(parts_low) - 1 - parts_low[::-1].index("data")
        # Check if parent folder looks like Skyrim Data directory (e.g. Data/SKSE or Skyrim Special Edition/Data)
        if idx > 0 and parts_low[idx - 1] in ("skyrim special edition", "game"):
            raise PermissionError(
                f"Refusing to write inside game Data/ ({target_db}) without --allow-live-data."
            )


def find_newest_skyrimnet_db(data_dir: Path) -> Path | None:
    """Find most recently modified SkyrimNet save DB in `data_dir` (read-only lookup)."""
    if not data_dir.is_dir():
        return None
    best: tuple[float, Path] | None = None
    for pattern in ("SkyrimNet-*.db", "SkyrimNet.db"):
        for cand in data_dir.glob(pattern):
            if not cand.is_file() or cand.name.endswith(("-wal", "-shm", "-journal")):
                continue
            try:
                mtime = cand.stat().st_mtime
                for suf in ("-wal", "-journal"):
                    side = Path(f"{cand}{suf}")
                    if side.is_file():
                        mtime = max(mtime, side.stat().st_mtime)
            except OSError:
                continue
            if best is None or mtime > best[0]:
                best = (mtime, cand)
    return best[1] if best else None


def create_minimal_skyrimnet_db(target_db: Path) -> None:
    """Initialize a staged SQLite DB matching real SkyrimNet runtime schema."""
    target_db.parent.mkdir(parents=True, exist_ok=True)
    for side in (target_db, Path(f"{target_db}-wal"), Path(f"{target_db}-shm")):
        if side.exists():
            side.unlink()
    con = sqlite3.connect(str(target_db), timeout=30.0)
    try:
        con.executescript(
            """
            CREATE TABLE IF NOT EXISTS uuid_mappings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uuid BIGINT NOT NULL UNIQUE,
                form_id INTEGER NOT NULL,
                actor_name TEXT,
                bio_template_name TEXT,
                created_at REAL DEFAULT (julianday('now')),
                updated_at REAL DEFAULT (julianday('now')),
                mod_file TEXT DEFAULT NULL,
                local_form_id INTEGER DEFAULT NULL
            );
            CREATE TABLE IF NOT EXISTS identity_aliases (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                old_uuid BIGINT NOT NULL,
                new_uuid BIGINT NOT NULL,
                mod_file TEXT DEFAULT NULL,
                local_form_id INTEGER DEFAULT NULL,
                old_name TEXT DEFAULT NULL,
                new_name TEXT DEFAULT NULL,
                game_time REAL DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
            CREATE TABLE IF NOT EXISTS memories (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_uuid BIGINT NOT NULL,
                content TEXT NOT NULL,
                location TEXT,
                game_time REAL,
                creation_time REAL DEFAULT (julianday('now')),
                related_event_ids TEXT,
                related_actors TEXT,
                emotion TEXT,
                importance_score REAL DEFAULT 0.5,
                tags TEXT,
                memory_type TEXT DEFAULT 'EXPERIENCE',
                embedding_checksum TEXT,
                condition_expr TEXT DEFAULT NULL,
                always_inject INTEGER DEFAULT 0,
                is_active INTEGER DEFAULT 1,
                display_name TEXT DEFAULT NULL,
                pack_id INTEGER DEFAULT NULL,
                knowledge_key TEXT DEFAULT NULL,
                source_key TEXT DEFAULT NULL,
                source_hash TEXT DEFAULT NULL,
                updated_at REAL
            );
            CREATE TABLE IF NOT EXISTS memory_embeddings (
                memory_id INTEGER NOT NULL UNIQUE,
                embedding BLOB NOT NULL,
                dimension INTEGER NOT NULL
            );
            CREATE TABLE IF NOT EXISTS diary_entries (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                actor_uuid BIGINT NOT NULL,
                content TEXT NOT NULL,
                entry_date REAL,
                creation_time REAL DEFAULT (julianday('now')),
                location TEXT,
                emotion TEXT,
                related_event_ids TEXT,
                related_memory_ids TEXT,
                importance_score REAL DEFAULT 0.5,
                tags TEXT,
                updated_at REAL
            );
            CREATE TABLE IF NOT EXISTS npc_groups (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                group_name TEXT NOT NULL UNIQUE,
                description TEXT DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS npc_group_members (
                group_id INTEGER NOT NULL,
                actor_uuid BIGINT NOT NULL,
                PRIMARY KEY (group_id, actor_uuid)
            );
            CREATE TABLE IF NOT EXISTS omnisight_screenshots (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                subject_type TEXT NOT NULL,
                subject_identifier TEXT NOT NULL,
                subject_name TEXT,
                capture_time_local TEXT NOT NULL DEFAULT '',
                capture_timestamp_local REAL NOT NULL DEFAULT 0.0,
                UNIQUE(subject_type, subject_identifier)
            );
            CREATE TABLE IF NOT EXISTS events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                event_type TEXT NOT NULL,
                event_data TEXT NOT NULL,
                location TEXT,
                game_time REAL,
                game_time_str TEXT,
                local_time REAL DEFAULT (julianday('now')),
                actor_UUIDs TEXT,
                originating_actor_UUID BIGINT DEFAULT 0,
                target_actor_UUID BIGINT DEFAULT 0,
                memory_generated_for_actors TEXT DEFAULT '[]',
                playtime INTEGER
            );
            """
        )
        con.commit()
    finally:
        con.close()


def _parse_local_form_id(form_key: str) -> int | None:
    raw = (form_key or "").strip()
    if not raw:
        return None
    tail = raw.split(":", 1)[-1].split("|", 1)[-1].strip()
    if tail.lower().startswith("0x"):
        tail = tail[2:]
    try:
        return int(tail, 16) & 0x00FFFFFF
    except ValueError:
        return None


def _slot_candidate_form_ids(event: dict[str, Any]) -> list[int]:
    cands: list[int] = []
    for key in ("form_key", "ref_form_key"):
        val = str(event.get(key) or "").strip()
        fid = _parse_local_form_id(val)
        if fid:
            cands.append(fid)
    try:
        slot_id = int(event.get("slot_id", -1))
    except (TypeError, ValueError):
        slot_id = -1
    if slot_id >= 0:
        for base in (0x000801 + slot_id, 0x000A01 + slot_id):
            if base not in cands:
                cands.append(base)
    return cands


def _scrub_json_uuid_list(raw: str | None, purged_ints: set[int], purged_strs: set[str]) -> tuple[str | None, bool]:
    if not raw or not raw.strip().startswith("["):
        return raw, False
    try:
        arr = json.loads(raw)
    except json.JSONDecodeError:
        return raw, False
    if not isinstance(arr, list):
        return raw, False
    changed = False
    kept: list[Any] = []
    for item in arr:
        matched = False
        if isinstance(item, int) and item in purged_ints:
            matched = True
        elif isinstance(item, str) and item.strip() in purged_strs:
            matched = True
        else:
            try:
                if int(item) in purged_ints:
                    matched = True
            except (TypeError, ValueError):
                pass
        if matched:
            changed = True
        else:
            kept.append(item)
    if not changed:
        return raw, False
    return json.dumps(kept, ensure_ascii=False, separators=(",", ":")), True


def purge_reincarnated_slots(
    target_db: Path,
    events: list[dict[str, Any]],
    *,
    source_db: Path | None = None,
    allow_live_data: bool = False,
) -> dict[str, Any]:
    """
    Purge stale memories, diaries, embeddings, screenshots, and events for recycled migrant slots.

    Updates `uuid_mappings` to reflect the new slot occupant's name and bio template while
    leaving unrelated baseline and player actors untouched.
    """
    ensure_safe_target_db(target_db, source_db=source_db, allow_live_data=allow_live_data)

    if source_db is not None and source_db.is_file() and not target_db.is_file():
        clone_sqlite_db(source_db, target_db)
    elif not target_db.is_file():
        create_minimal_skyrimnet_db(target_db)

    report: dict[str, Any] = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "target_db": str(target_db),
        "slots_processed": 0,
        "matched_uuids": [],
        "memories_deleted": 0,
        "embeddings_deleted": 0,
        "diaries_deleted": 0,
        "group_members_deleted": 0,
        "screenshots_deleted": 0,
        "aliases_deleted": 0,
        "events_deleted": 0,
        "events_scrubbed": 0,
        "uuid_mappings_updated": 0,
    }
    if not events:
        return report

    con = sqlite3.connect(str(target_db), timeout=30.0)
    try:
        tables = {
            row[0]
            for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
        }
        has_uuid_map = "uuid_mappings" in tables
        has_aliases = "identity_aliases" in tables

        all_purged_uuids: set[int] = set()
        slot_updates: list[tuple[set[int], str, str]] = []

        for ev in events:
            report["slots_processed"] += 1
            form_ids = _slot_candidate_form_ids(ev)
            prev_name = str(ev.get("prev_name_ru") or "").strip()
            new_name = str(ev.get("new_name_ru") or "").strip()
            new_bio = str(ev.get("new_bio_template_name") or "").strip()
            slot_uuids: set[int] = set()

            if has_uuid_map:
                if form_ids:
                    ph_fid = ",".join("?" for _ in form_ids)
                    ph_mod = ",".join("?" for _ in SANDBOX_MOD_NAMES)
                    rows = con.execute(
                        f"""
                        SELECT uuid FROM uuid_mappings
                        WHERE LOWER(COALESCE(mod_file, '')) IN ({ph_mod})
                          AND (local_form_id IN ({ph_fid}) OR (form_id & 16777215) IN ({ph_fid}))
                        """,
                        (*SANDBOX_MOD_NAMES, *form_ids, *form_ids),
                    ).fetchall()
                    for (u,) in rows:
                        if u:
                            slot_uuids.add(int(u))

                if prev_name:
                    allowed_mods = ("", *SANDBOX_MOD_NAMES)
                    ph_mod = ",".join("?" for _ in allowed_mods)
                    rows = con.execute(
                        f"""
                        SELECT uuid FROM uuid_mappings
                        WHERE actor_name = ?
                          AND LOWER(COALESCE(mod_file, '')) IN ({ph_mod})
                        """,
                        (prev_name, *allowed_mods),
                    ).fetchall()
                    for (u,) in rows:
                        if u:
                            slot_uuids.add(int(u))

            if has_aliases:
                if form_ids:
                    ph_fid = ",".join("?" for _ in form_ids)
                    ph_mod = ",".join("?" for _ in SANDBOX_MOD_NAMES)
                    for old_u, new_u in con.execute(
                        f"""
                        SELECT old_uuid, new_uuid FROM identity_aliases
                        WHERE LOWER(COALESCE(mod_file, '')) IN ({ph_mod})
                          AND local_form_id IN ({ph_fid})
                        """,
                        (*SANDBOX_MOD_NAMES, *form_ids),
                    ).fetchall():
                        if old_u:
                            slot_uuids.add(int(old_u))
                        if new_u:
                            slot_uuids.add(int(new_u))

                # Fixed-point alias closure
                while slot_uuids:
                    cur_list = sorted(slot_uuids)
                    ph = ",".join("?" for _ in cur_list)
                    added = False
                    for old_u, new_u in con.execute(
                        f"SELECT old_uuid, new_uuid FROM identity_aliases WHERE old_uuid IN ({ph}) OR new_uuid IN ({ph})",
                        (*cur_list, *cur_list),
                    ).fetchall():
                        for cand_u in (old_u, new_u):
                            if cand_u and int(cand_u) not in slot_uuids:
                                slot_uuids.add(int(cand_u))
                                added = True
                    if not added:
                        break

            if slot_uuids:
                all_purged_uuids.update(slot_uuids)
                slot_updates.append((slot_uuids, new_name, new_bio))

        if not all_purged_uuids:
            return report

        uuid_list = sorted(all_purged_uuids)
        str_uuids = [str(u) for u in uuid_list]
        str_uuid_set = set(str_uuids)
        ph_u = ",".join("?" for _ in uuid_list)
        report["matched_uuids"] = uuid_list

        con.execute("BEGIN")
        try:
            if "memories" in tables:
                if "memory_embeddings" in tables:
                    cur = con.execute(
                        f"DELETE FROM memory_embeddings WHERE memory_id IN (SELECT id FROM memories WHERE actor_uuid IN ({ph_u}))",
                        uuid_list,
                    )
                    report["embeddings_deleted"] += cur.rowcount if cur.rowcount >= 0 else 0
                cur = con.execute(f"DELETE FROM memories WHERE actor_uuid IN ({ph_u})", uuid_list)
                report["memories_deleted"] += cur.rowcount if cur.rowcount >= 0 else 0

            if "diary_entries" in tables:
                cur = con.execute(f"DELETE FROM diary_entries WHERE actor_uuid IN ({ph_u})", uuid_list)
                report["diaries_deleted"] += cur.rowcount if cur.rowcount >= 0 else 0

            if "npc_group_members" in tables:
                cur = con.execute(f"DELETE FROM npc_group_members WHERE actor_uuid IN ({ph_u})", uuid_list)
                report["group_members_deleted"] += cur.rowcount if cur.rowcount >= 0 else 0

            if "omnisight_screenshots" in tables:
                cur = con.execute(
                    f"DELETE FROM omnisight_screenshots WHERE subject_type = 'actor' AND subject_identifier IN ({ph_u})",
                    str_uuids,
                )
                report["screenshots_deleted"] += cur.rowcount if cur.rowcount >= 0 else 0

            if has_aliases:
                cur = con.execute(
                    f"DELETE FROM identity_aliases WHERE old_uuid IN ({ph_u}) OR new_uuid IN ({ph_u})",
                    (*uuid_list, *uuid_list),
                )
                report["aliases_deleted"] += cur.rowcount if cur.rowcount >= 0 else 0

            if "events" in tables:
                cur = con.execute(
                    f"DELETE FROM events WHERE originating_actor_UUID IN ({ph_u}) OR target_actor_UUID IN ({ph_u})",
                    (*uuid_list, *uuid_list),
                )
                report["events_deleted"] += cur.rowcount if cur.rowcount >= 0 else 0

                # Scrub remaining shared events' actor_UUIDs / memory_generated_for_actors JSON arrays
                like_clauses = " OR ".join(
                    ["actor_UUIDs LIKE ? OR memory_generated_for_actors LIKE ?"] * len(str_uuids)
                )
                like_params: list[str] = []
                for su in str_uuids:
                    pat = f"%{su}%"
                    like_params.extend([pat, pat])

                scrub_rows: list[tuple[str | None, str | None, int]] = []
                for ev_id, a_json, m_json in con.execute(
                    f"SELECT id, actor_UUIDs, memory_generated_for_actors FROM events WHERE {like_clauses}",
                    like_params,
                ).fetchall():
                    new_a, ch_a = _scrub_json_uuid_list(a_json, all_purged_uuids, str_uuid_set)
                    new_m, ch_m = _scrub_json_uuid_list(m_json, all_purged_uuids, str_uuid_set)
                    if ch_a or ch_m:
                        scrub_rows.append((new_a, new_m, int(ev_id)))
                if scrub_rows:
                    con.executemany(
                        "UPDATE events SET actor_UUIDs = ?, memory_generated_for_actors = ? WHERE id = ?",
                        scrub_rows,
                    )
                    report["events_scrubbed"] += len(scrub_rows)

            if has_uuid_map:
                for slot_uuids, new_name, new_bio in slot_updates:
                    if not new_name and not new_bio:
                        continue
                    slist = sorted(slot_uuids)
                    ph_s = ",".join("?" for _ in slist)
                    set_parts = ["updated_at = julianday('now')"]
                    params: list[Any] = []
                    if new_name:
                        set_parts.append("actor_name = ?")
                        params.append(new_name)
                    if new_bio:
                        set_parts.append("bio_template_name = ?")
                        params.append(new_bio)
                    cur = con.execute(
                        f"UPDATE uuid_mappings SET {', '.join(set_parts)} WHERE uuid IN ({ph_s})",
                        (*params, *slist),
                    )
                    report["uuid_mappings_updated"] += cur.rowcount if cur.rowcount >= 0 else 0

            con.commit()
        except Exception:
            con.rollback()
            raise
    finally:
        con.close()
    return report


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Purge SkyrimNet SQLite memories for reincarnated SkyLive migrant slots")
    p.add_argument("--queue", required=True, help="Path to memory_reset_queue.json or JSON event list")
    p.add_argument("--target-db", required=True, help="Path to staged/target SkyrimNet SQLite DB")
    p.add_argument("--source-db", default="", help="Optional source SkyrimNet-*.db to clone read-only if target missing")
    p.add_argument("--allow-live-data", action="store_true", help="Explicitly permit modifying files inside game Data/")
    p.add_argument("--report-out", default="", help="Optional JSON report output path")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    queue_raw = json.loads(Path(args.queue).read_text(encoding="utf-8"))
    events = queue_raw.get("events", []) if isinstance(queue_raw, dict) else list(queue_raw)
    src_db = Path(args.source_db) if args.source_db else None
    rep = purge_reincarnated_slots(
        Path(args.target_db),
        events,
        source_db=src_db,
        allow_live_data=bool(args.allow_live_data),
    )
    if args.report_out:
        out_p = Path(args.report_out)
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps(rep, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"SkyrimNet memory reset: slots={rep['slots_processed']} | matched_uuids={len(rep['matched_uuids'])} | "
        f"memories_deleted={rep['memories_deleted']} | events_deleted={rep['events_deleted']} | "
        f"events_scrubbed={rep['events_scrubbed']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
