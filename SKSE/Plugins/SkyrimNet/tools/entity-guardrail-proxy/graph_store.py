#!/usr/bin/env python3
"""In-memory Typed Property Multigraph with SQLite WAL persistence.

Supports multiple typed, weighted, timestamped edges between any pair of NPC
nodes so direct quest participation, explicit relationships, runtime dialogue,
and rumors stay cleanly separated without discarding hub nodes.
"""

from __future__ import annotations

import atexit
import json
import os
import re
import signal
import sqlite3
import threading
from dataclasses import asdict, dataclass, field
from typing import Any

DIRECT_EDGE_TYPES = frozenset({
    "quest_participant",
    "relationship",
    "dialogue_interaction",
})

ALL_EDGE_TYPES = frozenset({
    "quest_participant",
    "relationship",
    "dialogue_interaction",
    "scene_witness",
    "faction_peer",
    "same_location",
    "heard_rumor",
})

_PUNCT_RE = re.compile(r"[^\w\s-]+", re.UNICODE)
_WS_RE = re.compile(r"\s+")


def normalize_name(name: str) -> str:
    """Normalize an entity name for case-insensitive matching."""
    cleaned = _PUNCT_RE.sub(" ", (name or "").strip().lower())
    return _WS_RE.sub(" ", cleaned).strip()


def russian_name_stems(word: str) -> list[str]:
    """Generate candidate base forms from a Russian inflected proper noun."""
    w = normalize_name(word)
    if len(w) < 3:
        return [w] if w else []

    candidates = [w]
    endings_2 = ("у", "ю", "е", "а", "я", "ы", "и", "о", "ем", "ом", "ей", "ой", "ам", "ям", "ах", "ях")
    # Common singular oblique endings -> nominative transformations
    for suf in ("ой", "ей", "ому", "ему", "ого", "его", "ым", "им"):
        if w.endswith(suf) and len(w) - len(suf) >= 3:
            stem = w[: -len(suf)]
            candidates.extend([stem + "ый", stem + "ий", stem + "ая", stem + "яя", stem])

    for suf in endings_2:
        min_stem = 2 if len(suf) == 1 else 3
        if w.endswith(suf) and len(w) - len(suf) >= min_stem:
            stem = w[: -len(suf)]
            candidates.extend([stem, stem + "а", stem + "я", stem + "ь", stem + "й"])

    # Deduplicate preserving order
    seen: set[str] = set()
    out: list[str] = []
    for c in candidates:
        if c and c not in seen:
            seen.add(c)
            out.append(c)
    return out


def inflect_russian_name(nominative: str, reference_surface: str) -> str:
    """Adjust simple nominative Russian NPC name to match reference_surface ending heuristic."""
    nom = (nominative or "").strip()
    ref = (reference_surface or "").strip().lower()
    if not nom or " " in nom:
        # Multi-word names (e.g., "Эйла Охотница") decline on first token cleanly
        parts = nom.split(" ", 1)
        if len(parts) == 2 and len(parts[0]) >= 3:
            first_inf = inflect_russian_name(parts[0], ref)
            return f"{first_inf} {parts[1]}" if first_inf != parts[0] else nom
        return nom

    if len(nom) < 3 or len(ref) < 3:
        return nom

    # Determine target case from reference surface ending (dative/genitive/accusative/instrumental)
    case_kind = "nom"
    if ref.endswith(("ом", "ем", "ой", "ей")):
        case_kind = "inst"
    elif ref.endswith(("у", "ю", "е")):
        case_kind = "dat_prep"
    elif ref.endswith(("а", "я")) and not ref.endswith(("ва", "на", "да", "ла")):
        case_kind = "gen_acc"

    if case_kind == "nom":
        return nom

    if nom.endswith("а") and len(nom) >= 4:
        base = nom[:-1]
        if case_kind == "dat_prep":
            return base + ("е" if not ref.endswith(("у", "ю")) else "у")
        if case_kind == "inst":
            return base + "ой"
        return base + ("ы" if base[-1] not in "гкхжчшщ" else "и")
    if nom.endswith("я") and len(nom) >= 4:
        base = nom[:-1]
        if case_kind == "dat_prep":
            return base + ("ю" if ref.endswith("ю") else "е")
        if case_kind == "inst":
            return base + "ей"
        return base + "и"
    if nom.endswith("й") and len(nom) >= 4:
        base = nom[:-1]
        if case_kind == "dat_prep":
            return base + "ю"
        if case_kind == "inst":
            return base + "ем"
        return base + "я"
    if nom[-1].lower() not in "аеёиоуыэюяь":
        if case_kind == "dat_prep":
            return nom + ("е" if ref.endswith("е") else "у")
        if case_kind == "inst":
            return nom + "ом"
        return nom + "а"
    return nom


@dataclass
class EntityNode:
    node_id: str
    name: str
    normalized_name: str = ""
    editor_id: str = ""
    gender: str = "U"  # M | F | U
    is_unique: bool = True
    is_alive: bool = True
    location: str = ""
    factions: list[str] = field(default_factory=list)
    aliases: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.normalized_name:
            self.normalized_name = normalize_name(self.name)


@dataclass
class GraphEdge:
    edge_id: str
    src: str
    dst: str
    edge_type: str
    quest_id: str = ""
    role: str = ""
    direct_participant: bool = True
    location: str = ""
    group_size: int = 2
    timestamp: float = 0.0
    source: str = "static"
    metadata: dict[str, Any] = field(default_factory=dict)


class EntityGraphStore:
    """Fast in-memory Typed Property Multigraph backed by SQLite WAL storage."""

    _GENERIC_FIRST_TOKENS = frozenset({
        "ярл", "управитель", "стражник", "бандит", "разбойник", "торговец",
        "кузнец", "жрец", "жрица", "маг", "воин", "охотник", "рыбак", "крестьянин",
        "генерал", "легат", "капитан", "командир", "император", "король", "королева",
        "лорд", "леди", "хускарл", "декан", "опцион", "боевой", "архимаг", "глава",
        "мастер", "страж", "отец", "мать", "брат", "сестра", "старый", "белый",
        "чёрный", "черный", "тёмный", "темный", "высокий",
        "guard", "bandit", "jarl", "steward", "merchant", "priest", "mage",
        "general", "legate", "captain", "commander", "emperor", "king", "queen",
        "lord", "lady", "housecarl", "decanus", "optio", "battlemage", "archmage",
        "father", "mother", "brother", "sister",
    })

    def __init__(self, db_path: str | None = None) -> None:
        self._lock = threading.RLock()
        self.db_path = db_path
        self.nodes: dict[str, EntityNode] = {}
        # adj[src][dst] -> {edge_id: GraphEdge}
        self.adj: dict[str, dict[str, dict[str, GraphEdge]]] = {}
        self.name_index: dict[str, list[str]] = {}
        self.first_token_index: dict[str, list[str]] = {}
        self.dirty = False

    def upsert_node(self, node: EntityNode) -> None:
        with self._lock:
            existing = self.nodes.get(node.node_id)
            if existing is not None and existing.normalized_name != node.normalized_name:
                self._remove_from_name_index(existing)
            self.nodes[node.node_id] = node
            self._add_to_name_index(node)
            self.dirty = True

    def _add_to_name_index(self, node: EntityNode) -> None:
        keys = {node.normalized_name}
        for alias in node.aliases:
            norm_a = normalize_name(alias)
            if norm_a:
                keys.add(norm_a)
        for k in keys:
            if not k:
                continue
            bucket = self.name_index.setdefault(k, [])
            if node.node_id not in bucket:
                bucket.append(node.node_id)
            parts = k.split()
            if len(parts) >= 2 and len(parts[0]) >= 4 and parts[0] not in self._GENERIC_FIRST_TOKENS:
                tbucket = self.first_token_index.setdefault(parts[0], [])
                if node.node_id not in tbucket:
                    tbucket.append(node.node_id)

    def _remove_from_name_index(self, node: EntityNode) -> None:
        keys = {node.normalized_name} | {normalize_name(a) for a in node.aliases}
        for k in keys:
            bucket = self.name_index.get(k)
            if bucket and node.node_id in bucket:
                bucket.remove(node.node_id)
                if not bucket:
                    self.name_index.pop(k, None)
            parts = k.split()
            if parts:
                tbucket = self.first_token_index.get(parts[0])
                if tbucket and node.node_id in tbucket:
                    tbucket.remove(node.node_id)
                    if not tbucket:
                        self.first_token_index.pop(parts[0], None)

    def add_edge(self, edge: GraphEdge) -> None:
        if edge.src == edge.dst:
            return
        with self._lock:
            by_dst = self.adj.setdefault(edge.src, {})
            by_id = by_dst.setdefault(edge.dst, {})
            by_id[edge.edge_id] = edge
            self.dirty = True

    def add_bidirectional_edge(
        self,
        *,
        edge_prefix: str,
        node_a: str,
        node_b: str,
        edge_type: str,
        quest_id: str = "",
        role_a: str = "",
        role_b: str = "",
        direct_participant: bool = True,
        location: str = "",
        group_size: int = 2,
        timestamp: float = 0.0,
        source: str = "static",
        metadata: dict[str, Any] | None = None,
    ) -> None:
        if node_a == node_b:
            return
        meta = dict(metadata or {})
        self.add_edge(
            GraphEdge(
                edge_id=f"{edge_prefix}:{node_a}->{node_b}",
                src=node_a,
                dst=node_b,
                edge_type=edge_type,
                quest_id=quest_id,
                role=role_b or role_a,
                direct_participant=direct_participant,
                location=location,
                group_size=group_size,
                timestamp=timestamp,
                source=source,
                metadata=meta,
            )
        )
        self.add_edge(
            GraphEdge(
                edge_id=f"{edge_prefix}:{node_b}->{node_a}",
                src=node_b,
                dst=node_a,
                edge_type=edge_type,
                quest_id=quest_id,
                role=role_a or role_b,
                direct_participant=direct_participant,
                location=location,
                group_size=group_size,
                timestamp=timestamp,
                source=source,
                metadata=meta,
            )
        )

    def get_edges_between(self, src: str, dst: str) -> list[GraphEdge]:
        with self._lock:
            return list(self.adj.get(src, {}).get(dst, {}).values())

    def get_outgoing_neighbors(self, src: str) -> dict[str, list[GraphEdge]]:
        with self._lock:
            return {dst: list(edges.values()) for dst, edges in self.adj.get(src, {}).items()}

    def resolve_name(self, name: str, prefer_unique: bool = True) -> list[EntityNode]:
        """Resolve an entity name or Russian oblique inflection to matching EntityNodes."""
        norm = normalize_name(name)
        if not norm:
            return []
        with self._lock:
            ids = self.name_index.get(norm)
            if not ids:
                # Try Russian stem variants for single-word names or full-phrase stem
                for stem in russian_name_stems(norm):
                    ids = self.name_index.get(stem)
                    if ids:
                        break
                # Handle two-word names where first word declined (e.g., "Эйлу Охотницу")
                if not ids and " " in norm:
                    parts = norm.split()
                    first_stems = russian_name_stems(parts[0])
                    last_stems = russian_name_stems(parts[-1])
                    for fs in first_stems:
                        for ls in last_stems:
                            cand_key = " ".join([fs] + parts[1:-1] + [ls]) if len(parts) > 2 else f"{fs} {ls}"
                            ids = self.name_index.get(cand_key)
                            if ids:
                                break
                        if ids:
                            break
                # Single-token fallback against unique NPC first names (e.g., "Балгруфу" -> "Балгруф Старший")
                if not ids and " " not in norm:
                    for stem in russian_name_stems(norm):
                        ids = self.first_token_index.get(stem)
                        if ids:
                            break
            if not ids:
                return []
            nodes = [self.nodes[nid] for nid in ids if nid in self.nodes]
            if prefer_unique:
                nodes.sort(key=lambda n: (not n.is_alive, not n.is_unique, n.node_id))
            return nodes

    def stats(self) -> dict[str, Any]:
        with self._lock:
            edge_counts: dict[str, int] = {}
            total_edges = 0
            for dst_map in self.adj.values():
                for edges in dst_map.values():
                    for e in edges.values():
                        total_edges += 1
                        edge_counts[e.edge_type] = edge_counts.get(e.edge_type, 0) + 1
            return {
                "nodes": len(self.nodes),
                "edges": total_edges,
                "edge_types": edge_counts,
            }

    def save_sqlite(self, db_path: str | None = None) -> str:
        path = db_path or self.db_path
        if not path:
            raise ValueError("db_path is required to save SQLite backup")
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with self._lock:
            con = sqlite3.connect(path, timeout=30.0)
            try:
                con.execute("PRAGMA journal_mode=WAL;")
                con.execute("PRAGMA synchronous=NORMAL;")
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

                con.executemany(
                    """
                    INSERT INTO nodes(
                        node_id, name, normalized_name, editor_id, gender,
                        is_unique, is_alive, location, factions_json, aliases_json, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(node_id) DO UPDATE SET
                        name=excluded.name,
                        normalized_name=excluded.normalized_name,
                        editor_id=excluded.editor_id,
                        gender=excluded.gender,
                        is_unique=excluded.is_unique,
                        is_alive=excluded.is_alive,
                        location=excluded.location,
                        factions_json=excluded.factions_json,
                        aliases_json=excluded.aliases_json,
                        metadata_json=excluded.metadata_json
                    """,
                    [
                        (
                            n.node_id,
                            n.name,
                            n.normalized_name,
                            n.editor_id,
                            n.gender,
                            1 if n.is_unique else 0,
                            1 if n.is_alive else 0,
                            n.location,
                            json.dumps(n.factions, ensure_ascii=False),
                            json.dumps(n.aliases, ensure_ascii=False),
                            json.dumps(n.metadata, ensure_ascii=False),
                        )
                        for n in self.nodes.values()
                    ],
                )

                edge_rows = []
                for dst_map in self.adj.values():
                    for by_id in dst_map.values():
                        for e in by_id.values():
                            edge_rows.append(
                                (
                                    e.edge_id,
                                    e.src,
                                    e.dst,
                                    e.edge_type,
                                    e.quest_id,
                                    e.role,
                                    1 if e.direct_participant else 0,
                                    e.location,
                                    e.group_size,
                                    e.timestamp,
                                    e.source,
                                    json.dumps(e.metadata, ensure_ascii=False),
                                )
                            )

                con.executemany(
                    """
                    INSERT INTO edges(
                        edge_id, src, dst, edge_type, quest_id, role,
                        direct_participant, location, group_size, timestamp, source, metadata_json
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(edge_id) DO UPDATE SET
                        edge_type=excluded.edge_type,
                        quest_id=excluded.quest_id,
                        role=excluded.role,
                        direct_participant=excluded.direct_participant,
                        location=excluded.location,
                        group_size=excluded.group_size,
                        timestamp=excluded.timestamp,
                        source=excluded.source,
                        metadata_json=excluded.metadata_json
                    """,
                    edge_rows,
                )
                con.commit()
                self.dirty = False
            finally:
                con.close()
        return path

    @classmethod
    def load_sqlite(cls, db_path: str) -> "EntityGraphStore":
        store = cls(db_path=db_path)
        if not os.path.isfile(db_path):
            return store
        con = sqlite3.connect(db_path, timeout=30.0)
        try:
            tables = {
                row[0]
                for row in con.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                ).fetchall()
            }
            if "nodes" not in tables or "edges" not in tables:
                return store
            for row in con.execute(
                "SELECT node_id, name, normalized_name, editor_id, gender, is_unique, is_alive, "
                "location, factions_json, aliases_json, metadata_json FROM nodes"
            ):
                node = EntityNode(
                    node_id=row[0],
                    name=row[1],
                    normalized_name=row[2],
                    editor_id=row[3] or "",
                    gender=row[4] or "U",
                    is_unique=bool(row[5]),
                    is_alive=bool(row[6]),
                    location=row[7] or "",
                    factions=json.loads(row[8] or "[]"),
                    aliases=json.loads(row[9] or "[]"),
                    metadata=json.loads(row[10] or "{}"),
                )
                store.nodes[node.node_id] = node
                store._add_to_name_index(node)

            for row in con.execute(
                "SELECT edge_id, src, dst, edge_type, quest_id, role, direct_participant, "
                "location, group_size, timestamp, source, metadata_json FROM edges"
            ):
                edge = GraphEdge(
                    edge_id=row[0],
                    src=row[1],
                    dst=row[2],
                    edge_type=row[3],
                    quest_id=row[4] or "",
                    role=row[5] or "",
                    direct_participant=bool(row[6]),
                    location=row[7] or "",
                    group_size=int(row[8] or 2),
                    timestamp=float(row[9] or 0.0),
                    source=row[10] or "sqlite",
                    metadata=json.loads(row[11] or "{}"),
                )
                store.adj.setdefault(edge.src, {}).setdefault(edge.dst, {})[edge.edge_id] = edge
            store.dirty = False
        finally:
            con.close()
        return store

    def install_shutdown_flush(self) -> None:
        """Register atexit hook to flush dirty in-memory state to SQLite cleanly."""
        if not self.db_path:
            return

        def _flush() -> None:
            try:
                if self.dirty and self.db_path:
                    self.save_sqlite(self.db_path)
            except Exception:
                pass

        atexit.register(_flush)

        def _handle_signal(signum: int, _frame: Any) -> None:
            _flush()
            raise SystemExit(0)

        for sig_name in ("SIGINT", "SIGTERM"):
            sig = getattr(signal, sig_name, None)
            if sig is not None:
                try:
                    signal.signal(sig, _handle_signal)
                except ValueError:
                    pass
