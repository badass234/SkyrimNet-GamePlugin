#!/usr/bin/env python3
"""Categorized Dialogue & Morrowind-Style Knowledge Tag Engine.

Indexes live SkyrimNet runtime SQLite events/memories together with the Entity
Property Multigraph and the pre-built canonical `tag_catalog` to provide:
1. Utterance categorization across Skyrim + Morrowind buckets:
   - say (Сказать / Дружеское / Флирт / По разговору)
   - learn (Узнать: canonical catalog topics heard elsewhere, not yet discussed with this NPC)
   - rumors (Слухи: canonical location, hold, faction, and peer tags)
   - work (Работа: jobs, favors, contracts)
   - conflict (Конфликт: peaceful/bribe/intimidate/provoke)
2. Zero dynamic tag generation: all topic tags are matched strictly against the
   pre-computed `tag_catalog` (unique, nominative UI labels with pre-computed
   6-case Russian declensions for natural contextual speech).
3. Persistent SQLite topic & turn tracking (`dialogue_knowledge.db`).
"""

from __future__ import annotations

import glob
import json
import logging
import os
import re
import sqlite3
import threading
import time
import urllib.request
from typing import Any, Callable

from graph_store import EntityGraphStore, normalize_name
from scoring import QueryContext
from tag_catalog import TagCatalog, TagEntry, ensure_catalog_schema, make_prep_o, render_tag_line

LOG = logging.getLogger("entity_guardrail_proxy.dialogue")

_RAW_FORM_FAC_RE = re.compile(r"\.(?:esm|esp|esl):[0-9a-fA-F]+$")

_CONFLICT_RE = re.compile(
    r"(убью|приконч|сдохн|перереж|выпотрош|брось оружие|доставай клинок|пожалеешь|"
    r"убирайся|проваливай|заткнись|хватит врать|лжец|подлец|тварь|мразь|подонок|"
    r"сука|нарываешься|драться|вызов|септимов.*забуд|взятк|подкуп|заплачу чтоб|"
    r"угроз|расквитаемся|поплатишься|bribe|threaten|kill you|draw your weapon)",
    flags=re.IGNORECASE,
)
_WORK_RE = re.compile(
    r"(работ|работёнк|работенк|подработ|задани|поручени|заказ|нанят|найм|"
    r"нужна помощь|помочь|помощь нужна|есть дело|дело есть|контракт|наград|голов|"
    r"объявлен|разыск|bounty|work|job|errand|contract|task)",
    flags=re.IGNORECASE,
)
_RUMOR_RE = re.compile(
    r"(слух|слухи|новост|что слышно|что происходит|что нового|сплетн|говорят|"
    r"обстановк|беспоряд|стража говорит|в городе|в этих краях|последнее время|"
    r"rumor|rumour|news|gossip|lately)",
    flags=re.IGNORECASE,
)
_LEARN_RE = re.compile(
    r"(кто так|кто это|где находит|где найти|где искать|что ты знаешь|"
    r"слышал о|слышала о|слышал про|слышала про|расскажи о|расскажи про|"
    r"расскажите про|что случилось|откуда|почему|зачем|как попасть|как найти|"
    r"правда ли|объясни|поведай|who is|where is|tell me about|heard about)",
    flags=re.IGNORECASE,
)
_FLIRT_RE = re.compile(
    r"(красив|прекрасн|очаровательн|милая|милый|симпатич|нравишься|любл|"
    r"поцелу|обнять|обним|свидани|флирт|соблазн|нежно|глаза у тебя|"
    r"улыбк|хороша|красавиц|сердце|flirt|gorgeous|handsome|cute|darling|kiss)",
    flags=re.IGNORECASE,
)
_FRIENDLY_RE = re.compile(
    r"(привет|здравств|доброе утро|добрый день|добрый вечер|рад видеть|рада видеть|"
    r"как дела|как ты|как сам|как сама|спасибо|благодар|удачи|береги себя|"
    r"договорились|согласен|согласна|славно|отлично|здорово|приятно|"
    r"друг|товарищ|брат|сестра|выпьем|кружк|шутк|ха-ха|ахах|hello|thanks)",
    flags=re.IGNORECASE,
)

CATEGORY_LABELS = {
    "say": "Сказать",
    "learn": "Узнать",
    "rumors": "Слухи",
    "work": "Работа",
    "conflict": "Конфликт",
}

_ALLOWED_SAY_SUBLABELS = frozenset({"Сказать", "Дружеское", "Флирт", "По разговору"})


def effective_db_mtime(db_path: str) -> float:
    """Return latest mtime across db_path and optional WAL/journal sidecars."""
    mtime = os.stat(db_path).st_mtime
    for suffix in ("-wal", "-journal"):
        side = db_path + suffix
        if os.path.isfile(side):
            mtime = max(mtime, os.stat(side).st_mtime)
    return mtime


def find_newest_skyrimnet_db(watch_dir: str) -> tuple[float, str] | None:
    """Return (effective_mtime, db_path) for the most recently updated SkyrimNet DB."""
    if not watch_dir or not os.path.isdir(watch_dir):
        return None
    candidates: list[tuple[float, str]] = []
    for pattern in ("SkyrimNet-*.db", "SkyrimNet.db"):
        for path in glob.glob(os.path.join(watch_dir, pattern)):
            if os.path.isfile(path):
                try:
                    candidates.append((effective_db_mtime(path), path))
                except OSError:
                    continue
    if not candidates:
        return None
    return max(candidates, key=lambda item: (item[0], item[1]))


def open_sqlite_ro(db_path: str) -> sqlite3.Connection:
    """Open SQLite DB read-only without blocking active SkyrimNet writers."""
    try:
        return sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)
    except Exception:
        return sqlite3.connect(db_path, timeout=3.0)


def classify_utterance(role: str, text: str, in_combat: bool = False) -> dict[str, Any]:
    """Classify an utterance into (category, sublabel, is_conflict)."""
    clean = (text or "").strip()
    if in_combat or _CONFLICT_RE.search(clean):
        return {"category": "conflict", "sublabel": "Конфликт", "is_conflict": True}
    if _WORK_RE.search(clean):
        return {"category": "work", "sublabel": "Работа", "is_conflict": False}
    if _RUMOR_RE.search(clean):
        return {"category": "rumors", "sublabel": "Слухи", "is_conflict": False}
    if _LEARN_RE.search(clean):
        return {"category": "learn", "sublabel": "Узнать", "is_conflict": False}
    if _FLIRT_RE.search(clean):
        return {"category": "say", "sublabel": "Флирт", "is_conflict": False}
    if _FRIENDLY_RE.search(clean):
        return {"category": "say", "sublabel": "Дружеское", "is_conflict": False}
    return {"category": "say", "sublabel": "Сказать", "is_conflict": False}


def extract_topics(
    text: str,
    catalog: TagCatalog | None = None,
    *,
    exclude_names: set[str] | None = None,
    exclude_tag_ids: set[str] | None = None,
    max_tags: int = 6,
) -> list[str]:
    """Match canonical pre-built catalog tags present in text (zero dynamic tag creation)."""
    if catalog is None:
        return []
    entries = catalog.match_text(
        text,
        exclude_names=exclude_names,
        exclude_tag_ids=exclude_tag_ids,
        max_tags=max_tags,
    )
    return [e.label_nom for e in entries]


class DialogueKnowledgeStore:
    """Persistent SQLite storage for categorized dialogue turns, known topics, and pre-built catalog."""

    def __init__(self, db_path: str) -> None:
        self.db_path = db_path
        self._lock = threading.RLock()
        self.last_synced_by_db: dict[str, int] = {}
        parent = os.path.dirname(os.path.abspath(db_path)) if db_path != ":memory:" else ""
        if parent:
            os.makedirs(parent, exist_ok=True)
        self._init_schema()
        self.catalog = TagCatalog.load_sqlite(self.db_path)

    def reload_catalog(self) -> TagCatalog:
        with self._lock:
            self.catalog = TagCatalog.load_sqlite(self.db_path)
            return self.catalog

    def _connect(self) -> sqlite3.Connection:
        con = sqlite3.connect(self.db_path, timeout=15.0)
        con.execute("PRAGMA journal_mode=WAL;")
        con.execute("PRAGMA synchronous=NORMAL;")
        return con

    def _init_schema(self) -> None:
        with self._lock:
            con = self._connect()
            try:
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS dialogue_turns (
                        source_db TEXT NOT NULL,
                        event_id INTEGER NOT NULL,
                        role TEXT NOT NULL,
                        speaker TEXT NOT NULL,
                        target TEXT NOT NULL,
                        location TEXT NOT NULL,
                        text TEXT NOT NULL,
                        category TEXT NOT NULL,
                        sublabel TEXT NOT NULL,
                        tags_json TEXT NOT NULL,
                        is_conflict INTEGER NOT NULL DEFAULT 0,
                        created_at REAL NOT NULL,
                        PRIMARY KEY (source_db, event_id)
                    )
                    """
                )
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS known_topics (
                        topic_key TEXT PRIMARY KEY,
                        label TEXT NOT NULL,
                        category TEXT NOT NULL,
                        source_speaker TEXT NOT NULL,
                        source_location TEXT NOT NULL,
                        summary TEXT NOT NULL,
                        heard_at REAL NOT NULL,
                        discussed_with_json TEXT NOT NULL
                    )
                    """
                )
                con.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sync_state (
                        source_db TEXT PRIMARY KEY,
                        last_event_id INTEGER NOT NULL,
                        last_memory_id INTEGER NOT NULL DEFAULT 0
                    )
                    """
                )
                ensure_catalog_schema(con)
                con.commit()
            finally:
                con.close()

    def get_sync_cursor(self, source_db: str) -> tuple[int, int]:
        with self._lock:
            con = self._connect()
            try:
                row = con.execute(
                    "SELECT last_event_id, last_memory_id FROM sync_state WHERE source_db = ?",
                    (source_db,),
                ).fetchone()
                return (int(row[0]), int(row[1])) if row else (0, 0)
            finally:
                con.close()

    def set_sync_cursor(self, source_db: str, last_event_id: int, last_memory_id: int) -> None:
        with self._lock:
            con = self._connect()
            try:
                con.execute(
                    """
                    INSERT INTO sync_state (source_db, last_event_id, last_memory_id)
                    VALUES (?, ?, ?)
                    ON CONFLICT(source_db) DO UPDATE SET
                        last_event_id = MAX(last_event_id, excluded.last_event_id),
                        last_memory_id = MAX(last_memory_id, excluded.last_memory_id)
                    """,
                    (source_db, last_event_id, last_memory_id),
                )
                con.commit()
            finally:
                con.close()

    def upsert_turn(self, turn: dict[str, Any]) -> None:
        with self._lock:
            con = self._connect()
            try:
                con.execute(
                    """
                    INSERT INTO dialogue_turns (
                        source_db, event_id, role, speaker, target, location,
                        text, category, sublabel, tags_json, is_conflict, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_db, event_id) DO UPDATE SET
                        category = excluded.category,
                        sublabel = excluded.sublabel,
                        tags_json = excluded.tags_json,
                        is_conflict = excluded.is_conflict
                    """,
                    (
                        turn["source_db"],
                        int(turn["event_id"]),
                        turn["role"],
                        turn["speaker"],
                        turn["target"],
                        turn["location"],
                        turn["text"],
                        turn["category"],
                        turn["sublabel"],
                        json.dumps(turn.get("tags") or [], ensure_ascii=False),
                        1 if turn.get("is_conflict") else 0,
                        float(turn.get("created_at") or time.time()),
                    ),
                )
                con.commit()
            finally:
                con.close()

    def upsert_known_topic(
        self,
        *,
        tag_id: str,
        category: str,
        source_speaker: str,
        source_location: str,
        summary: str,
        heard_at: float,
        discussed_with: set[str] | None = None,
    ) -> None:
        """Activate/update a pre-built catalog topic inside known_topics (rejects uncataloged tags)."""
        entry = self.catalog.by_id.get(tag_id) or self.catalog.lookup(tag_id)
        if entry is None:
            return
        canonical_key = entry.tag_id
        canonical_label = entry.label_nom
        add_norms = {normalize_name(n) for n in (discussed_with or set()) if normalize_name(n)}

        with self._lock:
            con = self._connect()
            try:
                row = con.execute(
                    "SELECT discussed_with_json, heard_at, summary FROM known_topics WHERE topic_key = ?",
                    (canonical_key,),
                ).fetchone()
                existing_discussed: set[str] = set()
                existing_heard = heard_at
                existing_summary = summary
                if row:
                    try:
                        existing_discussed = set(json.loads(row[0] or "[]"))
                    except Exception:
                        existing_discussed = set()
                    existing_heard = max(float(row[1] or 0.0), heard_at)
                    if row[2] and len(str(row[2])) > len(summary):
                        existing_summary = str(row[2])
                merged = sorted(existing_discussed | add_norms)
                con.execute(
                    """
                    INSERT INTO known_topics (
                        topic_key, label, category, source_speaker, source_location,
                        summary, heard_at, discussed_with_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(topic_key) DO UPDATE SET
                        label = excluded.label,
                        source_speaker = CASE WHEN excluded.source_speaker != '' THEN excluded.source_speaker ELSE known_topics.source_speaker END,
                        source_location = CASE WHEN excluded.source_location != '' THEN excluded.source_location ELSE known_topics.source_location END,
                        summary = excluded.summary,
                        heard_at = MAX(known_topics.heard_at, excluded.heard_at),
                        discussed_with_json = excluded.discussed_with_json
                    """,
                    (
                        canonical_key,
                        canonical_label,
                        category,
                        source_speaker,
                        source_location,
                        existing_summary[:220],
                        existing_heard,
                        json.dumps(merged, ensure_ascii=False),
                    ),
                )
                con.commit()
            finally:
                con.close()

    def get_learn_candidates(
        self,
        speaker_name: str,
        *,
        exclude_names: set[str] | None = None,
        limit: int = 24,
    ) -> list[dict[str, Any]]:
        """Return verified catalog topics NOT yet discussed with speaker_name."""
        norm_spk = normalize_name(speaker_name)
        spk_entry = self.catalog.lookup(speaker_name) if speaker_name else None
        spk_norms = {n for n in (norm_spk, spk_entry.norm_nom if spk_entry else "") if n}
        excluded_ids: set[str] = set()
        excluded_norms: set[str] = set()
        for nm in list(exclude_names or set()) + ([speaker_name] if speaker_name else []):
            nn = normalize_name(nm)
            if nn:
                excluded_norms.add(nn)
            ent = self.catalog.lookup(nm)
            if ent is not None:
                excluded_ids.add(ent.tag_id)
                excluded_norms.add(ent.norm_nom)

        with self._lock:
            con = self._connect()
            try:
                rows = con.execute(
                    "SELECT kt.topic_key, tc.label_nom, tc.kind, kt.category, kt.source_speaker, "
                    "kt.source_location, kt.summary, kt.heard_at, kt.discussed_with_json "
                    "FROM known_topics kt "
                    "INNER JOIN tag_catalog tc ON kt.topic_key = tc.tag_id "
                    "ORDER BY kt.heard_at DESC LIMIT 200"
                ).fetchall()
            finally:
                con.close()

        out: list[dict[str, Any]] = []
        for tkey, label_nom, kind, cat, src_spk, src_loc, summary, heard_at, disc_json in rows:
            if tkey in excluded_ids or normalize_name(label_nom) in excluded_norms:
                continue
            try:
                discussed = set(json.loads(disc_json or "[]"))
            except Exception:
                discussed = set()
            if spk_norms and any(sn in discussed for sn in spk_norms):
                continue
            out.append({
                "topic_key": tkey,
                "tag_id": tkey,
                "label": label_nom,
                "kind": kind,
                "category": cat,
                "source_speaker": src_spk,
                "source_location": src_loc,
                "summary": summary,
                "heard_at": float(heard_at or 0.0),
            })
            if len(out) >= limit:
                break
        return out

    def get_turn_metadata(self, source_db: str, event_ids: list[int]) -> dict[int, dict[str, Any]]:
        if not event_ids:
            return {}
        placeholders = ",".join("?" for _ in event_ids)
        with self._lock:
            con = self._connect()
            try:
                rows = con.execute(
                    f"SELECT event_id, category, sublabel, tags_json, is_conflict "
                    f"FROM dialogue_turns WHERE source_db = ? AND event_id IN ({placeholders})",
                    [source_db, *event_ids],
                ).fetchall()
            finally:
                con.close()
        out: dict[int, dict[str, Any]] = {}
        for eid, cat, sub, tags_j, conf in rows:
            try:
                tags = json.loads(tags_j or "[]")
            except Exception:
                tags = []
            out[int(eid)] = {
                "category": cat,
                "sublabel": sub,
                "tags": tags,
                "is_conflict": bool(conf),
            }
        return out


def _read_uuid_meta(con: sqlite3.Connection) -> tuple[dict[str, str], set[str], set[str]]:
    """Return (uuid_to_name, player_uuids, player_names) from uuid_mappings."""
    uuid_to_name: dict[str, str] = {}
    player_uuids: set[str] = set()
    player_names: set[str] = set()
    try:
        rows = con.execute("SELECT uuid, form_id, actor_name, bio_template_name FROM uuid_mappings").fetchall()
    except Exception:
        return uuid_to_name, player_uuids, player_names

    for u, fid, name, bio in rows:
        su = str(u or "").strip()
        sname = str(name or "").strip()
        if su and sname:
            uuid_to_name[su] = sname
        if fid == 20 or str(bio or "") == "player_special":
            if su:
                player_uuids.add(su)
            if sname:
                player_names.add(sname)
    return uuid_to_name, player_uuids, player_names


def _parse_uuid_list(raw: Any) -> list[str]:
    if not raw:
        return []
    if isinstance(raw, list):
        return [str(x).strip() for x in raw if str(x).strip() and str(x).strip() != "0"]
    try:
        arr = json.loads(str(raw))
        if isinstance(arr, list):
            return [str(x).strip() for x in arr if str(x).strip() and str(x).strip() != "0"]
    except Exception:
        pass
    return []


def sync_from_skyrimnet_db(
    watch_dir: str,
    knowledge: DialogueKnowledgeStore,
    graph_store: EntityGraphStore | None = None,
) -> tuple[str | None, int, dict[str, str], set[str], set[str]]:
    """Incrementally ingest SkyrimNet memories and dialogue events, matching ONLY tag_catalog."""
    newest = find_newest_skyrimnet_db(watch_dir)
    if newest is None:
        return None, 0, {}, set(), set()

    _, db_path = newest
    db_key = os.path.basename(db_path)
    last_ev_id, last_mem_id = knowledge.get_sync_cursor(db_key)

    con = open_sqlite_ro(db_path)
    try:
        uuid_to_name, player_uuids, player_names = _read_uuid_meta(con)

        for r in con.execute(
            "SELECT originating_actor_UUID, event_data FROM events "
            "WHERE event_type LIKE 'dialogue_player%' ORDER BY id DESC LIMIT 1"
        ):
            if r[0]:
                player_uuids.add(str(r[0]).strip())
            try:
                ed = json.loads(r[1] or "{}")
                pname = str(ed.get("player_name") or ed.get("speaker") or "").strip()
                if pname:
                    player_names.add(pname)
            except Exception:
                pass

        # 1. Sync new memories by matching content/tags against pre-built catalog ONLY
        max_mem_id = last_mem_id
        mem_rows = con.execute(
            "SELECT id, actor_uuid, location, tags, content, creation_time "
            "FROM memories WHERE id > ? ORDER BY id ASC LIMIT 200",
            (last_mem_id,),
        ).fetchall()
        for mid, act_u, loc, tags_raw, content, ctime in mem_rows:
            max_mem_id = max(max_mem_id, int(mid))
            act_name = uuid_to_name.get(str(act_u or "").strip(), "")
            is_player_mem = str(act_u or "").strip() in player_uuids or normalize_name(act_name) in {
                normalize_name(n) for n in player_names
            }
            discussed = set() if is_player_mem or not act_name else {act_name}
            try:
                tags_arr = json.loads(tags_raw or "[]")
            except Exception:
                tags_arr = []
            blob_parts = [str(content or "")]
            if isinstance(tags_arr, list):
                for t in tags_arr:
                    blob_parts.append(str(t).replace("_", " ").replace("-", " "))
            if loc:
                blob_parts.append(str(loc))
            blob = " ".join(p for p in blob_parts if p).strip()
            excl_mem = set(player_names)
            if act_name:
                excl_mem.add(act_name)

            matched_mem = knowledge.catalog.match_text(blob, exclude_names=excl_mem, max_tags=6)
            for entry in matched_mem:
                knowledge.upsert_known_topic(
                    tag_id=entry.tag_id,
                    category=entry.default_category or "learn",
                    source_speaker=act_name,
                    source_location=str(loc or "").strip(),
                    summary=str(content or "")[:180],
                    heard_at=float(ctime or time.time()),
                    discussed_with=discussed,
                )

        # 2. Sync new dialogue events (excluding passive ambient dialogue_background chatter)
        max_ev_id = last_ev_id
        ev_rows = con.execute(
            "SELECT id, event_type, event_data, location, local_time, actor_UUIDs, "
            "originating_actor_UUID, target_actor_UUID "
            "FROM events WHERE id > ? ORDER BY id ASC LIMIT 400",
            (last_ev_id,),
        ).fetchall()
        for eid, ev_type, ev_raw, loc, ltime, act_uuids_raw, orig_u, tgt_u in ev_rows:
            max_ev_id = max(max_ev_id, int(eid))
            et = str(ev_type or "").lower()
            if et not in ("dialogue", "dialogue_npc", "dialogue_player", "dialogue_player_stt", "dialogue_player_text"):
                continue
            try:
                ed = json.loads(ev_raw or "{}")
            except Exception:
                continue
            line = str(ed.get("dialogue") or "").strip()
            if not line:
                continue

            is_player = et.startswith("dialogue_player") or str(orig_u or "").strip() in player_uuids
            role = "player" if is_player else "npc"
            spk_name = str(ed.get("speaker") or ed.get("player_name") or uuid_to_name.get(str(orig_u or ""), "")).strip()
            tgt_name = str(ed.get("target") or ed.get("listener") or uuid_to_name.get(str(tgt_u or ""), "")).strip()

            participants: set[str] = set()
            for u in [orig_u, tgt_u, *_parse_uuid_list(act_uuids_raw)]:
                su = str(u or "").strip()
                if su and su not in player_uuids and su in uuid_to_name:
                    participants.add(uuid_to_name[su])
            if not is_player and spk_name:
                participants.add(spk_name)
            if tgt_name and normalize_name(tgt_name) not in {normalize_name(n) for n in player_names}:
                participants.add(tgt_name)

            cls = classify_utterance(role, line)
            excl = set(player_names) | participants
            matched_entries = knowledge.catalog.match_text(line, exclude_names=excl, max_tags=6)
            tags = [e.label_nom for e in matched_entries]

            turn = {
                "source_db": db_key,
                "event_id": int(eid),
                "role": role,
                "speaker": spk_name or ("Игрок" if is_player else "Собеседник"),
                "target": tgt_name,
                "location": str(loc or "").strip(),
                "text": line,
                "category": cls["category"],
                "sublabel": cls["sublabel"],
                "tags": tags,
                "is_conflict": cls["is_conflict"],
                "created_at": float(ltime or time.time()),
            }
            knowledge.upsert_turn(turn)

            direct_npcs: set[str] = set()
            if not is_player and spk_name:
                direct_npcs.add(spk_name)
            if is_player:
                if tgt_name and normalize_name(tgt_name) not in {normalize_name(n) for n in player_names}:
                    direct_npcs.add(tgt_name)
                elif len(participants) == 1:
                    direct_npcs.update(participants)

            for entry in matched_entries:
                knowledge.upsert_known_topic(
                    tag_id=entry.tag_id,
                    category="say" if is_player else "learn",
                    source_speaker=spk_name,
                    source_location=str(loc or "").strip(),
                    summary=f"{spk_name}: {line[:120]}",
                    heard_at=float(ltime or time.time()),
                    discussed_with=direct_npcs,
                )

        if max_ev_id > last_ev_id or max_mem_id > last_mem_id:
            knowledge.set_sync_cursor(db_key, max_ev_id, max_mem_id)
        elif last_ev_id == 0:
            row_max = con.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()
            max_ev_id = int(row_max[0]) if row_max else 0
            knowledge.set_sync_cursor(db_key, max_ev_id, max_mem_id)

        latest_row = con.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()
        latest_id = int(latest_row[0]) if latest_row else max_ev_id
        return db_path, latest_id, uuid_to_name, player_uuids, player_names
    except Exception as exc:
        LOG.warning("sync_from_skyrimnet_db error: %s", exc)
        return db_path, 0, {}, set(), set()
    finally:
        con.close()


def fetch_speaker_transcript(
    watch_dir: str,
    knowledge: DialogueKnowledgeStore,
    graph_store: EntityGraphStore | None,
    speaker: str,
    speaker_uuid: str = "",
    *,
    limit: int = 16,
    uuid_to_name: dict[str, str] | None = None,
    player_uuids: set[str] | None = None,
) -> tuple[int, list[dict[str, Any]]]:
    """Fetch recent player/NPC dialogue turns involving speaker_uuid / speaker."""
    newest = find_newest_skyrimnet_db(watch_dir)
    if newest is None:
        return 0, []
    _, db_path = newest
    db_key = os.path.basename(db_path)
    norm_target = normalize_name(speaker)

    con = open_sqlite_ro(db_path)
    try:
        u2n = uuid_to_name or {}
        p_uuids = set(player_uuids or set())
        if not u2n:
            u2n, p_uuids, _ = _read_uuid_meta(con)

        target_uuids: set[str] = set()
        if speaker_uuid and speaker_uuid.strip() and speaker_uuid.strip() != "0":
            target_uuids.add(speaker_uuid.strip())
        if norm_target:
            for u, nm in u2n.items():
                if normalize_name(nm) == norm_target:
                    target_uuids.add(u)

        rows = con.execute(
            "SELECT id, event_type, event_data, location, game_time_str, local_time, "
            "actor_UUIDs, originating_actor_UUID, target_actor_UUID "
            "FROM events "
            "WHERE event_type IN ('dialogue', 'dialogue_npc', 'dialogue_player', 'dialogue_player_stt', 'dialogue_player_text') "
            "ORDER BY id DESC LIMIT 180"
        ).fetchall()

        latest_row = con.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()
        latest_id = int(latest_row[0]) if latest_row else 0

        matched_raw: list[dict[str, Any]] = []
        matched_ids: list[int] = []
        for eid, ev_type, ev_raw, loc, gtime_str, ltime, act_uuids_raw, orig_u, tgt_u in rows:
            try:
                ed = json.loads(ev_raw or "{}")
            except Exception:
                continue
            line = str(ed.get("dialogue") or "").strip()
            if not line:
                continue
            et = str(ev_type or "").lower()
            is_player = et.startswith("dialogue_player") or str(orig_u or "").strip() in p_uuids
            spk_field = str(ed.get("speaker") or ed.get("player_name") or "").strip()
            tgt_field = str(ed.get("target") or ed.get("listener") or "").strip()
            orig_s = str(orig_u or "").strip()
            tgt_s = str(tgt_u or "").strip()
            actors_list = _parse_uuid_list(act_uuids_raw)

            belongs = False
            if not norm_target and not target_uuids:
                belongs = True
            elif is_player:
                if (
                    tgt_s in target_uuids
                    or (norm_target and normalize_name(tgt_field) == norm_target)
                    or (any(u in target_uuids for u in actors_list) and not tgt_field)
                ):
                    belongs = True
            else:
                if (
                    orig_s in target_uuids
                    or tgt_s in target_uuids
                    or (norm_target and (normalize_name(spk_field) == norm_target or normalize_name(tgt_field) == norm_target))
                ):
                    belongs = True

            if not belongs:
                continue

            role = "player" if is_player else "npc"
            disp_speaker = spk_field or u2n.get(orig_s, "") or ("Игрок" if is_player else speaker)
            matched_ids.append(int(eid))
            matched_raw.append({
                "id": int(eid),
                "role": role,
                "speaker": disp_speaker,
                "target": tgt_field or u2n.get(tgt_s, ""),
                "location": str(loc or "").strip(),
                "text": line,
                "time_str": str(gtime_str or "").strip(),
                "created_at": float(ltime or 0.0),
            })
            if len(matched_raw) >= limit:
                break

        meta_map = knowledge.get_turn_metadata(db_key, matched_ids)
        turns: list[dict[str, Any]] = []
        for item in reversed(matched_raw):
            cached = meta_map.get(item["id"])
            if cached:
                cat = cached["category"]
                sub = cached["sublabel"]
                tags = cached["tags"]
                is_conf = cached["is_conflict"]
            else:
                cls = classify_utterance(item["role"], item["text"])
                cat = cls["category"]
                sub = cls["sublabel"]
                tags = extract_topics(item["text"], knowledge.catalog, exclude_names={speaker} if speaker else None)
                is_conf = cls["is_conflict"]
            turns.append({
                "id": item["id"],
                "role": item["role"],
                "speaker": item["speaker"],
                "location": item["location"],
                "text": item["text"],
                "category": cat,
                "sublabel": sub,
                "tags": tags,
                "is_conflict": is_conf,
                "time_str": item["time_str"],
            })
        return latest_id, turns
    finally:
        con.close()


def poll_dialogue_updates(
    watch_dir: str,
    knowledge: DialogueKnowledgeStore,
    graph_store: EntityGraphStore | None,
    speaker: str = "",
    speaker_uuid: str = "",
    since_id: int = 0,
) -> dict[str, Any]:
    """Lightweight poll (<5ms): check whether new SkyrimNet DB events exist after since_id."""
    newest = find_newest_skyrimnet_db(watch_dir)
    if newest is None:
        return {"ok": True, "has_updates": False, "latest_event_id": since_id, "new_turns": []}

    _, db_path = newest
    con = open_sqlite_ro(db_path)
    try:
        row = con.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()
        latest_id = int(row[0]) if row else 0
    finally:
        con.close()

    if latest_id <= since_id:
        return {"ok": True, "has_updates": False, "latest_event_id": latest_id, "new_turns": []}

    _, synced_latest, u2n, p_uuids, _ = sync_from_skyrimnet_db(watch_dir, knowledge, graph_store)
    _, recent = fetch_speaker_transcript(
        watch_dir,
        knowledge,
        graph_store,
        speaker,
        speaker_uuid,
        limit=16,
        uuid_to_name=u2n,
        player_uuids=p_uuids,
    )
    new_turns = [t for t in recent if int(t["id"]) > int(since_id)]
    return {
        "ok": True,
        "has_updates": bool(new_turns),
        "latest_event_id": max(latest_id, synced_latest),
        "new_turns": new_turns,
    }


def _dedupe_tag_items(items: list[dict[str, Any]], max_items: int) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_norms: set[str] = set()
    for it in items:
        tid = str(it.get("tag_id") or "").strip()
        tag = str(it.get("tag") or "").strip()
        line = str(it.get("line") or "").strip()
        if not tag or not line:
            continue
        nk = normalize_name(tag)
        if (tid and tid in seen_ids) or (nk and nk in seen_norms):
            continue
        if tid:
            seen_ids.add(tid)
        if nk:
            seen_norms.add(nk)
        out.append({
            "tag_id": tid,
            "tag": tag,
            "line": line,
            "sublabel": str(it.get("sublabel") or "").strip(),
            "approach": str(it.get("approach") or "").strip(),
            "gold": int(it.get("gold") or 0),
        })
        if len(out) >= max_items:
            break
    return out


def build_tag_line(
    req_json: dict[str, Any],
    *,
    knowledge: DialogueKnowledgeStore | None = None,
    store: EntityGraphStore | None = None,
) -> dict[str, Any]:
    """Return a grammatically inflected Russian line for a pre-built catalog tag."""
    tag_id = str(req_json.get("tag_id") or "").strip()
    raw_tag = str(req_json.get("tag") or "").strip()
    cat = str(req_json.get("category") or "say").strip().lower()
    loc_raw = str(req_json.get("location") or "").split(",")[0].strip()

    if not tag_id and not raw_tag:
        return {"ok": False, "error": "missing_tag"}

    # Static UI utility buttons
    static_actions = {
        "action:how_are_you": ("Как дела?", "Как вообще у тебя дела сегодня?"),
        "action:continue": ("Продолжить", "Понимаю. И что было дальше?"),
        "action:about_you": ("О тебе", "Давно ты здесь обосновался и чем живёшь?"),
    }
    if tag_id in static_actions:
        lbl, ln = static_actions[tag_id]
        return {"ok": True, "category": "say", "tag_id": tag_id, "tag": lbl, "line": ln}

    entry: TagEntry | None = None
    loc_entry: TagEntry | None = None
    if knowledge is not None and knowledge.catalog:
        if tag_id:
            entry = knowledge.catalog.by_id.get(tag_id)
        if entry is None and raw_tag:
            entry = knowledge.catalog.lookup(raw_tag)
        if loc_raw:
            loc_entry = knowledge.catalog.lookup(loc_raw)

    if entry is not None:
        return {
            "ok": True,
            "category": cat,
            "tag_id": entry.tag_id,
            "tag": entry.label_nom,
            "line": render_tag_line(entry, cat, location_entry=loc_entry),
        }

    LOG.warning("build_tag_line requested uncataloged tag_id=%r tag=%r", tag_id, raw_tag)
    prep_phrase = make_prep_o(raw_tag)
    return {
        "ok": True,
        "category": cat,
        "tag_id": tag_id,
        "tag": raw_tag,
        "line": f"А вы не знаете что-нибудь {prep_phrase}?",
    }


def _llm_line_has_case_regression(line: str, entry: TagEntry | None) -> bool:
    """Reject LLM rewrites that paste an uninflected nominative right after о/об/про/насчёт."""
    if entry is None or not line:
        return False
    nom_low = entry.label_nom.lower()
    if entry.form_prep.lower() != nom_low:
        if re.search(rf"(?<![А-Яа-яЁё])(?:о|об|обо)\s+{re.escape(nom_low)}(?![А-Яа-яЁё])", line, flags=re.IGNORECASE):
            return True
    if entry.form_acc.lower() != nom_low:
        if re.search(rf"(?<![А-Яа-яЁё])про\s+{re.escape(nom_low)}(?![А-Яа-яЁё])", line, flags=re.IGNORECASE):
            return True
    if entry.form_gen.lower() != nom_low:
        if re.search(rf"(?<![А-Яа-яЁё])(?:насч[её]т|относительно)\s+{re.escape(nom_low)}(?![А-Яа-яЁё])", line, flags=re.IGNORECASE):
            return True
    return False


def build_dialogue_session(
    *,
    store: EntityGraphStore,
    knowledge: DialogueKnowledgeStore,
    watch_dir: str,
    upstream_url: str,
    api_key: str,
    default_model: str,
    repair_fn: Callable[[str, EntityGraphStore, QueryContext], Any],
    req_json: dict[str, Any],
) -> dict[str, Any]:
    """Build categorized Skyrim + Morrowind dialogue state from pre-built catalog + DB + graph."""
    speaker = str(req_json.get("speaker") or "Собеседник").strip()
    speaker_uuid = str(req_json.get("speaker_uuid") or req_json.get("speakerUuid") or "").strip()
    location = str(req_json.get("location") or "").strip()
    quest_context = str(req_json.get("quest_context") or req_json.get("questContext") or "Свободная сцена").strip()
    in_combat = bool(req_json.get("in_combat", req_json.get("inCombat", False)))
    try:
        player_gold = int(req_json.get("player_gold", req_json.get("playerGold", 0)) or 0)
    except Exception:
        player_gold = 0
    try:
        player_speech = int(req_json.get("player_speech", req_json.get("playerSpeech", 15)) or 15)
    except Exception:
        player_speech = 15

    catalog = knowledge.catalog
    _, latest_event_id, u2n, p_uuids, p_names = sync_from_skyrimnet_db(watch_dir, knowledge, store)
    tx_latest, transcript = fetch_speaker_transcript(
        watch_dir,
        knowledge,
        store,
        speaker,
        speaker_uuid,
        limit=16,
        uuid_to_name=u2n,
        player_uuids=p_uuids,
    )
    latest_event_id = max(latest_event_id, tx_latest)

    speaker_nodes = store.resolve_name(speaker)
    spk_node = speaker_nodes[0] if speaker_nodes else None
    speaker_id = spk_node.node_id if spk_node else ""
    if not location and spk_node and spk_node.location:
        location = spk_node.location
    raw_factions = [
        f for f in (spk_node.factions if spk_node else [])
        if f and not _RAW_FORM_FAC_RE.search(f) and ":" not in f
    ]

    factions_display: list[str] = []
    seen_fac_disp: set[str] = set()
    for rf in raw_factions:
        fe = catalog.lookup_faction(rf)
        disp = fe.label_nom if fe is not None else rf.replace("_", " ").strip()
        nd = normalize_name(disp)
        if disp and nd not in seen_fac_disp:
            seen_fac_disp.add(nd)
            factions_display.append(disp)
        if len(factions_display) >= 4:
            break

    ctx = QueryContext(
        speaker_id=speaker_id,
        location=location,
        nearby_names=(speaker,) if speaker else (),
    )

    neighbor_norms: dict[str, int] = {}
    rumor_peers: list[str] = []
    if speaker_id:
        for dst_id, edges in store.get_outgoing_neighbors(speaker_id).items():
            dst_node = store.nodes.get(dst_id)
            if not dst_node or not dst_node.is_alive:
                continue
            tier = 1 if any(e.edge_type in ("quest_participant", "relationship", "dialogue_interaction") for e in edges) else 2
            neighbor_norms[dst_node.normalized_name] = tier
            if any(e.edge_type in ("faction_peer", "scene_witness") for e in edges) and dst_node.is_unique:
                if len(rumor_peers) < 6:
                    rumor_peers.append(dst_node.name)

    exclude_all = set(p_names) | {speaker}
    raw_short_loc = location.split(",")[0].strip() if location else ""
    loc_entry = catalog.lookup(raw_short_loc) if raw_short_loc else None

    # Track TagEntries per selected tag_id for LLM locking & case checks
    selected_entries: dict[str, TagEntry] = {}

    # 1. SAY topics matched strictly from pre-built catalog against this conversation
    say_items: list[dict[str, Any]] = []
    for t in reversed(transcript[-8:]):
        for entry in catalog.match_text(t["text"], exclude_names=exclude_all, max_tags=6):
            selected_entries[entry.tag_id] = entry
            say_items.append({
                "tag_id": entry.tag_id,
                "tag": entry.label_nom,
                "line": render_tag_line(entry, "say", location_entry=loc_entry),
                "sublabel": "По разговору",
                "approach": "say",
                "gold": 0,
            })
    say_items.extend([
        {"tag_id": "action:how_are_you", "tag": "Как дела?", "line": "Как вообще у тебя дела сегодня?", "sublabel": "Дружеское", "approach": "say", "gold": 0},
        {"tag_id": "action:continue", "tag": "Продолжить", "line": "Понимаю. И что было дальше?", "sublabel": "Сказать", "approach": "say", "gold": 0},
        {"tag_id": "action:about_you", "tag": "О тебе", "line": "Давно ты здесь обосновался и чем живёшь?", "sublabel": "Дружеское", "approach": "say", "gold": 0},
    ])
    say_items = _dedupe_tag_items(say_items, 6)
    say_tag_ids = {it["tag_id"] for it in say_items if it.get("tag_id")}

    # 2. LEARN topics from known_topics JOIN tag_catalog (heard elsewhere, NOT discussed with speaker)
    learn_raw = knowledge.get_learn_candidates(speaker, exclude_names=exclude_all, limit=24)
    learn_raw.sort(
        key=lambda row: (
            neighbor_norms.get(normalize_name(row["label"]), 9),
            0 if location and normalize_name(location) in normalize_name(row["source_location"]) else 1,
            -row["heard_at"],
        )
    )
    learn_items: list[dict[str, Any]] = []
    for row in learn_raw:
        tid = row["tag_id"]
        if tid in say_tag_ids:
            continue
        entry = catalog.by_id.get(tid)
        if entry is None:
            continue
        selected_entries[entry.tag_id] = entry
        learn_items.append({
            "tag_id": entry.tag_id,
            "tag": entry.label_nom,
            "line": render_tag_line(entry, "learn", location_entry=loc_entry),
            "sublabel": "Узнать",
            "approach": "learn",
            "gold": 0,
        })
        if len(learn_items) >= 8:
            break
    learn_items = _dedupe_tag_items(learn_items, 5)

    # 3. RUMORS topics resolved strictly through tag_catalog (location + factions + connected peers)
    rumor_items: list[dict[str, Any]] = []
    if loc_entry is not None:
        selected_entries[loc_entry.tag_id] = loc_entry
        rumor_items.append({
            "tag_id": loc_entry.tag_id,
            "tag": loc_entry.label_nom,
            "line": render_tag_line(loc_entry, "rumors", location_entry=loc_entry),
            "sublabel": "Слухи",
            "approach": "rumors",
            "gold": 0,
        })
    for rf in raw_factions:
        fac_entry = catalog.lookup_faction(rf)
        if fac_entry is not None and len(rumor_items) < 4:
            selected_entries[fac_entry.tag_id] = fac_entry
            rumor_items.append({
                "tag_id": fac_entry.tag_id,
                "tag": fac_entry.label_nom,
                "line": render_tag_line(fac_entry, "rumors", location_entry=loc_entry),
                "sublabel": "Фракция",
                "approach": "rumors",
                "gold": 0,
            })
    for peer in rumor_peers[:2]:
        peer_entry = catalog.lookup(peer)
        if peer_entry is not None and peer_entry.tag_id not in selected_entries:
            selected_entries[peer_entry.tag_id] = peer_entry
            rumor_items.append({
                "tag_id": peer_entry.tag_id,
                "tag": peer_entry.label_nom,
                "line": render_tag_line(peer_entry, "rumors", location_entry=loc_entry),
                "sublabel": "Знакомые",
                "approach": "rumors",
                "gold": 0,
            })
    if not rumor_items:
        nov_entry = catalog.by_id.get("lore:novosti")
        if nov_entry is not None:
            selected_entries[nov_entry.tag_id] = nov_entry
            rumor_items.append({
                "tag_id": nov_entry.tag_id,
                "tag": nov_entry.label_nom,
                "line": render_tag_line(nov_entry, "rumors", location_entry=loc_entry),
                "sublabel": "Слухи",
                "approach": "rumors",
                "gold": 0,
            })
    rumor_items = _dedupe_tag_items(rumor_items, 5)

    # 4. WORK topics from pre-built catalog
    work_items: list[dict[str, Any]] = []
    for wid, wsub in (("lore:rabotenka", "Заказ"), ("lore:poruchenie", "Контракт")):
        we = catalog.by_id.get(wid)
        if we is not None:
            selected_entries[we.tag_id] = we
            work_items.append({
                "tag_id": we.tag_id,
                "tag": we.label_nom,
                "line": render_tag_line(we, "work", location_entry=loc_entry),
                "sublabel": wsub,
                "approach": "work",
                "gold": 0,
            })
    work_items = _dedupe_tag_items(work_items, 3)

    # 5. CONFLICT items (static fixed stances)
    gold = 50 if player_gold < 100 else 100
    conflict_active = in_combat or any(t.get("is_conflict") for t in transcript[-3:])
    conflict_items = [
        {"tag_id": "action:peaceful", "approach": "peaceful", "tag": "Мирно", "sublabel": "Уладить", "gold": 0,
         "line": "Остановись. Нам незачем ссориться — давай решим это спокойно."},
        {"tag_id": "action:bribe", "approach": "bribe", "tag": f"Подкуп ({gold})", "sublabel": f"{gold} зол.", "gold": gold,
         "line": f"Держи {gold} септимов, и закроем этот разговор прямо сейчас."},
        {"tag_id": "action:intimidate", "approach": "intimidate", "tag": "Угроза", "sublabel": "Давление", "gold": 0,
         "line": "Лучше уступи по-хорошему, пока разговор не кончился плохо."},
        {"tag_id": "action:provoke", "approach": "provoke", "tag": "Провокация", "sublabel": "Вызов", "gold": 0,
         "line": "Хватит прятаться за словами — посмотрим, на что ты годен!"},
    ]

    # Single optional LLM pass to polish spoken phrasing for LOCKED tag_ids ONLY
    source = "catalog"
    is_local_mock = upstream_url.startswith(("http://127.0.0.1:", "http://localhost:")) if upstream_url else False
    if upstream_url and (api_key or is_local_mock) and selected_entries:
        tx_block = "\n".join(
            f"{t['speaker']} ({t['sublabel']}): {t['text'][:140]}" for t in transcript[-6:]
        ) or "(разговор только начался)"

        locked_rows: list[str] = []
        all_tab_items = [(cat_k, lst) for cat_k, lst in (("say", say_items), ("learn", learn_items), ("rumors", rumor_items), ("work", work_items))]
        for cat_k, lst in all_tab_items:
            for it in lst:
                tid = it["tag_id"]
                ent = selected_entries.get(tid)
                if ent is not None:
                    locked_rows.append(
                        f"- [{cat_k}] tag_id=\"{tid}\" | ИМ.: {ent.label_nom} | о ком/чём: {ent.prep_o} | "
                        f"где: {ent.prep_v} | вин.: {ent.form_acc} | род.: {ent.form_gen}"
                    )
                elif tid.startswith("action:"):
                    locked_rows.append(f"- [{cat_k}] tag_id=\"{tid}\" | ИМ.: {it['tag']}")

        sys_prompt = (
            "Ты литературный редактор реплик игрока для RPG Skyrim (только по-русски). "
            "Все теги УЖЕ выбраны и зафиксированы. ТЕБЕ ЗАПРЕЩЕНО придумывать, добавлять, удалять или менять теги!\n"
            "Верни ТОЛЬКО JSON-объект вида:\n"
            "{\n"
            "  \"lines\": {\"<tag_id>\": {\"line\": \"живая грамотная реплика до 105 симв.\", \"tone\": \"Сказать|Дружеское|Флирт\"}},\n"
            "  \"conflict\": [{\"approach\": \"peaceful|bribe|intimidate|provoke\", \"gold\": 0, \"line\": \"реплика до 100 симв.\"}],\n"
            "  \"conflict_detected\": false\n"
            "}\n"
            "КРИТИЧЕСКИЕ ПРАВИЛА:\n"
            "1. Используй ТОЛЬКО переданные tag_id из списка.\n"
            "2. Вставляй название в нужный русский падеж (строго используй готовые формы 'о ком/чём', 'где', 'вин.', 'род.'), "
            "НИКОГДА не ставь именительный падеж после предлогов ('о замок', 'про Фура')."
        )
        user_prompt = (
            f"NPC: {speaker} | Фракции: {', '.join(factions_display) or 'нет'} | Локация: {location or 'Скайрим'}\n"
            f"Контекст: {quest_context} | В бою: {'да' if in_combat else 'нет'} | Золото: {player_gold} | Красноречие: {player_speech}\n"
            f"ЗАФИКСИРОВАННЫЕ ТЕГИ:\n" + "\n".join(locked_rows[:18]) + "\n"
            f"Последние реплики:\n{tx_block}"
        )
        payload = {
            "model": str(req_json.get("model") or default_model),
            "temperature": 0.55,
            "max_tokens": 750,
            "reasoning": {"effort": "none"},
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": sys_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        try:
            up_req = urllib.request.Request(
                upstream_url,
                data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                method="POST",
                headers=headers,
            )
            with urllib.request.urlopen(up_req, timeout=10.0) as resp:
                resp_json = json.loads(resp.read().decode("utf-8"))
            content = str(((resp_json.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
            if content.startswith("```"):
                content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.DOTALL).strip()
            parsed: dict[str, Any] | None = None
            dec = json.JSONDecoder()
            idx = content.find("{")
            while idx >= 0:
                try:
                    obj, _ = dec.raw_decode(content, idx)
                    if isinstance(obj, dict):
                        parsed = obj
                        break
                except json.JSONDecodeError:
                    pass
                idx = content.find("{", idx + 1)
            if parsed:
                def _repair_line(txt: str) -> str:
                    res = repair_fn(txt, store, ctx)
                    return (getattr(res, "text", txt) or txt).strip()

                lines_map = parsed.get("lines")
                if isinstance(lines_map, dict):
                    for cat_k, lst in (("say", say_items), ("learn", learn_items), ("rumors", rumor_items), ("work", work_items)):
                        for it in lst:
                            tid = it["tag_id"]
                            upd = lines_map.get(tid)
                            if not isinstance(upd, dict):
                                continue
                            cand_line = _repair_line(str(upd.get("line") or ""))
                            if not cand_line or len(cand_line) > 160:
                                continue
                            ent = selected_entries.get(tid)
                            if _llm_line_has_case_regression(cand_line, ent):
                                continue
                            it["line"] = cand_line
                            if cat_k == "say":
                                tone = str(upd.get("tone") or "").strip()
                                if tone in _ALLOWED_SAY_SUBLABELS:
                                    it["sublabel"] = tone

                if isinstance(parsed.get("conflict"), list) and len(parsed["conflict"]) >= 4:
                    by_ap = {
                        str(it.get("approach") or "").lower(): it
                        for it in parsed["conflict"] if isinstance(it, dict)
                    }
                    rebuilt = []
                    for fb in conflict_items:
                        ap = fb["approach"]
                        item = by_ap.get(ap)
                        if item and str(item.get("line") or "").strip():
                            g_val = fb["gold"]
                            if ap == "bribe":
                                try:
                                    g_val = max(10, int(item.get("gold") or fb["gold"]))
                                except Exception:
                                    g_val = fb["gold"]
                            rebuilt.append({
                                "tag_id": fb["tag_id"],
                                "approach": ap,
                                "tag": f"Подкуп ({g_val})" if ap == "bribe" else fb["tag"],
                                "sublabel": f"{g_val} зол." if ap == "bribe" else fb["sublabel"],
                                "gold": g_val,
                                "line": _repair_line(str(item["line"])),
                            })
                        else:
                            rebuilt.append(fb)
                    conflict_items = rebuilt

                if parsed.get("conflict_detected") is True:
                    conflict_active = True
                source = "llm"
        except Exception as exc:
            LOG.warning("Dialogue session LLM polish skipped: %s", exc)

    # Clickable Morrowind highlight terms derived 100% deterministically from catalog spans in NPC lines
    learn_tag_ids = {it["tag_id"] for it in learn_items if it.get("tag_id")}
    rumor_tag_ids = {it["tag_id"] for it in rumor_items if it.get("tag_id")}
    say_line_by_id = {it["tag_id"]: it["line"] for it in say_items if it.get("tag_id")}
    learn_line_by_id = {it["tag_id"]: it["line"] for it in learn_items if it.get("tag_id")}
    rumor_line_by_id = {it["tag_id"]: it["line"] for it in rumor_items if it.get("tag_id")}

    hl_candidates: list[dict[str, str]] = []
    seen_span_lower: set[str] = set()
    for t in reversed(transcript):
        if t.get("role") != "npc":
            continue
        for entry, exact_span in catalog.match_text_spans(t["text"], exclude_names=exclude_all, max_tags=12):
            sl = exact_span.lower()
            if not sl or sl in seen_span_lower:
                continue
            seen_span_lower.add(sl)
            if entry.tag_id in learn_tag_ids:
                hl_cat = "learn"
                hl_line = learn_line_by_id.get(entry.tag_id) or render_tag_line(entry, "learn", location_entry=loc_entry)
            elif entry.tag_id in rumor_tag_ids:
                hl_cat = "rumors"
                hl_line = rumor_line_by_id.get(entry.tag_id) or render_tag_line(entry, "rumors", location_entry=loc_entry)
            else:
                hl_cat = "say"
                hl_line = say_line_by_id.get(entry.tag_id) or render_tag_line(entry, "learn", location_entry=loc_entry)
            hl_candidates.append({
                "term": exact_span,
                "tag_id": entry.tag_id,
                "category": hl_cat,
                "label": entry.label_nom,
                "line": hl_line,
            })
            if len(hl_candidates) >= 12:
                break
        if len(hl_candidates) >= 12:
            break

    return {
        "ok": True,
        "source": source,
        "latest_event_id": latest_event_id,
        "speaker": speaker,
        "speaker_uuid": speaker_uuid,
        "location": location,
        "factions": factions_display,
        "quest_context": quest_context,
        "conflict_active": bool(conflict_active),
        "transcript": transcript,
        "categories": {
            "say": say_items,
            "learn": learn_items,
            "rumors": rumor_items,
            "work": work_items,
            "conflict": conflict_items,
        },
        "highlight_terms": hl_candidates,
    }
