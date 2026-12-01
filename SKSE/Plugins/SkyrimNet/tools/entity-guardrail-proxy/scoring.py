#!/usr/bin/env python3
"""Typed Metapath Cascade + Adamic-Adar entity candidate scoring."""

from __future__ import annotations

import math
from dataclasses import dataclass, field

from graph_store import (
    DIRECT_EDGE_TYPES,
    EntityGraphStore,
    EntityNode,
    GraphEdge,
    normalize_name,
)

EDGE_WEIGHTS: dict[str, float] = {
    "quest_participant": 10.0,
    "relationship": 7.0,
    "dialogue_interaction": 6.5,
    "scene_witness": 3.0,
    "faction_peer": 2.0,
    "same_location": 1.5,
    "heard_rumor": 0.4,
}


@dataclass
class QueryContext:
    speaker_id: str
    quest_id: str = ""
    location: str = ""
    nearby_names: tuple[str, ...] = ()
    desired_gender: str = ""  # M | F | ""
    exclude_ids: tuple[str, ...] = ()
    now_ts: float = 0.0
    limit: int = 5


@dataclass
class ScoredCandidate:
    node: EntityNode
    score: float
    tier: int  # 1 = direct 1-hop, 2 = 2-hop direct metapath, 3 = local/cold-start
    reasons: list[str] = field(default_factory=list)


def edge_weight(edge: GraphEdge, ctx: QueryContext) -> float:
    """Score a single multigraph edge with context match and Adamic-Adar group specificity."""
    base = EDGE_WEIGHTS.get(edge.edge_type, 1.0)
    specificity = 1.0 / math.log(2.0 + max(2, edge.group_size))

    context_mult = 1.0
    if ctx.quest_id and edge.quest_id and edge.quest_id.lower() == ctx.quest_id.lower():
        context_mult *= 2.0
    if ctx.location and edge.location and edge.location.lower() == ctx.location.lower():
        context_mult *= 1.35

    recency_mult = 1.0
    if ctx.now_ts > 0.0 and edge.timestamp > 0.0:
        age = max(0.0, ctx.now_ts - edge.timestamp)
        # Skyrim game_time units or unix timestamp: recent events get gentle boost
        recency_mult += 0.30 / (1.0 + age / 24.0)

    return base * specificity * context_mult * recency_mult


_ANIMAL_ENTITY_RE = (
    "puppy",
    "щенок",
    "собак",
    "пёс",
    "пес",
    "dog",
    "hound",
    "horse",
    "лошад",
    "wolf",
    "волк",
    "fox",
    "лис",
    "cow",
    "коров",
    "goat",
    "коз",
    "chicken",
    "куриц",
    "deer",
    "олен",
    "meeko",
    "мико",
    "vigilance",
    "barbas",
    "барбас",
    "skeever",
    "mudcrab",
    "spider",
)


def _is_animal_node(node: EntityNode | None) -> bool:
    if node is None:
        return False
    if node.metadata.get("is_animal") or node.metadata.get("is_child"):
        return True
    hay = " ".join([node.name, node.editor_id, *node.aliases]).lower()
    if any(tok in hay for tok in _ANIMAL_ENTITY_RE):
        # Avoid matching surnames like "Морской Волк" if humanoid actor
        if "морской волк" in hay or "wolf" in node.name.lower() and " " in node.name.strip():
            return bool(node.metadata.get("is_animal"))
        return True
    return False


def _eligible_candidate(node: EntityNode | None, ctx: QueryContext, excluded: set[str]) -> bool:
    if node is None:
        return False
    if node.node_id == ctx.speaker_id or node.node_id in excluded:
        return False
    if not node.is_alive or not node.is_unique or _is_animal_node(node):
        return False
    return True


def _apply_node_modifiers(raw_score: float, node: EntityNode, ctx: QueryContext) -> float:
    score = raw_score
    if ctx.desired_gender and node.gender == ctx.desired_gender:
        score *= 1.25
    if ctx.location and node.location and node.location.lower() == ctx.location.lower():
        score *= 1.15
    return score


def rank_candidates(store: EntityGraphStore, ctx: QueryContext) -> list[ScoredCandidate]:
    """Rank replacement NPC candidates using 3-tier Typed Metapath Cascade + Adamic-Adar."""
    excluded = set(ctx.exclude_ids)
    excluded.add(ctx.speaker_id)

    direct_scores: dict[str, float] = {}
    direct_reasons: dict[str, list[str]] = {}
    soft_scores: dict[str, float] = {}
    soft_reasons: dict[str, list[str]] = {}

    outgoing = store.get_outgoing_neighbors(ctx.speaker_id)
    for dst_id, edges in outgoing.items():
        node = store.nodes.get(dst_id)
        if not _eligible_candidate(node, ctx, excluded):
            continue
        for e in edges:
            w = edge_weight(e, ctx)
            label = f"{e.edge_type}:{e.quest_id or e.role or e.location or 'link'}(g={e.group_size})"
            if e.direct_participant or e.edge_type in DIRECT_EDGE_TYPES:
                direct_scores[dst_id] = direct_scores.get(dst_id, 0.0) + w
                direct_reasons.setdefault(dst_id, []).append(label)
            else:
                soft_scores[dst_id] = soft_scores.get(dst_id, 0.0) + w
                soft_reasons.setdefault(dst_id, []).append(label)

    # Tier 1: direct participants, relationships, and runtime dialogues beat indirect tiers
    if direct_scores:
        tier1: list[ScoredCandidate] = []
        for nid, base_s in direct_scores.items():
            node = store.nodes[nid]
            # Soft links from same node act only as mild tie-breaker if direct links already exist
            total = _apply_node_modifiers(base_s + 0.1 * soft_scores.get(nid, 0.0), node, ctx)
            tier1.append(
                ScoredCandidate(
                    node=node,
                    score=round(total, 4),
                    tier=1,
                    reasons=direct_reasons[nid][:4],
                )
            )
        tier1.sort(key=lambda c: (-c.score, c.node.node_id))
        return tier1[: ctx.limit]

    # Tier 2: bounded 2-hop metapath strictly over direct edges (never via rumors/city hubs)
    hop2_scores: dict[str, float] = {}
    hop2_reasons: dict[str, list[str]] = {}
    for mid_id, edges_1 in outgoing.items():
        best_1 = max(
            (edge_weight(e, ctx) for e in edges_1 if e.direct_participant or e.edge_type in DIRECT_EDGE_TYPES),
            default=0.0,
        )
        if best_1 <= 0.0:
            continue
        for dst_id, edges_2 in store.get_outgoing_neighbors(mid_id).items():
            node = store.nodes.get(dst_id)
            if not _eligible_candidate(node, ctx, excluded):
                continue
            for e2 in edges_2:
                if not (e2.direct_participant or e2.edge_type in DIRECT_EDGE_TYPES):
                    continue
                contrib = min(best_1, edge_weight(e2, ctx)) * 0.45
                hop2_scores[dst_id] = hop2_scores.get(dst_id, 0.0) + contrib
                mid_name = store.nodes[mid_id].name if mid_id in store.nodes else mid_id
                hop2_reasons.setdefault(dst_id, []).append(f"via:{mid_name}->{e2.quest_id or e2.edge_type}")

    if hop2_scores:
        tier2 = [
            ScoredCandidate(
                node=store.nodes[nid],
                score=round(_apply_node_modifiers(sc, store.nodes[nid], ctx), 4),
                tier=2,
                reasons=hop2_reasons[nid][:4],
            )
            for nid, sc in hop2_scores.items()
        ]
        tier2.sort(key=lambda c: (-c.score, c.node.node_id))
        return tier2[: ctx.limit]

    # Tier 3: Cold-start fallback (indirect witness/faction/location edges + nearby live NPCs)
    tier3_map: dict[str, ScoredCandidate] = {}
    for nid, sc in soft_scores.items():
        node = store.nodes[nid]
        tier3_map[nid] = ScoredCandidate(
            node=node,
            score=round(_apply_node_modifiers(sc, node, ctx), 4),
            tier=3,
            reasons=soft_reasons[nid][:4],
        )

    for raw_near in ctx.nearby_names:
        norm = normalize_name(raw_near)
        if not norm:
            continue
        for cand in store.resolve_name(norm):
            if _eligible_candidate(cand, ctx, excluded) and cand.node_id not in tier3_map:
                sc = _apply_node_modifiers(1.25, cand, ctx)
                tier3_map[cand.node_id] = ScoredCandidate(
                    node=cand,
                    score=round(sc, 4),
                    tier=3,
                    reasons=["nearby_scene_actor"],
                )

    tier3 = sorted(tier3_map.values(), key=lambda c: (-c.score, c.node.node_id))
    return tier3[: ctx.limit]
