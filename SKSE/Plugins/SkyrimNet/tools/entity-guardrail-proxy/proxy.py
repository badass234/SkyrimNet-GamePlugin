#!/usr/bin/env python3
"""Stateless Pre-TTS Entity Guardrail Proxy for SkyrimNet.

Sits between SkyrimNet.dll and OpenRouter/OpenAI chat/completions, buffers
complete responses (both JSON and SSE streams), validates quest/dialogue NPC
references against the in-memory Typed Property Multigraph, and atomically
replaces hallucinated entities with top-weighted real connected NPCs BEFORE
audio reaches TTS.
"""

from __future__ import annotations

import argparse
import glob
import json
import logging
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

import dialogue_engine
import graph_indexer
import omnisight_cache
from dialogue_engine import DialogueKnowledgeStore
from graph_store import (
    EntityGraphStore,
    EntityNode,
    GraphEdge,
    inflect_russian_name,
    normalize_name,
)
from scoring import QueryContext, ScoredCandidate, _is_animal_node, rank_candidates

LOG = logging.getLogger("entity_guardrail_proxy")

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 9002
DEFAULT_UPSTREAM = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_TIMEOUT_S = 35.0
DEFAULT_WATCH_INTERVAL_S = 30.0
DEFAULT_CHOICES_MODEL = "google/gemini-2.5-flash"

_PROXY_ROUTE_RE = re.compile(r"^/proxy/(?P<name>[A-Za-z0-9_-]+)(?:/v1)?/chat/completions$")

_ACTION_RE = re.compile(
    r"(?P<prefix>\bACTION\s*:\s*(?P<name>DQ_OfferDynamicQuest|DQ_TriggerTwist)\s+PARAMS\s*:\s*)(?P<json>\{[^\r\n]+\})",
    flags=re.IGNORECASE,
)

# Explicit Russian quest/referral phrases followed by optional title + capitalized proper name
_REFERRAL_RE = re.compile(
    r"\b(?i:иди|сходи|ступи|отправляйся|поговори|потолкуй|загляни|обратись|передай|доложи|отнеси|найди|разыщи|спроси|проверь|навести)"
    r"(?:\s+(?i:к|у|с|со|до|для|от|о))?\s+"
    r"(?:(?i:стюард[ауеом]?|управител[яюеём]+|ярл[ауеом]?|генерал[ауеом]?|маг[ауеом]?|капитан[ауеом]?|легат[ауеом]?|архимаг[ауеом]?)\s+)?"
    r"([А-ЯЁ][а-яё]{2,20})\b"
)

_ANIMAL_NEARBY_RE = re.compile(
    r"\b(?:собак|щен[ое]к|щенк|п[её]с|псина|лошад|кон[ьия]|волк|лис|коров|коз|куриц|олен|звер|животн|puppy|dog|hound|horse|wolf|fox|cow|goat|chicken|animal|creature)\b",
    flags=re.IGNORECASE,
)

_NON_NPC_STOPWORDS = frozenset({
    "нему", "ней", "ним", "них", "мне", "мной", "тебе", "тобой", "нам", "вами",
    "себе", "собой", "этом", "этому", "тому", "кого", "кому", "кем",
    "таверне", "таверну", "городу", "город", "форт", "форту", "дворцу", "дворец",
    "храм", "храму", "рынок", "рынку", "страже", "стражи", "ярлу", "ярла", "управителю",
    "север", "юг", "восток", "запад", "домой", "наружу", "обратно", "прямо",
})

# Generic creatures, enemy groups, roles, animals, children, locations, and objects that must NEVER
# be "repaired" into random townsperson NPCs or the player's name.
_NON_PERSON_TARGET_RE = re.compile(
    r"\b(?:"
    # Russian creatures / animals / enemies / roles / children
    r"скивер|крыс|злокрыс|волк|медвед|паук|корус|тролл|драугр|скелет|нежит|"
    r"призрак|дух|тен[иьейя]|вампир|гаргуль|гонч|оборотен|оборотн|вервольф|"
    r"великан|мамонт|саблезуб|грязекраб|хоркер|вороже|спригган|атронах|дракон|"
    r"фалмер|двемер|центурион|сфер|баллист|пепельн|рьеклинг|луркер|искател|"
    r"некромант|колдун|бандит|разбойник|марод[её]р|грабител|вор|изго|талмор|"
    r"культист|на[её]мник|стражник|страж|солдат|патрул|твар|чудовищ|монстр|звер|"
    r"п[её]с|собак|щен[ое]к|щенк|кошк|кот|лошад|кон[ьия]|куриц|коров|коз|олен|лис|зайц|кролик|свин|поросен|"
    r"ярл|хускарл|управител|кузнец|трактирщи[кц]|хозяйк|хозяин|бармен|официант|служан|слуг|"
    r"алхимик|торгов|охотник|гонец|нищ|реб[её]нок|мальчик|девочк|"
    # Russian locations / objects
    r"подвал|погреб|варниц|пещер|шахт|руин|форт|лагер|башн|гробниц|курган|"
    r"логово|гнезд|склеп|каземат|сундук|сейф|ящик|двер|ворота|замок|ключ|"
    r"товар|груз|припас|зель|оруж|брон|кольц|амулет|книг|письм|записк|"
    # English creatures / animals / roles / locations / objects
    r"skeever|rat|wolf|wolves|bear|spider|chaurus|troll|draugr|skeleton|undead|"
    r"ghost|vampire|werewolf|giant|mammoth|sabrecat|mudcrab|horker|hagraven|"
    r"spriggan|atronach|dragon|falmer|dwemer|centurion|necromancer|bandit|"
    r"marauder|thief|forsworn|thalmor|cultist|mercenary|guard|soldier|patrol|"
    r"puppy|dog|hound|horse|cat|fox|innkeeper|bartender|steward|blacksmith|merchant|"
    r"alchemist|hunter|courier|beggar|child|"
    r"monster|beast|creature|basement|cellar|cave|mine|ruins|fort|camp|tower|"
    r"tomb|barrow|lair|nest|crypt|chest|safe|crate|door|gate|lock|key|"
    r"goods|cargo|supplies|potion|weapon|armor|ring|amulet|book|letter|note"
    r")",
    flags=re.IGNORECASE,
)


_GENERIC_QUEST_TITLE_RE = re.compile(
    r"^(?:dynamic\s+contract(?:\s*\d+)?|неожиданное\s+дело|новое\s+(?:дело|задание|поручение)|"
    r"работа(?:\s+для\s+ловких\s+рук)?|мелкое\s+поручение|поручение|контракт|задание|дело)$",
    flags=re.IGNORECASE,
)

_TITLE_TRAILING_PREPS = frozenset({"в", "во", "на", "о", "об", "обо", "и", "а", "но", "с", "со", "к", "ко", "из", "для", "от", "у", "по", "под", "над", "при", "за"})


def _sanitize_dynamic_quest_title(title: str, objective: str = "", summary: str = "") -> str:
    """Replace empty/generic dynamic quest titles with a concise Russian subject derived from objective/summary."""
    cleaned = (title or "").strip().strip("«»\"' ")
    if cleaned and not _GENERIC_QUEST_TITLE_RE.fullmatch(cleaned):
        return cleaned

    source = (objective or "").strip() or (summary or "").strip()
    if not source:
        return "Поручение"

    source = re.sub(
        r"^(?:выслушать\s+предложение\s+[^,.;:]+?\s+и\s+взяться\s+за\s+|"
        r"выслушать\s+предложение\s+[^,.;:]+?\s+и\s+|"
        r"взяться\s+за\s+|нужно\s+|необходимо\s+|следует\s+)",
        "",
        source,
        flags=re.IGNORECASE,
    ).strip()
    if not source or _GENERIC_QUEST_TITLE_RE.fullmatch(source.rstrip(".!?,;:")):
        alt = (summary or "").strip()
        if alt:
            source = alt

    first_clause = re.split(r"[.!?\n;]+", source, maxsplit=1)[0].strip("«»\"' ,:-")
    words = [w.strip(",.:;!?«»\"'()") for w in first_clause.split()]
    words = [w for w in words if w]
    if not words:
        return "Поручение"

    chosen = words[:5]
    while len(chosen) > 2 and chosen[-1].lower() in _TITLE_TRAILING_PREPS:
        chosen.pop()
    candidate = " ".join(chosen).strip(" ,.:;-")
    if len(candidate) > 48:
        while len(chosen) > 2 and len(" ".join(chosen)) > 48:
            chosen.pop()
        while len(chosen) > 2 and chosen[-1].lower() in _TITLE_TRAILING_PREPS:
            chosen.pop()
        candidate = " ".join(chosen).strip(" ,.:;-")
    if not candidate:
        return "Поручение"
    return candidate[0].upper() + candidate[1:]


def _is_non_npc_quest_target(name: str) -> bool:
    """Return True if name describes a creature, location, object, or generic pronoun."""
    val = (name or "").strip()
    if not val:
        return True
    if val.lower() in _NON_NPC_STOPWORDS:
        return True
    return bool(_NON_PERSON_TARGET_RE.search(val))


def _normalize_embedded_action_newlines(text: str) -> str:
    """Ensure any inline ACTION: directive after spoken text starts on its own newline."""
    if not text:
        return text
    return re.sub(r"(?<=\S)[ \t]+(?=(?:ACTION|Action)\s*:\s*[A-Za-z_])", "\n", text)


def _is_self_loop(url: str, listen_host: str = DEFAULT_HOST, listen_port: int = DEFAULT_PORT) -> bool:
    """Return True if url targets this proxy's own loopback host and port."""
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    if not host:
        return False
    port = parsed.port or (443 if parsed.scheme == "https" else 80)
    own = (listen_host or "").lower()
    is_loopback = host in ("127.0.0.1", "localhost", "::1") or (own and host == own) or (own == "0.0.0.0" and host in ("127.0.0.1", "localhost"))
    return is_loopback and port == int(listen_port)


def parse_route_specs(specs: list[str]) -> dict[str, str]:
    """Parse --route name=url specifications into a validated {name: url} mapping."""
    routes: dict[str, str] = {}
    for spec in specs:
        if "=" not in spec:
            raise ValueError(f"Invalid --route spec (expected name=url): {spec!r}")
        name, url = spec.split("=", 1)
        name = name.strip()
        url = url.strip()
        if not name or not re.fullmatch(r"[A-Za-z0-9_-]+", name):
            raise ValueError(f"Invalid route name: {name!r}")
        if not url.startswith(("http://", "https://")):
            raise ValueError(f"Invalid route URL for {name!r}: {url!r}")
        routes[name] = url
    return routes


def load_openrouter_yaml_settings(
    yaml_path: str,
    *,
    listen_host: str = DEFAULT_HOST,
    listen_port: int = DEFAULT_PORT,
) -> tuple[str, str]:
    """Read (api_key, upstream_endpoint) from local OpenRouter.yaml without logging secrets."""
    with open(yaml_path, "r", encoding="utf-8") as fh:
        content = fh.read()
    key_m = re.search(
        r'^\s*api_key\s*:\s*["\']?([^"\'\r\n#]+)["\']?\s*(?:#.*)?$',
        content,
        flags=re.MULTILINE,
    )
    ep_m = re.search(
        r'^\s*endpoint\s*:\s*["\']?([^"\'\r\n#]+)["\']?\s*(?:#.*)?$',
        content,
        flags=re.MULTILINE,
    )
    api_key = key_m.group(1).strip() if key_m else ""
    endpoint = ep_m.group(1).strip() if ep_m else DEFAULT_UPSTREAM
    if _is_self_loop(endpoint, listen_host, listen_port) or "/proxy/" in endpoint:
        endpoint = DEFAULT_UPSTREAM
    return api_key, endpoint


def infer_gender_from_name(name: str) -> str:
    """Heuristically guess Russian grammatical gender from a first name."""
    token = (name or "").strip().split()[0].lower() if (name or "").strip() else ""
    if not token:
        return ""
    if token.endswith(("а", "я", "е", "у", "ю", "ой", "ей")):
        # Note: masculine diminutives ending in -а/-я (Вася, Никита, Ваня) look feminine by form;
        # treating -ва/-та/-ня/-ся carefully leaves "U" when ambiguous.
        if token.endswith(("ся", "ня", "та")):
            return ""
        return "F"
    if token.endswith(("ом", "ем", "ой", "ый", "ий")) or token[-1] not in "аеёиоуыэюяь":
        return "M"
    return ""


def extract_prompt_context(messages: list[dict[str, Any]], store: EntityGraphStore) -> QueryContext:
    """Extract speaker_id, current location, active quest_id, and live nearby NPCs from chat messages."""
    full_text = "\n".join(
        m.get("content", "") if isinstance(m.get("content"), str) else json.dumps(m.get("content", ""), ensure_ascii=False)
        for m in messages
    )

    speaker_name = ""
    for pat in (
        r"Ты\s+(?:—|-)?\s*([А-ЯЁA-Z][^,\n(:]+?)\s*(?:\(|,)",
        r"You\s+are\s+([A-Z][^,\n(:]+?)\s*(?:\(|,)",
        r"(?:^|\n)\s*(?:Имя|Персонаж|Говорящий|Name|Speaker)\s*:\s*([А-ЯЁA-Z][^\n(:]{1,60})",
        r"##\s*Профиль\s+(?:персонажа\s+)?([А-ЯЁA-Z][^\n(:]{1,60})",
    ):
        m = re.search(pat, full_text)
        if m:
            cand_spk = re.sub(r"[\s:—\-]+$", "", m.group(1)).strip()
            if cand_spk and not _ANIMAL_NEARBY_RE.search(cand_spk):
                speaker_name = cand_spk
                break

    speaker_id = ""
    if speaker_name:
        resolved = store.resolve_name(speaker_name)
        if resolved:
            speaker_id = resolved[0].node_id

    player_name = ""
    player_m = re.search(
        r"(?:^|\n)\s*-\s*([^\n(]+?)\s*\([^)]*\)\s*(?:—|--|-)\s*(?:ПЕРСОНАЖ ИГРОКА|PLAYER CHARACTER)",
        full_text,
        flags=re.IGNORECASE,
    )
    if player_m:
        player_name = player_m.group(1).strip()
    player_norm = normalize_name(player_name) if player_name else ""
    speaker_norm = normalize_name(speaker_name) if speaker_name else ""

    location = ""
    loc_m = re.search(r"(?:Location|Локация|Местоположение)\s*:\s*([^\n,|]+)", full_text, flags=re.IGNORECASE)
    if loc_m:
        location = loc_m.group(1).strip()

    quest_id = ""
    q_m = re.search(r"(?:Active Quest|Quest|Задание)\s*[:(]\s*([A-Za-z0-9_]+)", full_text)
    if q_m:
        quest_id = q_m.group(1).strip()

    nearby_names: list[str] = []
    seen_near: set[str] = set()

    def _add_nearby(raw_name: str) -> None:
        cleaned = re.sub(r"\s*\([^)]*\).*$", "", raw_name).strip()
        if not cleaned or len(cleaned) < 2:
            return
        cnorm = normalize_name(cleaned)
        if not cnorm or cnorm in seen_near:
            return
        if player_norm and cnorm == player_norm:
            return
        if speaker_norm and cnorm == speaker_norm:
            return
        seen_near.add(cnorm)
        nearby_names.append(cleaned)

    near_m = re.search(r"(?:Nearby Actors|Персонажи рядом|Персонажи поблизости)\s*:\s*([^\n]+)", full_text, flags=re.IGNORECASE)
    if near_m:
        for chunk in re.split(r"[,;]", near_m.group(1)):
            if re.search(r"(?:ПЕРСОНАЖ ИГРОКА|PLAYER CHARACTER|\[МЁРТВ\]|\[DEAD\])", chunk, flags=re.IGNORECASE):
                continue
            if _ANIMAL_NEARBY_RE.search(chunk):
                continue
            _add_nearby(chunk)

    for sec_m in re.finditer(
        r"##\s*(?:Персонажи поблизости|Персонажи рядом|Nearby Actors)\s*\n((?:[ \t]*-[^\n]+\n?)+)",
        full_text,
        flags=re.IGNORECASE,
    ):
        for raw_line in sec_m.group(1).splitlines():
            if re.search(r"(?:ПЕРСОНАЖ ИГРОКА|PLAYER CHARACTER|\[МЁРТВ\]|\[DEAD\])", raw_line, flags=re.IGNORECASE):
                continue
            if _ANIMAL_NEARBY_RE.search(raw_line):
                continue
            body = re.sub(r"^\s*-\s*", "", raw_line).strip()
            body = re.sub(r"^(?:\[[^\]]*\]\s*)+", "", body).strip()
            _add_nearby(body)

    exclude_ids: list[str] = []
    for eid in (
        ([speaker_id] if speaker_id else [])
        + ["player", "00000007", "00000014", "skyrim.esm:000007", "skyrim.esm:000014"]
    ):
        if eid and eid not in exclude_ids:
            exclude_ids.append(eid)
    for nid, node in store.nodes.items():
        if nid.endswith((":000007", ":000014", ":00000007", ":00000014")) or (node.editor_id or "").lower() in ("player", "playerref"):
            if nid not in exclude_ids:
                exclude_ids.append(nid)
    if player_name:
        for pnode in store.resolve_name(player_name):
            if pnode.node_id not in exclude_ids:
                exclude_ids.append(pnode.node_id)

    return QueryContext(
        speaker_id=speaker_id,
        quest_id=quest_id,
        location=location,
        nearby_names=tuple(nearby_names),
        exclude_ids=tuple(exclude_ids),
    )


def _is_valid_entity(name: str, store: EntityGraphStore, ctx: QueryContext) -> bool:
    if not name or not name.strip():
        return False
    norm = normalize_name(name)
    if not norm:
        return False
    for near in ctx.nearby_names:
        if normalize_name(near) == norm:
            return True
    matches = store.resolve_name(name)
    return any(m.is_alive for m in matches)


def _replace_surface_forms(text: str, bad_name: str, good_name: str) -> str:
    """Replace exact and inflected surface forms of bad_name in text with inflected good_name."""
    raw_tok = bad_name.strip().split()[0]
    root = raw_tok[:-1] if len(raw_tok) >= 4 and raw_tok[-1].lower() in "аяеуоыиюьй" else raw_tok
    pattern = re.compile(rf"\b({re.escape(root)}[а-яё]*)\b", flags=re.IGNORECASE)

    def _sub(match: re.Match[str]) -> str:
        surface = match.group(1)
        return inflect_russian_name(good_name, surface)

    replaced = pattern.sub(_sub, text)
    if bad_name in replaced:
        replaced = replaced.replace(bad_name, good_name)
    return replaced


@dataclass
class RepairResult:
    text: str
    repaired: bool = False
    substitutions: list[dict[str, Any]] = field(default_factory=list)


def _pick_replacement(
    store: EntityGraphStore,
    ctx: QueryContext,
    hallucinated_name: str,
) -> ScoredCandidate | None:
    desired_gender = infer_gender_from_name(hallucinated_name)
    base_excluded = list(ctx.exclude_ids)
    for pid in ("player", "00000007", "00000014", "skyrim.esm:000007", "skyrim.esm:000014"):
        if pid not in base_excluded:
            base_excluded.append(pid)
    q_ctx = QueryContext(
        speaker_id=ctx.speaker_id,
        quest_id=ctx.quest_id,
        location=ctx.location,
        nearby_names=ctx.nearby_names,
        desired_gender=desired_gender,
        exclude_ids=tuple(base_excluded),
        now_ts=ctx.now_ts,
        limit=5,
    )
    ranked = rank_candidates(store, q_ctx)
    if ranked:
        return ranked[0]

    # Fallback if speaker_id was unknown: pick live nearby entity or first unique alive node in graph
    excluded_set = set(base_excluded)
    if ctx.speaker_id:
        excluded_set.add(ctx.speaker_id)
    for near in ctx.nearby_names:
        matches = store.resolve_name(near)
        for node in matches:
            if node.is_alive and node.is_unique and not _is_animal_node(node) and node.node_id not in excluded_set:
                return ScoredCandidate(node=node, score=1.0, tier=3, reasons=["nearby_fallback"])
    return None


_BANISHED_COURT_PATTERNS: list[tuple[re.Pattern[str], str, str]] = [
    (
        re.compile(r"\bФ[ао]лк([ауе]|ом)?\s+(?:Огнебород[ауе]?|Файрберд[ауе]?|Огненн[а-яё]+\s+[а-яё]+)\b", re.IGNORECASE),
        "Ингвар Белый Порог",
        "falk_firebeard",
    ),
    (
        re.compile(r"\bЭлисиф(?:\s+Прекрасн[а-яё]+)?\b", re.IGNORECASE),
        "Халльдис Ясеневый Лук",
        "elisif",
    ),
    (
        re.compile(r"\bСибилл[аыеу]?[й]?\s+Стентор\b", re.IGNORECASE),
        "Лизетт Бомон",
        "sybille_stentor",
    ),
]


def _repair_banished_court_officials(text: str, substitutions: list[dict[str, Any]]) -> str:
    """Replace references to vanished 4E 201 Solitude court figures with 4E 211 rulers/steward."""
    if not text:
        return text
    out_lines: list[str] = []
    for ln in text.splitlines(keepends=True):
        if ln.lstrip().upper().startswith("ACTION:"):
            out_lines.append(ln)
            continue
        cur = ln
        for pat, rep_nom, tag in _BANISHED_COURT_PATTERNS:
            def _sub_court(m: re.Match[str], _rep: str = rep_nom, _tag: str = tag) -> str:
                surf = m.group(0).split()[-1] if " " in m.group(0) else m.group(0)
                first = _rep.split()[0]
                rest = " ".join(_rep.split()[1:])
                inf = inflect_russian_name(first, m.group(0).split()[0])
                res = f"{inf} {rest}".strip() if rest else inf
                substitutions.append({"hallucinated": m.group(0), "replacement": res, "tier": 0, "reasons": [_tag]})
                return res
            cur = pat.sub(_sub_court, cur)
        out_lines.append(cur)
    return "".join(out_lines)


_NON_SPEAKING_NARRATOR_MARKERS = (
    "РЕЖИМ ОБЩЕНИЯ ПЕРСОНАЖА: РАССКАЗЧИК_ДЛЯ_НЕГОВОРЯЩЕГО",
    "РЕЖИМ ОТВЕТА: РАССКАЗЧИК",
    "RASSKAZCHIK_DLYA_NEGOVORYASHCHEGO",
)

_NON_SPEAKING_SILENT_MARKERS = (
    "РЕЖИМ ОБЩЕНИЯ ПЕРСОНАЖА: БЕЗ_ГОЛОСА_ТОЛЬКО_СУБТИТРЫ",
    "РЕЖИМ ОТВЕТА: ТОЛЬКО НЕВЕРБАЛЬНЫЕ СУБТИТРЫ БЕЗ ГОЛОСА И ЗВЁЗДОЧЕК",
    "BEZ_GOLOSA_TOLKO_SUBTITRY",
)

_NON_SPEAKING_PROMPT_MARKERS = _NON_SPEAKING_NARRATOR_MARKERS + _NON_SPEAKING_SILENT_MARKERS

_HIGGS_AUDIO_TAG_RE = re.compile(r"^(?:emotion|prosody|style|sfx)-[a-z0-9_]+$", flags=re.IGNORECASE)

_ACTION_SELECTOR_MARKERS = (
    "ACTION: NONE",
    '{"ACTION": "NONE"}',
    "КАТЕГОРИИ VS ДЕЙСТВИЯ",
    "ВЫБИРАЕШЬ ОДНО НАИБОЛЕЕ ПОДХОДЯЩЕЕ ДЕЙСТВИЕ",
    "ВЫБИРАЕШЬ ЕДИНСТВЕННОЕ НАИБОЛЕЕ ПОДХОДЯЩЕЕ ИГРОВОЕ ДЕЙСТВИЕ",
    "ОТВЕТЬ ТОЛЬКО JSON-ОБЪЕКТОМ",
    "IMPORTANCE_SCORE",
    "СФОРМИРУЙ ВОСПОМИНАНИЕ",
    "НАПИШИ ДНЕВНИКОВУЮ ЗАПИСЬ",
)


def _flatten_message_text(msg: dict[str, Any]) -> str:
    content = msg.get("content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return json.dumps(content, ensure_ascii=False)


def _is_action_only_line(stripped: str) -> bool:
    up = stripped.upper()
    return up.startswith("ACTION:") or up.startswith('{"ACTION"')


def _detect_non_speaking_mode(messages: list[dict[str, Any]] | str | None) -> str:
    """Detect whether the current dialogue generation prompt targets a non-speaking actor ('narrator', 'silent', or '')."""
    if not messages:
        return ""
    if isinstance(messages, str):
        haystack = messages
    else:
        haystack = "\n".join(_flatten_message_text(m) for m in messages if isinstance(m, dict))
    upper = haystack.upper()
    if any(act_marker in upper for act_marker in _ACTION_SELECTOR_MARKERS):
        return ""
    if any(marker in upper for marker in _NON_SPEAKING_NARRATOR_MARKERS):
        return "narrator"
    if any(marker in upper for marker in _NON_SPEAKING_SILENT_MARKERS):
        return "silent"
    return ""


_COORDINATOR_MARKER = "Ты — координатор поручений и фактов мира SkyLive"


def _is_quest_coordinator_request(messages: list[dict[str, Any]] | None) -> bool:
    """Return True when the prompt comes from the SkyLive async quest coordinator."""
    if not messages:
        return False
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        if _COORDINATOR_MARKER in _flatten_message_text(msg):
            return True
    return False


def _normalize_coordinator_json(text: str) -> str:
    """Strip markdown fences / chatter around the coordinator JSON and compact it for SkyrimNet's 750-char callback."""
    raw = (text or "").strip()
    if not raw:
        return raw
    if raw.startswith("```"):
        raw = re.sub(r"^```[a-zA-Z0-9_-]*\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw).strip()
    start = raw.find("{")
    end = raw.rfind("}")
    candidate = raw[start : end + 1] if (start >= 0 and end >= start) else raw
    try:
        parsed = json.loads(candidate)
    except Exception:
        return raw
    if isinstance(parsed, dict):
        return json.dumps(parsed, ensure_ascii=False, separators=(",", ":"))
    return raw


_DYN_REG_LOCK = threading.Lock()


_DEFAULT_WORLD_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "SkyLive", "world")
)
_DEFAULT_DATA_DIR = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "..", "..", "SkyLive", "data")
)
_WORLD_SHARD_FILES = (
    "npcs.json",
    "locs.json",
    "factions.json",
    "quests.json",
    "items.json",
    "dynamic.json",
)
_CANON_ID_RE = re.compile(
    r"\b(?:npc|loc|fact|quest|item|virtual|generic|dyn):[A-Za-z0-9_.\-]+(?::[A-Za-z0-9_.\-]+)?\b"
)
_BRACKETED_CANON_ID_RE = re.compile(
    r"\s*[\(\[]\s*(?:npc|loc|fact|quest|item|virtual|generic|dyn):[A-Za-z0-9_.\-]+(?::[A-Za-z0-9_.\-]+)?\s*[\)\]]"
)
_REF_TAG_RE = re.compile(r"<ref\b[^>]*>(.*?)</ref>", flags=re.IGNORECASE | re.DOTALL)
_NPC_SELF_TAG_RE = re.compile(r"<npc\b([^>]*?)/>", flags=re.IGNORECASE | re.DOTALL)
_QUEST_SELF_TAG_RE = re.compile(r"<quest\b([^>]*?)/>", flags=re.IGNORECASE | re.DOTALL)
_STRAY_OBJ_TAG_RE = re.compile(r"</?(?:ref|npc|quest|loc|fact|item)\b[^>]*>", flags=re.IGNORECASE)
_ATTR_RE = re.compile(r'([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')


def _parse_xml_attrs(attr_str: str) -> dict[str, str]:
    attrs: dict[str, str] = {}
    for m in _ATTR_RE.finditer(attr_str or ""):
        attrs[m.group(1).lower()] = (m.group(2) if m.group(2) is not None else m.group(3) or "").strip()
    return attrs


class WorldObjectsCache:
    """Thread-safe mtime-cached index of SkyLive/world/*.json canonical objects."""

    def __init__(self, world_dir: str | None = None, reload_interval_s: float = 2.0) -> None:
        self.world_dir = os.path.abspath(world_dir) if world_dir else _DEFAULT_WORLD_DIR
        self.reload_interval_s = max(0.1, float(reload_interval_s))
        self._lock = threading.Lock()
        self._loaded_once = False
        self._last_check = 0.0
        self._last_sig: tuple[tuple[str, int, int], ...] = ()
        self._objects: dict[str, dict[str, Any]] = {}
        self._lower_to_id: dict[str, str] = {}
        self._name_to_ids: dict[str, list[str]] = {}

    def _compute_sig(self) -> tuple[tuple[str, int, int], ...]:
        sig: list[tuple[str, int, int]] = []
        for fname in _WORLD_SHARD_FILES:
            fpath = os.path.join(self.world_dir, fname)
            try:
                st = os.stat(fpath)
                sig.append((fname, int(st.st_mtime_ns), int(st.st_size)))
            except OSError:
                sig.append((fname, 0, 0))
        return tuple(sig)

    def _load_if_needed(self, force: bool = False) -> None:
        now = time.monotonic()
        with self._lock:
            if not force and self._loaded_once and (now - self._last_check) < self.reload_interval_s:
                return
            self._last_check = now
            sig = self._compute_sig()
            if not force and self._loaded_once and sig == self._last_sig:
                return

            objects: dict[str, dict[str, Any]] = {}
            lower_to_id: dict[str, str] = {}
            name_to_ids: dict[str, list[str]] = {}

            for fname in _WORLD_SHARD_FILES:
                fpath = os.path.join(self.world_dir, fname)
                if not os.path.isfile(fpath):
                    continue
                try:
                    with open(fpath, "r", encoding="utf-8") as fh:
                        raw = json.load(fh)
                except Exception as exc:
                    LOG.warning("Failed reading world shard %s: %s", fpath, exc)
                    continue
                if not isinstance(raw, dict):
                    continue
                for key_id, rec in raw.items():
                    if not isinstance(rec, dict):
                        continue
                    oid = str(rec.get("id") or key_id or "").strip()
                    if not oid:
                        continue
                    objects[oid] = rec
                    lower_to_id[oid.lower()] = oid

            for oid, rec in objects.items():
                for nfield in ("name", "name_en"):
                    norm = normalize_name(str(rec.get(nfield) or ""))
                    if norm:
                        bucket = name_to_ids.setdefault(norm, [])
                        if oid not in bucket:
                            bucket.append(oid)

            self._objects = objects
            self._lower_to_id = lower_to_id
            self._name_to_ids = name_to_ids
            self._last_sig = sig
            self._loaded_once = True

    def invalidate(self) -> None:
        with self._lock:
            self._last_check = 0.0
            self._last_sig = ()

    def resolve_canonical_id(self, obj_id: str) -> str:
        raw = (obj_id or "").strip()
        if not raw:
            return ""
        self._load_if_needed()
        with self._lock:
            if raw in self._objects:
                return raw
            return self._lower_to_id.get(raw.lower(), "")

    def resolve_id(self, obj_id: str) -> dict[str, Any] | None:
        raw = (obj_id or "").strip()
        if not raw:
            return None
        self._load_if_needed()
        with self._lock:
            if raw in self._objects:
                return self._objects[raw]
            canon = self._lower_to_id.get(raw.lower())
            return self._objects.get(canon) if canon else None

    def display_name(self, obj_id: str) -> str:
        rec = self.resolve_id(obj_id)
        if not rec:
            return ""
        return str(rec.get("name") or rec.get("name_en") or "").strip()

    def resolve_active_npc(self, obj_id: str, max_hops: int = 4) -> tuple[str, dict[str, Any]] | None:
        raw = (obj_id or "").strip()
        if not raw:
            return None
        self._load_if_needed()
        with self._lock:
            cur_id = raw if raw in self._objects else self._lower_to_id.get(raw.lower(), "")
            if not cur_id:
                return None
            visited: set[str] = set()
            for _ in range(max(1, max_hops) + 1):
                if cur_id in visited:
                    return None
                visited.add(cur_id)
                rec = self._objects.get(cur_id)
                if not rec:
                    return None
                status = str(rec.get("status") or "").strip().lower()
                if status not in ("past", "dead"):
                    return cur_id, rec
                rep_raw = str(rec.get("replaced_by_id") or "").strip()
                if not rep_raw:
                    return None
                nxt_id = rep_raw if rep_raw in self._objects else self._lower_to_id.get(rep_raw.lower(), "")
                if not nxt_id:
                    return None
                cur_id = nxt_id
            return None

    def resolve_npc_by_name(self, name: str) -> list[tuple[str, dict[str, Any]]]:
        norm = normalize_name(name)
        if not norm:
            return []
        self._load_if_needed()
        with self._lock:
            out: list[tuple[str, dict[str, Any]]] = []
            for oid in self._name_to_ids.get(norm, ()):
                if oid.startswith(("npc:", "virtual:")):
                    rec = self._objects.get(oid)
                    if rec is not None:
                        out.append((oid, rec))
            return out


_DEFAULT_WORLD_CACHE = WorldObjectsCache()


def sanitize_spoken_object_ids(
    text: str,
    world_cache: WorldObjectsCache | None = None,
) -> tuple[str, list[dict[str, Any]]]:
    """Strip/unwrap leaked XML object tags and canonical IDs from non-ACTION dialogue text before TTS."""
    if not text:
        return text, []
    wc = world_cache if world_cache is not None else _DEFAULT_WORLD_CACHE
    events: list[dict[str, Any]] = []
    out_lines: list[str] = []

    for raw_ln in text.splitlines(keepends=True):
        if raw_ln.lstrip().upper().startswith("ACTION:"):
            out_lines.append(raw_ln)
            continue

        ln = raw_ln
        eol = ""
        if ln.endswith("\r\n"):
            ln, eol = ln[:-2], "\r\n"
        elif ln.endswith(("\n", "\r")):
            ln, eol = ln[:-1], ln[-1]

        orig_body = ln
        if "<" in ln or ":" in ln:
            def _unwrap_ref(m: re.Match[str]) -> str:
                inner = (m.group(1) or "").strip()
                if _CANON_ID_RE.fullmatch(inner):
                    return wc.display_name(inner)
                return inner

            def _unwrap_npc(m: re.Match[str]) -> str:
                attrs = _parse_xml_attrs(m.group(1))
                disp = attrs.get("name") or ""
                if not disp and attrs.get("id"):
                    disp = wc.display_name(attrs["id"])
                return disp

            def _unwrap_quest(m: re.Match[str]) -> str:
                attrs = _parse_xml_attrs(m.group(1))
                disp = attrs.get("title") or attrs.get("name") or ""
                if not disp and attrs.get("id"):
                    disp = wc.display_name(attrs["id"])
                return disp

            ln = _REF_TAG_RE.sub(_unwrap_ref, ln)
            ln = _NPC_SELF_TAG_RE.sub(_unwrap_npc, ln)
            ln = _QUEST_SELF_TAG_RE.sub(_unwrap_quest, ln)
            ln = _STRAY_OBJ_TAG_RE.sub("", ln)
            ln = _BRACKETED_CANON_ID_RE.sub("", ln)

            if _CANON_ID_RE.search(ln):
                def _replace_bare_id(m: re.Match[str]) -> str:
                    cid = m.group(0)
                    disp = wc.display_name(cid)
                    if not disp:
                        return ""
                    before = ln[: m.start()].rstrip()
                    norm_disp = normalize_name(disp)
                    if before and norm_disp:
                        tail_tokens = normalize_name(before).split()[-len(norm_disp.split()) :]
                        if " ".join(tail_tokens) == norm_disp:
                            return ""
                    return disp

                ln = _CANON_ID_RE.sub(_replace_bare_id, ln)

            ln = re.sub(r"[ \t]{2,}", " ", ln)
            ln = re.sub(r"[ \t]+([,.;:!?])", r"\1", ln)
            ln = ln.strip() if ln.strip() else ""

        if ln != orig_body:
            events.append({"spoken_id_sanitized": True, "before": orig_body, "after": ln})
        out_lines.append(ln + eol)

    return "".join(out_lines), events


def _canon_npc_id(raw_id: str) -> str:
    s = (raw_id or "").strip()
    if not s:
        return ""
    if s.startswith(("npc:", "virtual:", "generic:")):
        return s
    if ":" not in s:
        return f"npc:skylive:{s}"
    plugin, hx = s.split(":", 1)
    plug = plugin.strip().lower()
    if plug in ("skylive_sandbox.esp", "skylive_sandbox", "skylivesandbox"):
        plug = "skylivesandbox.esp"
    hx_clean = re.sub(r"[^0-9A-Fa-f]", "", hx.replace("0x", "").replace("0X", ""))
    if not hx_clean:
        return f"npc:{plug}:{hx.strip()}"
    return f"npc:{plug}:0x{int(hx_clean, 16) & 0x00FFFFFF:06X}"


def _make_cases_dict(name: str) -> dict[str, str]:
    return {c: name for c in ("nom", "gen", "dat", "acc", "ins", "pre")}


def _upsert_dynamic_quest_entity(
    speaker_id: str,
    target_id: str,
    params: dict[str, Any],
    location: str,
    *,
    loc_id: str = "",
    world_cache: WorldObjectsCache | None = None,
    reg_path: str | None = None,
    world_dynamic_path: str | None = None,
) -> None:
    """Atomically register runtime DQ_OfferDynamicQuest/DQ_TriggerTwist in dynamic_entities.json and SkyLive/world/dynamic.json."""
    try:
        wc = world_cache if world_cache is not None else _DEFAULT_WORLD_CACHE
        eff_world_dyn = world_dynamic_path or os.path.join(wc.world_dir, "dynamic.json")
        if reg_path:
            eff_reg_path = reg_path
        elif wc.world_dir != _DEFAULT_WORLD_DIR:
            eff_reg_path = os.path.join(os.path.dirname(wc.world_dir), "data", "dynamic_entities.json")
        else:
            eff_reg_path = os.path.join(_DEFAULT_DATA_DIR, "dynamic_entities.json")

        reg_parent_ok = os.path.isdir(os.path.dirname(eff_reg_path))
        dyn_parent_ok = os.path.isdir(os.path.dirname(eff_world_dyn))
        if not reg_parent_ok and not dyn_parent_ok:
            return

        title = str(params.get("title") or "DynamicContract").strip()
        slug_raw = re.sub(r"[^a-z0-9]+", "_", title.lower()).strip("_")[:36]
        if not slug_raw:
            slug_raw = str(abs(hash((speaker_id, target_id, title))) % 1000000)
        ts_int = int(time.time())
        dyn_id = f"dyn:quest:dq_{slug_raw}_{ts_int % 100000}"
        giver = _canon_npc_id(speaker_id)
        target = _canon_npc_id(target_id)
        eff_loc_id = (loc_id or str(params.get("loc_id") or "")).strip()
        participants = [x for x in (giver, target) if x]

        raw_items = params.get("reward_items") if isinstance(params.get("reward_items"), list) else params.get("items")
        reward_item_ids: list[str] = []
        dyn_item_entries: list[dict[str, Any]] = []
        if isinstance(raw_items, list):
            for idx, item in enumerate(raw_items):
                if isinstance(item, str):
                    iid = item.strip()
                    if iid:
                        reward_item_ids.append(iid)
                        if iid.startswith("dyn:item:"):
                            dyn_item_entries.append({
                                "id": iid,
                                "name": iid,
                                "cases": _make_cases_dict(iid),
                                "status": "active",
                                "quest_id": dyn_id,
                            })
                elif isinstance(item, dict):
                    iname = str(item.get("name") or item.get("title_ru") or item.get("title") or "").strip()
                    iid = str(item.get("id") or "").strip()
                    if not iid and iname:
                        islug = re.sub(r"[^a-z0-9]+", "_", iname.lower()).strip("_")[:24] or str(abs(hash((dyn_id, idx, iname))) % 1000000)
                        iid = f"dyn:item:dq_{islug}_{ts_int % 100000}"
                    if iid:
                        reward_item_ids.append(iid)
                        if iid.startswith("dyn:item:"):
                            disp_item = iname or iid
                            dyn_item_entries.append({
                                "id": iid,
                                "name": disp_item,
                                "cases": _make_cases_dict(disp_item),
                                "status": "active",
                                "quest_id": dyn_id,
                            })

        entry = {
            "id": dyn_id,
            "title_ru": title,
            "quest_type": str(params.get("quest_type") or "DynamicContract"),
            "status": "Offered",
            "giver_npc": giver or None,
            "target_npc": target or None,
            "target_loc": eff_loc_id or None,
            "issuer_loc": None,
            "participant_npcs": participants,
            "reward_gold": int(params.get("reward_gold") or 0),
            "reward_items": reward_item_ids,
            "source": "guardrail_runtime",
            "updated_at": f"unix:{ts_int}",
        }
        with _DYN_REG_LOCK:
            if reg_parent_ok:
                if os.path.isfile(eff_reg_path):
                    with open(eff_reg_path, encoding="utf-8") as f:
                        data = json.load(f)
                else:
                    data = {"version": 1, "updated_at": "", "quests": [], "items": []}
                quests = [q for q in data.get("quests", []) if not (q.get("title_ru") == title and q.get("giver_npc") == (giver or None))]
                quests.append(entry)
                if dyn_item_entries:
                    existing_items = [it for it in data.get("items", []) if it.get("id") not in {d["id"] for d in dyn_item_entries}]
                    for dit in dyn_item_entries:
                        existing_items.append({
                            "id": dit["id"],
                            "name_ru": dit["name"],
                            "quest_id": dyn_id,
                            "source": "guardrail_runtime",
                        })
                    data["items"] = existing_items
                data["quests"] = quests
                data["updated_at"] = entry["updated_at"]
                tmp_path = eff_reg_path + ".tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                os.replace(tmp_path, eff_reg_path)

            if dyn_parent_ok:
                dyn_shard: dict[str, Any] = {}
                if os.path.isfile(eff_world_dyn):
                    try:
                        with open(eff_world_dyn, encoding="utf-8") as f:
                            loaded = json.load(f)
                        if isinstance(loaded, dict):
                            dyn_shard = loaded
                    except Exception:
                        dyn_shard = {}
                dyn_obj: dict[str, Any] = {
                    "id": dyn_id,
                    "name": title,
                    "cases": _make_cases_dict(title),
                    "quest_type": entry["quest_type"],
                    "status": entry["status"],
                    "reward_gold": entry["reward_gold"],
                    "item_ids": list(reward_item_ids),
                }
                if giver:
                    dyn_obj["giver_id"] = giver
                if target:
                    dyn_obj["target_npc_id"] = target
                if eff_loc_id:
                    dyn_obj["target_loc_id"] = eff_loc_id
                dyn_shard[dyn_id] = dyn_obj
                for dit in dyn_item_entries:
                    dyn_shard[dit["id"]] = dit
                tmp_dyn = eff_world_dyn + ".tmp"
                with open(tmp_dyn, "w", encoding="utf-8") as f:
                    json.dump(dyn_shard, f, ensure_ascii=False, separators=(",", ":"))
                os.replace(tmp_dyn, eff_world_dyn)
                wc.invalidate()
    except Exception:
        LOG.debug("Failed to upsert dynamic_entities.json / world/dynamic.json", exc_info=True)


def _is_non_speaking_prompt(messages: list[dict[str, Any]] | str | None) -> bool:
    """Detect whether the current dialogue generation prompt targets a non-speaking actor."""
    return bool(_detect_non_speaking_mode(messages))


def _clean_narrator_bracket(match: re.Match[str]) -> str:
    """Unwrap Cyrillic descriptive brackets while preserving valid TTS audio tags and removing stray system tags."""
    inner = match.group(1).strip()
    if not inner:
        return " "
    if re.search(r"[А-Яа-яЁё]", inner):
        return f" {inner} "
    if "_" in inner and not _HIGGS_AUDIO_TAG_RE.fullmatch(inner):
        return " "
    return match.group(0)


def _sanitize_non_speaking_text(text: str, *, narrator_mode: bool = False) -> str:
    """Format non-speaking actor output: ensure *...* narrator wrapping in narrator_mode or strip asterisks in silent mode."""
    if not text:
        return text
    lines = text.splitlines()
    non_empty = [ln.strip() for ln in lines if ln.strip()]
    if non_empty and all(_is_action_only_line(ln) for ln in non_empty):
        return text
    out_lines: list[str] = []
    for raw_ln in lines:
        stripped = raw_ln.strip()
        if not stripped:
            continue
        if _is_action_only_line(stripped):
            out_lines.append(stripped)
            continue
        if narrator_mode:
            ln = re.sub(r"\{[^\}\n]{1,60}\}", " ", raw_ln)
            ln = re.sub(r"\[([^\]\n]{1,60})\]", _clean_narrator_bracket, ln)
            ln = ln.replace("*", "")
            ln = re.sub(r'^\s*["«]+(.+?)["»]+\s*$', r"\1", ln)
            ln = re.sub(r"[ \t]{2,}", " ", ln).strip()
            if ln:
                out_lines.append(f"*{ln}*")
        else:
            ln = re.sub(r"\[[^\]\n]{1,60}\]|\{[^\}\n]{1,60}\}", " ", raw_ln)
            ln = re.sub(r"\*+([^*\n]+?)\*+", r"\1", ln)
            ln = ln.replace("*", "")
            ln = re.sub(r'^\s*["«](.+?)["»]\s*$', r"\1", ln)
            ln = re.sub(r"[ \t]{2,}", " ", ln).strip()
            if ln:
                out_lines.append(ln)
    fallback = "*...*" if narrator_mode else "..."
    if not out_lines:
        return fallback
    has_dialogue = any(not _is_action_only_line(ln) for ln in out_lines)
    if not has_dialogue:
        out_lines.insert(0, fallback)
    return "\n".join(out_lines)


def validate_and_repair_response(
    text: str,
    store: EntityGraphStore,
    ctx: QueryContext,
    messages: list[dict[str, Any]] | str | None = None,
    world_cache: WorldObjectsCache | None = None,
) -> RepairResult:
    """Verify quest actions and explicit NPC referrals; repair hallucinations via multigraph & WorldObjectsCache."""
    if not text:
        return RepairResult(text=text)

    wc = world_cache if world_cache is not None else _DEFAULT_WORLD_CACHE
    updated = _normalize_embedded_action_newlines(text)
    substitutions: list[dict[str, Any]] = []
    local_repairs: dict[str, str] = {}

    def get_or_pick_replacement(bad_name: str) -> tuple[str, ScoredCandidate | None]:
        key = normalize_name(bad_name)
        if key in local_repairs:
            return local_repairs[key], None
        cand = _pick_replacement(store, ctx, bad_name)
        if cand is None:
            return "", None
        local_repairs[key] = cand.node.name
        substitutions.append(
            {
                "hallucinated": bad_name,
                "replacement": cand.node.name,
                "node_id": cand.node.node_id,
                "tier": cand.tier,
                "score": cand.score,
                "reasons": cand.reasons,
            }
        )
        return cand.node.name, cand

    def _record_past_redirect(old_names: list[str], eff_id: str, eff_name: str, reason: str) -> None:
        for old_n in old_names:
            old_clean = (old_n or "").strip()
            if not old_clean:
                continue
            k = normalize_name(old_clean)
            if not k or k == normalize_name(eff_name):
                continue
            local_repairs[k] = eff_name
            if not any(normalize_name(str(s.get("hallucinated") or "")) == k for s in substitutions):
                substitutions.append(
                    {
                        "hallucinated": old_clean,
                        "replacement": eff_name,
                        "node_id": eff_id,
                        "tier": 0,
                        "score": 1.0,
                        "reasons": [reason],
                    }
                )

    def _rewrite_action_surfaces(params_dict: dict[str, Any], old_names: list[str], rep_name: str) -> None:
        for old_n in old_names:
            old_clean = (old_n or "").strip()
            if not old_clean or normalize_name(old_clean) == normalize_name(rep_name):
                continue
            for txt_key in ("objective", "summary"):
                if isinstance(params_dict.get(txt_key), str) and params_dict[txt_key]:
                    params_dict[txt_key] = _replace_surface_forms(params_dict[txt_key], old_clean, rep_name)

    def _record_edge_and_dyn(eff_id: str, params_dict: dict[str, Any], raw_loc_id: str) -> None:
        if ctx.speaker_id:
            edge_target = eff_id
            if eff_id not in store.nodes and ":" in eff_id:
                parts = eff_id.split(":", 2)
                if len(parts) == 3:
                    candidate_nid = f"{parts[1]}:{parts[2].replace('0x', '').replace('0X', '').upper().zfill(6)[-6:]}"
                    if candidate_nid in store.nodes:
                        edge_target = candidate_nid
            if ctx.speaker_id in store.nodes and edge_target in store.nodes:
                store.add_bidirectional_edge(
                    edge_prefix=f"dq:{int(time.time())}",
                    node_a=ctx.speaker_id,
                    node_b=edge_target,
                    edge_type="quest_participant",
                    quest_id=str(params_dict.get("title") or "DynamicContract"),
                    role_a="quest_giver",
                    role_b="target",
                    direct_participant=True,
                    location=ctx.location,
                    group_size=2,
                    timestamp=time.time(),
                    source="guardrail_runtime",
                )
        _upsert_dynamic_quest_entity(
            ctx.speaker_id or "",
            eff_id,
            params_dict,
            ctx.location,
            loc_id=raw_loc_id,
            world_cache=wc,
        )

    # 1. Inspect DQ_OfferDynamicQuest / DQ_TriggerTwist action parameters first
    def _repair_action(match: re.Match[str]) -> str:
        prefix = match.group("prefix")
        act_name = match.group("name")
        raw_json = match.group("json")
        try:
            params = json.loads(raw_json)
        except Exception:
            return match.group(0)

        changed = False
        if act_name.lower() == "dq_offerdynamicquest":
            clean_title = _sanitize_dynamic_quest_title(
                str(params.get("title") or ""),
                str(params.get("objective") or ""),
                str(params.get("summary") or ""),
            )
            if clean_title and clean_title != str(params.get("title") or "").strip():
                params["title"] = clean_title
                changed = True

        is_twist = act_name.lower() == "dq_triggertwist"
        target_field = "alt_target_name" if is_twist else "target_name"
        target_id_field = "alt_target_id" if is_twist else "target_id"
        target_val = str(params.get(target_field) or "").strip()
        raw_tid = str(params.get(target_id_field) or "").strip()
        raw_loc_id = str(params.get("loc_id") or "").strip()

        if raw_tid:
            canon_tid = wc.resolve_canonical_id(raw_tid) or raw_tid
            orig_obj = wc.resolve_id(raw_tid)
            active_res = wc.resolve_active_npc(raw_tid)
            if orig_obj is not None and active_res is not None:
                eff_id, eff_obj = active_res
                eff_name = str(eff_obj.get("name") or eff_obj.get("name_en") or target_val).strip()
                if eff_id != canon_tid:
                    orig_full_name = str(orig_obj.get("name") or orig_obj.get("name_en") or "").strip()
                    old_surfaces = [s for s in (target_val, orig_full_name) if s]
                    params[target_id_field] = eff_id
                    if eff_name:
                        params[target_field] = eff_name
                    _rewrite_action_surfaces(params, old_surfaces, eff_name)
                    _record_past_redirect(old_surfaces, eff_id, eff_name, "past_id_redirect")
                    changed = True
                else:
                    if params.get(target_id_field) != eff_id:
                        params[target_id_field] = eff_id
                        changed = True
                    if eff_name and target_val != eff_name:
                        params[target_field] = eff_name
                        changed = True
                _record_edge_and_dyn(eff_id, params, raw_loc_id)
                return (prefix + json.dumps(params, ensure_ascii=False)) if changed else match.group(0)

            rep_seed = target_val or str((orig_obj or {}).get("name") or raw_tid)
            rep_name, rep_cand = get_or_pick_replacement(rep_seed)
            if not rep_name:
                return (prefix + json.dumps(params, ensure_ascii=False)) if changed else match.group(0)
            rep_canon_id = _canon_npc_id(rep_cand.node.node_id) if rep_cand is not None else raw_tid
            params[target_field] = rep_name
            params[target_id_field] = rep_canon_id
            old_surfaces = [s for s in (target_val, str((orig_obj or {}).get("name") or "")) if s]
            _rewrite_action_surfaces(params, old_surfaces, rep_name)
            _record_edge_and_dyn(rep_canon_id, params, raw_loc_id)
            return prefix + json.dumps(params, ensure_ascii=False)

        if not target_val or _is_non_npc_quest_target(target_val):
            return (prefix + json.dumps(params, ensure_ascii=False)) if changed else match.group(0)

        name_matches = wc.resolve_npc_by_name(target_val)
        active_matches = [
            (oid, rec)
            for oid, rec in name_matches
            if str(rec.get("status") or "").strip().lower() not in ("past", "dead")
        ]
        if name_matches and not active_matches:
            for oid, orig_rec in name_matches:
                active_res = wc.resolve_active_npc(oid)
                if active_res is not None:
                    eff_id, eff_obj = active_res
                    eff_name = str(eff_obj.get("name") or eff_obj.get("name_en") or "").strip()
                    if eff_name:
                        orig_full_name = str(orig_rec.get("name") or orig_rec.get("name_en") or "").strip()
                        old_surfaces = [s for s in (target_val, orig_full_name) if s]
                        params[target_field] = eff_name
                        params[target_id_field] = eff_id
                        _rewrite_action_surfaces(params, old_surfaces, eff_name)
                        _record_past_redirect(old_surfaces, eff_id, eff_name, "past_name_redirect")
                        _record_edge_and_dyn(eff_id, params, raw_loc_id)
                        return prefix + json.dumps(params, ensure_ascii=False)

        if _is_valid_entity(target_val, store, ctx) or active_matches:
            matched = store.resolve_name(target_val)
            resolved_id = ""
            if len(active_matches) == 1:
                resolved_id = active_matches[0][0]
            elif active_matches:
                resolved_id = active_matches[0][0]
            elif matched:
                resolved_id = _canon_npc_id(matched[0].node_id)
            if resolved_id and not params.get(target_id_field):
                params[target_id_field] = resolved_id
                changed = True
            if resolved_id or (ctx.speaker_id and matched):
                _record_edge_and_dyn(resolved_id or _canon_npc_id(matched[0].node_id), params, raw_loc_id)
            return (prefix + json.dumps(params, ensure_ascii=False)) if changed else match.group(0)

        rep_name, rep_cand = get_or_pick_replacement(target_val)
        if not rep_name:
            return (prefix + json.dumps(params, ensure_ascii=False)) if changed else match.group(0)

        rep_canon_id = _canon_npc_id(rep_cand.node.node_id) if rep_cand is not None else ""
        if rep_canon_id:
            params[target_id_field] = rep_canon_id
        params[target_field] = rep_name
        _rewrite_action_surfaces(params, [target_val], rep_name)
        if rep_canon_id or (ctx.speaker_id and rep_cand is not None):
            _record_edge_and_dyn(rep_canon_id or rep_cand.node.node_id, params, raw_loc_id)
        return prefix + json.dumps(params, ensure_ascii=False)

    updated = _ACTION_RE.sub(_repair_action, updated)

    # Apply dialogue-body replacements for any action target that was repaired
    for bad_key, rep_name in list(local_repairs.items()):
        # Split off ACTION lines so JSON doesn't get double-mutated
        lines = updated.splitlines(keepends=True)
        new_lines = []
        for ln in lines:
            if ln.lstrip().upper().startswith("ACTION:"):
                new_lines.append(ln)
            else:
                orig_bad = next(
                    (s["hallucinated"] for s in substitutions if normalize_name(s["hallucinated"]) == bad_key),
                    bad_key,
                )
                new_lines.append(_replace_surface_forms(ln, orig_bad, rep_name))
        updated = "".join(new_lines)

    # 2. Check explicit quest-referral phrases in spoken dialogue lines
    spoken_lines = []
    for ln in updated.splitlines(keepends=True):
        if ln.lstrip().upper().startswith("ACTION:"):
            spoken_lines.append(ln)
            continue
        for m in list(_REFERRAL_RE.finditer(ln)):
            surf = m.group(1)
            if surf.lower() in _NON_NPC_STOPWORDS or _is_non_npc_quest_target(surf):
                continue
            if _is_valid_entity(surf, store, ctx):
                continue
            rep_name, _ = get_or_pick_replacement(surf)
            if rep_name:
                ln = _replace_surface_forms(ln, surf, rep_name)
        spoken_lines.append(ln)
    updated = "".join(spoken_lines)
    updated = _repair_banished_court_officials(updated, substitutions)
    updated, id_san_events = sanitize_spoken_object_ids(updated, world_cache=wc)
    if id_san_events:
        substitutions.extend(id_san_events)

    ns_mode = _detect_non_speaking_mode(messages)
    if not ns_mode and getattr(ctx, "non_speaking", False):
        ns_mode = "silent"
    if ns_mode:
        sanitized = _sanitize_non_speaking_text(updated, narrator_mode=(ns_mode == "narrator"))
        if sanitized != updated:
            substitutions.append({"non_speaking_sanitized": True, "mode": ns_mode})
            updated = sanitized

    return RepairResult(text=updated, repaired=bool(substitutions), substitutions=substitutions)


class GuardrailConfig:
    def __init__(
        self,
        *,
        store: EntityGraphStore,
        upstream_url: str = DEFAULT_UPSTREAM,
        routes: dict[str, str] | None = None,
        api_key: str = "",
        timeout_s: float = DEFAULT_TIMEOUT_S,
        autosave_every: int = 25,
        listen_host: str = DEFAULT_HOST,
        listen_port: int = DEFAULT_PORT,
        watch_dir: str = "",
        knowledge_store: DialogueKnowledgeStore | None = None,
        omnisight_cache_path: str | None = omnisight_cache.DEFAULT_CACHE_PATH,
        world_dir: str | None = None,
    ) -> None:
        if _is_self_loop(upstream_url, listen_host, listen_port):
            raise ValueError(f"Refusing self-loop default upstream URL: {upstream_url}")
        validated_routes: dict[str, str] = {}
        for name, url in (routes or {}).items():
            if _is_self_loop(url, listen_host, listen_port):
                raise ValueError(f"Refusing self-loop upstream route {name!r}: {url}")
            validated_routes[name] = url

        self.store = store
        self.upstream_url = upstream_url
        self.routes = validated_routes
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.autosave_every = max(1, autosave_every)
        self.watch_dir = watch_dir
        self.omnisight = omnisight_cache.OmniSightManagerProxy(
            openrouter_url=validated_routes.get("openrouter") or upstream_url,
            api_key=api_key,
            cache_path=omnisight_cache_path,
        )
        eff_world_dir = world_dir
        if not eff_world_dir and store.db_path:
            cand_world = os.path.abspath(
                os.path.join(os.path.dirname(os.path.abspath(store.db_path)), "..", "..", "..", "SkyLive", "world")
            )
            if os.path.isdir(cand_world):
                eff_world_dir = cand_world
        self.world_cache = WorldObjectsCache(world_dir=eff_world_dir)
        if knowledge_store is not None:
            self.knowledge = knowledge_store
        else:
            default_kdb = (
                os.path.join(os.path.dirname(os.path.abspath(store.db_path)), "dialogue_knowledge.db")
                if store.db_path
                else ":memory:"
            )
            self.knowledge = DialogueKnowledgeStore(default_kdb)
        self._requests_since_save = 0
        self._ckpt_lock = threading.Lock()
        self._reload_lock = threading.Lock()
        self._last_reload_check = 0.0
        self._last_db_mtime = _effective_db_mtime(store.db_path) if store.db_path else 0.0

    def resolve_upstream(self, path: str) -> tuple[str | None, str]:
        """Resolve an incoming request path to (upstream_url, route_name)."""
        if path == "/v1/chat/completions":
            return self.upstream_url, "default"
        match = _PROXY_ROUTE_RE.match(path)
        if match:
            route_name = match.group("name")
            return self.routes.get(route_name), route_name
        return None, ""

    def maybe_checkpoint(self) -> None:
        # Read-only DB consumer: bridge owns SQLite writes to prevent stale in-memory overwrites
        return None

    def maybe_reload_graph(self, min_interval_s: float = 5.0) -> bool:
        """Reload EntityGraphStore read-only if bridge updated entity_graph_skylive.db on disk."""
        db_path = self.store.db_path
        if not db_path:
            return False
        now = time.monotonic()
        with self._reload_lock:
            if (now - self._last_reload_check) < min_interval_s:
                return False
            self._last_reload_check = now
            cur_mtime = _effective_db_mtime(db_path)
            if cur_mtime <= self._last_db_mtime:
                return False
            try:
                fresh = EntityGraphStore.load_sqlite(db_path)
            except Exception as exc:
                LOG.warning("Read-only graph auto-reload failed: %s", exc)
                return False
            with self.store._lock:
                self.store.nodes = fresh.nodes
                self.store.adj = fresh.adj
                self.store.name_index = fresh.name_index
                self.store.first_token_index = fresh.first_token_index
                self.store.dirty = False
            self._last_db_mtime = cur_mtime
            LOG.info("Auto-reloaded EntityGraphStore read-only from %s", db_path)
            return True


def _effective_db_mtime(db_path: str) -> float:
    return dialogue_engine.effective_db_mtime(db_path)


def _find_newest_skyrimnet_db(watch_dir: str) -> tuple[float, str] | None:
    """Return (effective_mtime, db_path) for the most recently touched SkyrimNet DB."""
    return dialogue_engine.find_newest_skyrimnet_db(watch_dir)


def poll_skyrimnet_db_once(
    store: EntityGraphStore,
    watch_dir: str,
    seen_mtimes: dict[str, float],
) -> str | None:
    """Ingest the newest SkyrimNet runtime DB in watch_dir into in-memory store (never writes SQLite)."""
    newest = _find_newest_skyrimnet_db(watch_dir)
    if newest is None:
        return None
    eff_mtime, newest_db = newest
    if eff_mtime <= seen_mtimes.get(newest_db, -1.0):
        return None

    stats = graph_indexer.ingest_skyrimnet_db(store, newest_db)
    seen_mtimes[newest_db] = eff_mtime
    store.dirty = False
    LOG.info("SkyrimNet DB watcher ingested (in-memory) %s: %s", os.path.basename(newest_db), stats)
    return newest_db


def _fetch_recent_speaker_dialogue(watch_dir: str, speaker_name: str, limit: int = 6) -> list[str]:
    """Read recent dialogue lines involving speaker_name from newest runtime DB."""
    newest = _find_newest_skyrimnet_db(watch_dir)
    if newest is None:
        return []
    _, db_path = newest
    norm_target = normalize_name(speaker_name)
    con: sqlite3.Connection | None = None
    try:
        try:
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True, timeout=3.0)
        except Exception:
            con = sqlite3.connect(db_path, timeout=3.0)

        target_uuids: set[str] = set()
        if norm_target:
            for row in con.execute("SELECT uuid, actor_name FROM uuid_mappings WHERE actor_name IS NOT NULL"):
                if normalize_name(str(row[1])) == norm_target:
                    target_uuids.add(str(row[0]))

        collected: list[str] = []
        for row in con.execute(
            "SELECT event_type, event_data, originating_actor_UUID, target_actor_UUID "
            "FROM events ORDER BY id DESC LIMIT 120"
        ):
            ev_type, ev_raw, orig_u, tgt_u = row
            if not ev_raw or "dialogue" not in str(ev_type or "").lower():
                continue
            try:
                data = json.loads(ev_raw)
            except Exception:
                continue
            line = str(data.get("dialogue") or "").strip()
            spk = str(data.get("speaker") or "").strip()
            if not line:
                continue
            matches_speaker = (
                (norm_target and normalize_name(spk) == norm_target)
                or (str(orig_u or "") in target_uuids)
                or (str(tgt_u or "") in target_uuids)
            )
            if matches_speaker or not norm_target:
                collected.append(f"{spk or speaker_name}: {line[:140]}")
                if len(collected) >= limit:
                    break
        collected.reverse()
        return collected
    except Exception:
        return []
    finally:
        if con is not None:
            try:
                con.close()
            except Exception:
                pass


def _format_topic_label(approach: str, line: str, gold: int = 0) -> str:
    prefix_map = {
        "peaceful": "[Мирно]",
        "bribe": f"[Подкуп {gold} зол.]" if gold > 0 else "[Подкуп]",
        "intimidate": "[Угроза]",
        "provoke": "[Провокация]",
        "rumors": "[Слухи]",
        "work": "[Работа]",
    }
    prefix = prefix_map.get(approach, f"[{approach}]")
    clean = " ".join((line or "").replace("|", "—").split())
    max_line_len = 80
    if len(clean) > max_line_len:
        cut = clean[: max_line_len - 3].rsplit(" ", 1)[0]
        clean = (cut if len(cut) >= 24 else clean[: max_line_len - 3]) + "..."
    return f"{prefix} {clean}" if clean else prefix


def _fallback_dialogue_choices(
    speaker: str,
    location: str,
    in_combat: bool,
    player_gold: int,
    player_speech: int,
    catalog: Any = None,
) -> list[dict[str, Any]]:
    gold = 50 if player_gold < 100 else 100
    if in_combat:
        raw = [
            ("peaceful", 0, "Опусти оружие, нам нечего делить — поговорим спокойно."),
            ("bribe", gold, f"Стоп! Держи {gold} септимов, и разойдёмся миром."),
            ("intimidate", 0, "Брось клинок, пока этот бой не стал для тебя последним."),
            ("provoke", 0, "На словах ты смел — а на деле жалок. Ну покажи, на что способен!"),
        ]
    else:
        loc_entry = None
        rumor_line = "Что нового слышно в этих краях? Ходят какие-нибудь слухи?"
        work_line = "Нет ли у тебя какой-нибудь работы или поручения для меня?"
        if catalog is not None:
            raw_short_loc = location.split(",")[0].strip() if location else ""
            if raw_short_loc:
                loc_entry = catalog.lookup(raw_short_loc)
            rumor_entry = loc_entry or catalog.by_id.get("lore:novosti")
            if rumor_entry is not None:
                rumor_line = dialogue_engine.render_tag_line(rumor_entry, "rumors", location_entry=loc_entry)
            work_entry = catalog.by_id.get("lore:rabotenka")
            if work_entry is not None:
                work_line = dialogue_engine.render_tag_line(work_entry, "work", location_entry=loc_entry)

        raw = [
            ("peaceful", 0, "Давай обсудим всё спокойно — уверен, мы сумеем договориться."),
            ("bribe", gold, f"За {gold} септимов этот вопрос можно уладить без лишних слов."),
            ("intimidate", 0, "Советую не испытывать моё терпение и пойти навстречу сейчас."),
            ("provoke", 0, "Столько важных речей, а толку с тебя ноль — или покажешь, чего стоишь?"),
            ("rumors", 0, rumor_line),
            ("work", 0, work_line),
        ]
    return [
        {
            "approach": ap,
            "label": _format_topic_label(ap, ln, g),
            "line": " ".join((ln or "").replace("|", "—").split()),
            "gold": g,
        }
        for ap, g, ln in raw
    ]


def generate_dialogue_choices(config: GuardrailConfig, req_json: dict[str, Any]) -> tuple[str, list[dict[str, Any]]]:
    """Generate grounded Russian dialogue options via OpenRouter LLM (or fast fallback)."""
    speaker = str(req_json.get("speaker") or "Собеседник").strip()
    location = str(req_json.get("location") or "").strip()
    quest_context = str(req_json.get("quest_context") or "Свободная сцена").strip()
    in_combat = bool(req_json.get("in_combat", False))
    try:
        player_gold = int(req_json.get("player_gold") or 0)
    except Exception:
        player_gold = 0
    try:
        player_speech = int(req_json.get("player_speech") or 15)
    except Exception:
        player_speech = 15

    catalog = getattr(getattr(config, "knowledge", None), "catalog", None)
    fallback = _fallback_dialogue_choices(
        speaker, location, in_combat, player_gold, player_speech, catalog=catalog
    )
    upstream = config.routes.get("openrouter") or config.upstream_url
    is_local_mock = upstream.startswith(("http://127.0.0.1:", "http://localhost:"))
    if not upstream or (not config.api_key and not is_local_mock):
        return "fallback", fallback

    matches = config.store.resolve_name(speaker)
    speaker_id = matches[0].node_id if matches else ""
    ctx = QueryContext(speaker_id=speaker_id, location=location, nearby_names=(speaker,) if speaker else ())
    recent_lines = _fetch_recent_speaker_dialogue(config.watch_dir, speaker, limit=6)
    recent_block = "\n".join(recent_lines) if recent_lines else "(недавних реплик нет)"

    if in_combat:
        system_prompt = (
            "Пиши исключительно по-русски (16+). Сгенерируй ровно 4 короткие живые реплики Довакина в диалоге с NPC. "
            "Верни ТОЛЬКО JSON-объект вида {\"p\":\"...\",\"b\":\"...\",\"g\":100,\"i\":\"...\",\"t\":\"...\"} без пояснений:\n"
            "- p: мирный/дипломатичный вариант (до 90 симв.)\n"
            "- b: подкуп (до 90 симв.) и g: целое число золотых (25..250)\n"
            "- i: запугивание/давление (до 90 симв.)\n"
            "- t: контекстное оскорбление / резкая провокация с опорой на собеседника и недавний разговор (до 90 симв.)"
        )
    else:
        system_prompt = (
            "Пиши исключительно по-русски (16+). Сгенерируй ровно 6 коротких живых реплик Довакина в диалоге с NPC. "
            "Верни ТОЛЬКО JSON-объект вида {\"p\":\"...\",\"b\":\"...\",\"g\":100,\"i\":\"...\",\"t\":\"...\",\"r\":\"...\",\"w\":\"...\"} без пояснений:\n"
            "- p: мирный/дипломатичный вариант (до 90 симв.)\n"
            "- b: подкуп (до 90 симв.) и g: целое число золотых (25..250)\n"
            "- i: запугивание/давление (до 90 симв.)\n"
            "- t: контекстное оскорбление / резкая провокация с опорой на собеседника и недавний разговор (до 90 симв.)\n"
            "- r: естественный вопрос о свежих слухах, новостях или обстановке здесь (до 90 симв.)\n"
            "- w: естественный вопрос о работе, заказе, поручении или деле (до 90 симв.)"
        )
    user_prompt = (
        f"Собеседник: {speaker}\n"
        f"Локация: {location or 'Скайрим'}\n"
        f"Контекст: {quest_context}\n"
        f"В бою: {'да' if in_combat else 'нет'} | Золото игрока: {player_gold} | Красноречие: {player_speech}\n"
        f"Недавний контекст:\n{recent_block}"
    )
    payload = {
        "model": str(req_json.get("model") or os.environ.get("GUARDRAIL_CHOICES_MODEL", DEFAULT_CHOICES_MODEL)),
        "temperature": 0.7,
        "max_tokens": 640,
        "reasoning": {"effort": "none"},
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
    }
    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"

    try:
        up_req = urllib.request.Request(
            upstream,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            method="POST",
            headers=headers,
        )
        with urllib.request.urlopen(up_req, timeout=12.0) as resp:
            resp_json = json.loads(resp.read().decode("utf-8"))
        content = str(((resp_json.get("choices") or [{}])[0].get("message") or {}).get("content") or "").strip()
        if content.startswith("```"):
            content = re.sub(r"^```(?:json)?\s*|\s*```$", "", content, flags=re.DOTALL).strip()
        parsed: dict[str, Any] | None = None
        decoder = json.JSONDecoder()
        idx = content.find("{")
        while idx >= 0:
            try:
                obj, _ = decoder.raw_decode(content, idx)
                if isinstance(obj, dict):
                    parsed = obj
                    break
            except json.JSONDecodeError:
                pass
            idx = content.find("{", idx + 1)
        if parsed is None:
            raise ValueError("LLM response missing valid JSON object")

        gold_val = parsed.get("g", parsed.get("gold", fallback[1]["gold"]))
        try:
            gold = max(10, int(gold_val))
        except Exception:
            gold = int(fallback[1]["gold"])

        key_map = [
            ("peaceful", ("p", "peaceful"), 0, fallback[0]["line"]),
            ("bribe", ("b", "bribe"), gold, fallback[1]["line"]),
            ("intimidate", ("i", "intimidate"), 0, fallback[2]["line"]),
            ("provoke", ("t", "provoke"), 0, fallback[3]["line"]),
        ]
        if not in_combat:
            key_map.extend([
                ("rumors", ("r", "rumors"), 0, fallback[4]["line"]),
                ("work", ("w", "work"), 0, fallback[5]["line"]),
            ])
        out: list[dict[str, Any]] = []
        for ap, keys, g_amt, fb_line in key_map:
            line = ""
            for k in keys:
                if isinstance(parsed.get(k), str) and parsed[k].strip():
                    line = parsed[k].strip()
                    break
            if not line:
                line = fb_line
            rep = validate_and_repair_response(line, config.store, ctx, world_cache=getattr(config, "world_cache", None))
            clean_line = (rep.text.strip() or fb_line).replace("|", "—")
            out.append({
                "approach": ap,
                "label": _format_topic_label(ap, clean_line, g_amt),
                "line": clean_line,
                "gold": g_amt,
            })
        return "llm", out
    except Exception as exc:
        LOG.warning("Dialogue choices LLM failed, using fallback: %s", exc)
        return "fallback", fallback


def start_skyrimnet_db_watcher(
    store: EntityGraphStore,
    watch_dir: str,
    interval_s: float = DEFAULT_WATCH_INTERVAL_S,
    stop_event: threading.Event | None = None,
) -> tuple[threading.Thread, threading.Event]:
    """Start a daemon thread polling watch_dir for updated SkyrimNet-*.db files."""
    evt = stop_event or threading.Event()
    poll_interval = max(0.05, float(interval_s))
    seen_mtimes: dict[str, float] = {}

    def _run() -> None:
        while not evt.is_set():
            try:
                poll_skyrimnet_db_once(store, watch_dir, seen_mtimes)
            except Exception as exc:
                LOG.warning("SkyrimNet DB watcher error: %s", exc)
            if evt.wait(poll_interval):
                break

    thread = threading.Thread(target=_run, name="skyrimnet-db-watcher", daemon=True)
    thread.start()
    return thread, evt


def _collect_sse_response(upstream_resp: Any) -> tuple[dict[str, Any], str, str]:
    """Read all SSE data events from upstream OpenRouter stream into full text + metadata."""
    meta: dict[str, Any] = {"id": "guardrail-chat", "model": "", "created": int(time.time())}
    parts: list[str] = []
    finish_reason = "stop"

    for raw_line in upstream_resp:
        line = raw_line.decode("utf-8", errors="replace").strip()
        if not line.startswith("data:"):
            continue
        payload_str = line[5:].strip()
        if payload_str == "[DONE]":
            break
        try:
            evt = json.loads(payload_str)
        except Exception:
            continue
        if evt.get("id"):
            meta["id"] = evt["id"]
        if evt.get("model"):
            meta["model"] = evt["model"]
        if evt.get("created"):
            meta["created"] = evt["created"]
        choices = evt.get("choices") or []
        if not choices:
            continue
        c0 = choices[0]
        if c0.get("finish_reason"):
            finish_reason = str(c0["finish_reason"])
        delta = c0.get("delta") or {}
        if "content" in delta and delta["content"] is not None:
            parts.append(str(delta["content"]))
    return meta, "".join(parts), finish_reason


def _emit_repaired_sse(handler: BaseHTTPRequestHandler, meta: dict[str, Any], text: str, finish_reason: str) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "no-cache")
    handler.send_header("Connection", "close")
    handler.end_headers()

    lines = text.splitlines(keepends=True) or [text]
    pieces: list[str] = []
    for ln in lines:
        if ln.lstrip().upper().startswith("ACTION:"):
            pieces.append(ln)
        else:
            parts = re.findall(r"[^\r\n]*?(?:[.!?]+[ \t]+|\r?\n)|[^\r\n]+", ln)
            pieces.extend(p for p in parts if p)
    if not pieces:
        pieces = [text]

    for idx, piece in enumerate(pieces):
        delta: dict[str, Any] = {"content": piece}
        if idx == 0:
            delta["role"] = "assistant"
        evt = {
            "id": meta.get("id", "guardrail-chat"),
            "object": "chat.completion.chunk",
            "created": meta.get("created", int(time.time())),
            "model": meta.get("model", ""),
            "choices": [{"index": 0, "delta": delta, "finish_reason": None}],
        }
        handler.wfile.write(f"data: {json.dumps(evt, ensure_ascii=False)}\n\n".encode("utf-8"))

    end_evt = {
        "id": meta.get("id", "guardrail-chat"),
        "object": "chat.completion.chunk",
        "created": meta.get("created", int(time.time())),
        "model": meta.get("model", ""),
        "choices": [{"index": 0, "delta": {}, "finish_reason": finish_reason or "stop"}],
    }
    handler.wfile.write(f"data: {json.dumps(end_evt, ensure_ascii=False)}\n\n".encode("utf-8"))
    handler.wfile.write(b"data: [DONE]\n\n")
    handler.wfile.flush()


class GuardrailHTTPHandler(BaseHTTPRequestHandler):
    server_version = "SkyrimNetEntityGuardrail/1.0"

    def __init__(self, *args: Any, config: GuardrailConfig, **kwargs: Any) -> None:
        self.config = config
        super().__init__(*args, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:
        LOG.info("%s - %s", self.address_string(), format % args)

    def _send_cors_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization")

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._send_cors_headers()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def _send_json(self, status: int, data: Any) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self._send_cors_headers()
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path.rstrip("/")
        if path in ("/health", "/v1/health", ""):
            st = self.config.store.stats()
            self._send_json(
                200,
                {
                    "status": "ok",
                    "upstream": self.config.upstream_url,
                    "routes": sorted(self.config.routes.keys()),
                    **st,
                },
            )
            return
        if path == "/graph/stats":
            self._send_json(200, self.config.store.stats())
            return
        if path == "/dialogue/catalog/stats":
            self._send_json(200, self.config.knowledge.catalog.stats())
            return
        if path == "/omnisight/stats":
            self._send_json(200, self.config.omnisight.stats())
            return
        if path == "/dialogue/poll":
            qs = urllib.parse.parse_qs(parsed.query)
            speaker = (qs.get("speaker") or [""])[0]
            speaker_uuid = (qs.get("speaker_uuid") or [""])[0]
            try:
                since_id = int((qs.get("since_id") or ["0"])[0] or "0")
            except Exception:
                since_id = 0
            res = dialogue_engine.poll_dialogue_updates(
                self.config.watch_dir,
                self.config.knowledge,
                self.config.store,
                speaker=speaker,
                speaker_uuid=speaker_uuid,
                since_id=since_id,
            )
            self._send_json(200, res)
            return
        self._send_json(404, {"error": "not_found"})

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/")
        clen = int(self.headers.get("Content-Length", "0") or "0")
        if path == "/graph/reload":
            if clen > 0:
                self.rfile.read(clen)
            db_path = self.config.store.db_path
            if not db_path:
                self._send_json(400, {"error": "no_db_path"})
                return
            fresh = EntityGraphStore.load_sqlite(db_path)
            with self.config.store._lock:
                self.config.store.nodes = fresh.nodes
                self.config.store.adj = fresh.adj
                self.config.store.name_index = fresh.name_index
                self.config.store.first_token_index = fresh.first_token_index
                self.config.store.dirty = False
            st = self.config.store.stats()
            LOG.info("Reloaded EntityGraphStore from %s: %s", db_path, st)
            self._send_json(200, {"ok": True, **st})
            return
        if clen <= 0:
            self._send_json(400, {"error": "empty_body"})
            return
        raw_body = self.rfile.read(clen)

        if path == "/graph/query":
            try:
                q = json.loads(raw_body.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, {"error": str(exc)})
                return
            speaker_matches = self.config.store.resolve_name(str(q.get("speaker") or ""))
            if not speaker_matches:
                self._send_json(404, {"error": "speaker_not_found"})
                return
            ctx = QueryContext(
                speaker_id=speaker_matches[0].node_id,
                quest_id=str(q.get("quest_id") or ""),
                location=str(q.get("location") or ""),
                nearby_names=tuple(q.get("nearby_names") or ()),
                desired_gender=infer_gender_from_name(str(q.get("missing_name") or "")),
                limit=int(q.get("limit") or 5),
            )
            ranked = rank_candidates(self.config.store, ctx)
            self._send_json(
                200,
                {
                    "speaker": {"node_id": speaker_matches[0].node_id, "name": speaker_matches[0].name},
                    "candidates": [
                        {
                            "node_id": c.node.node_id,
                            "name": c.node.name,
                            "gender": c.node.gender,
                            "tier": c.tier,
                            "score": c.score,
                            "reasons": c.reasons,
                        }
                        for c in ranked
                    ],
                },
            )
            return

        if path == "/dialogue/choices":
            try:
                req_json = json.loads(raw_body.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, {"error": f"invalid_json: {exc}"})
                return
            source, choices = generate_dialogue_choices(self.config, req_json)
            self._send_json(200, {"ok": True, "source": source, "choices": choices})
            return

        if path == "/dialogue/session":
            try:
                req_json = json.loads(raw_body.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, {"error": f"invalid_json: {exc}"})
                return
            model_name = os.environ.get("GUARDRAIL_CHOICES_MODEL", DEFAULT_CHOICES_MODEL)
            upstream = self.config.routes.get("openrouter") or self.config.upstream_url
            res = dialogue_engine.build_dialogue_session(
                store=self.config.store,
                knowledge=self.config.knowledge,
                watch_dir=self.config.watch_dir,
                upstream_url=upstream,
                api_key=self.config.api_key,
                default_model=model_name,
                repair_fn=validate_and_repair_response,
                req_json=req_json,
            )
            self._send_json(200, res)
            return

        if path == "/dialogue/tag_line":
            try:
                req_json = json.loads(raw_body.decode("utf-8"))
            except Exception as exc:
                self._send_json(400, {"error": f"invalid_json: {exc}"})
                return
            res = dialogue_engine.build_tag_line(
                req_json,
                knowledge=self.config.knowledge,
                store=self.config.store,
            )
            self._send_json(200 if res.get("ok") else 400, res)
            return

        upstream_url, route_name = self.config.resolve_upstream(path)
        if not upstream_url:
            if route_name:
                self._send_json(404, {"error": "unknown_route", "route": route_name})
            else:
                self._send_json(404, {"error": "not_found"})
            return

        try:
            req_json = json.loads(raw_body.decode("utf-8"))
        except Exception as exc:
            self._send_json(400, {"error": f"invalid_json: {exc}"})
            return

        messages = req_json.get("messages") or []
        is_stream = bool(req_json.get("stream", False))

        # Buffer live OmniSight scene screenshots in memory without burning vision tokens until gate says needed.
        if omnisight_cache.is_omnisight_scene_request(messages):
            img_url = omnisight_cache.extract_first_image_url(messages) or ""
            cell, vis_text, vis_sig, live_sight = omnisight_cache.extract_pending_scene_metadata(messages)
            self.config.omnisight.buffer_pending_frame(
                data_url=img_url,
                cell=cell,
                visible_npcs_text=vis_text,
                visible_npcs_sig=vis_sig,
                live_sight=live_sight,
            )
            sentinel = "(сцена зафиксирована в буфере)"
            if is_stream:
                _emit_repaired_sse(
                    self,
                    {
                        "id": f"omnisight-buf-{int(time.time())}",
                        "model": str(req_json.get("model") or "omnisight-buffer"),
                        "created": int(time.time()),
                    },
                    sentinel,
                    "stop",
                )
            else:
                self._send_json(
                    200,
                    {
                        "id": f"omnisight-buf-{int(time.time())}",
                        "object": "chat.completion",
                        "created": int(time.time()),
                        "model": str(req_json.get("model") or "omnisight-buffer"),
                        "choices": [
                            {
                                "index": 0,
                                "message": {"role": "assistant", "content": sentinel},
                                "finish_reason": "stop",
                            }
                        ],
                    },
                )
            return

        self.config.maybe_reload_graph()
        is_coordinator = _is_quest_coordinator_request(messages)
        ctx = None if is_coordinator else extract_prompt_context(messages, self.config.store)
        forward_body = raw_body
        if not is_coordinator:
            if omnisight_cache.is_dialogue_response_request(messages):
                omni_modified, omni_info = self.config.omnisight.process_dialogue_request(
                    req_json,
                    auth_header=str(self.headers.get("Authorization") or ""),
                    budget_s=5.5,
                )
                if omni_info.get("need"):
                    LOG.info("OmniSight dialogue assist: %s", omni_info)
                if omni_modified:
                    forward_body = json.dumps(req_json, ensure_ascii=False).encode("utf-8")
            elif omnisight_cache.strip_omnisight_meta_tags(messages):
                forward_body = json.dumps(req_json, ensure_ascii=False).encode("utf-8")

        req_timeout = self.config.timeout_s
        if is_coordinator or "reasoner" in str(req_json.get("model") or "").lower():
            req_timeout = max(req_timeout, 115.0)

        fwd_headers = {"Content-Type": "application/json"}
        auth_header = self.headers.get("Authorization")
        if auth_header:
            fwd_headers["Authorization"] = auth_header
        elif self.config.api_key and route_name in ("default", "openrouter"):
            fwd_headers["Authorization"] = f"Bearer {self.config.api_key}"
        for extra in ("HTTP-Referer", "X-Title"):
            if self.headers.get(extra):
                fwd_headers[extra] = self.headers.get(extra)

        up_req = urllib.request.Request(
            upstream_url,
            data=forward_body,
            method="POST",
            headers=fwd_headers,
        )
        t0 = time.monotonic()
        try:
            with urllib.request.urlopen(up_req, timeout=req_timeout) as resp:
                if is_stream:
                    meta, full_text, finish_reason = _collect_sse_response(resp)
                    if is_coordinator:
                        out_text = _normalize_coordinator_json(full_text)
                        LOG.info("Quest coordinator stream completed in %d ms: %s", int((time.monotonic() - t0) * 1000), out_text[:180])
                    else:
                        rep = validate_and_repair_response(
                            full_text,
                            self.config.store,
                            ctx,
                            messages=messages,
                            world_cache=self.config.world_cache,
                        )
                        if rep.repaired:
                            LOG.info("Repaired streamed response in %d ms: %s", int((time.monotonic() - t0) * 1000), rep.substitutions)
                        out_text = rep.text
                    _emit_repaired_sse(self, meta, out_text, finish_reason)
                else:
                    body_json = json.loads(resp.read().decode("utf-8"))
                    choices = body_json.get("choices") or []
                    if choices:
                        msg = choices[0].get("message") or {}
                        content = msg.get("content")
                        if isinstance(content, str) and content:
                            if is_coordinator:
                                msg["content"] = _normalize_coordinator_json(content)
                                LOG.info("Quest coordinator response in %d ms: %s", int((time.monotonic() - t0) * 1000), msg["content"][:180])
                            else:
                                rep = validate_and_repair_response(
                                    content,
                                    self.config.store,
                                    ctx,
                                    messages=messages,
                                    world_cache=self.config.world_cache,
                                )
                                if rep.repaired:
                                    LOG.info("Repaired response in %d ms: %s", int((time.monotonic() - t0) * 1000), rep.substitutions)
                                msg["content"] = rep.text
                    self._send_json(200, body_json)
            self.config.maybe_checkpoint()
        except urllib.error.HTTPError as exc:
            err_body = exc.read().decode("utf-8", errors="replace")
            self._send_json(exc.code, {"error": err_body})
        except Exception as exc:
            LOG.error("Upstream proxy error: %s", exc)
            self._send_json(502, {"error": str(exc)})


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pre-TTS Typed Multigraph Entity Guardrail Proxy")
    parser.add_argument("--host", default=os.environ.get("GUARDRAIL_HOST", DEFAULT_HOST))
    parser.add_argument("--port", type=int, default=int(os.environ.get("GUARDRAIL_PORT", DEFAULT_PORT)))
    parser.add_argument("--graph-db", required=True, help="Path to SQLite entity_graph.db")
    parser.add_argument("--upstream", default=os.environ.get("GUARDRAIL_UPSTREAM", ""))
    parser.add_argument(
        "--route",
        action="append",
        default=[],
        help="Named upstream route name=url for /proxy/<name>/v1/chat/completions (repeatable)",
    )
    parser.add_argument("--openrouter-yaml", default=None, help="Optional local OpenRouter.yaml path")
    parser.add_argument(
        "--watch-skyrimnet-dir",
        default=os.environ.get("GUARDRAIL_WATCH_DIR", ""),
        help="Optional SkyrimNet data directory to watch for live SkyrimNet-*.db updates",
    )
    parser.add_argument(
        "--watch-interval",
        type=float,
        default=float(os.environ.get("GUARDRAIL_WATCH_INTERVAL", DEFAULT_WATCH_INTERVAL_S)),
        help="Polling interval in seconds for --watch-skyrimnet-dir (default 30)",
    )
    parser.add_argument("--timeout", type=float, default=float(os.environ.get("GUARDRAIL_TIMEOUT", DEFAULT_TIMEOUT_S)))
    parser.add_argument("--log-level", default=os.environ.get("GUARDRAIL_LOG_LEVEL", "INFO"))
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="[%(asctime)s] %(levelname)s %(message)s",
    )

    api_key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    upstream = args.upstream or DEFAULT_UPSTREAM
    if args.openrouter_yaml:
        yaml_key, yaml_ep = load_openrouter_yaml_settings(
            args.openrouter_yaml,
            listen_host=args.host,
            listen_port=args.port,
        )
        if not api_key:
            api_key = yaml_key
        if not args.upstream and yaml_ep:
            upstream = yaml_ep

    env_routes = [s.strip() for s in os.environ.get("GUARDRAIL_ROUTES", "").split(",") if s.strip()]
    routes = parse_route_specs(env_routes + list(args.route))

    store = EntityGraphStore.load_sqlite(args.graph_db)
    LOG.info("Loaded EntityGraphStore (read-only cache) from %s: %s", args.graph_db, store.stats())

    cfg = GuardrailConfig(
        store=store,
        upstream_url=upstream,
        routes=routes,
        api_key=api_key,
        timeout_s=args.timeout,
        listen_host=args.host,
        listen_port=args.port,
        watch_dir=args.watch_skyrimnet_dir,
    )
    watcher_stop: threading.Event | None = None
    if args.watch_skyrimnet_dir:
        _, watcher_stop = start_skyrimnet_db_watcher(store, args.watch_skyrimnet_dir, args.watch_interval)
        LOG.info("Started SkyrimNet DB watcher on %s (interval %.1fs)", args.watch_skyrimnet_dir, args.watch_interval)

    handler_cls = partial(GuardrailHTTPHandler, config=cfg)
    server = ThreadingHTTPServer((args.host, args.port), handler_cls)
    LOG.info(
        "Entity Guardrail Proxy listening on http://%s:%d -> %s (routes=%s)",
        args.host,
        args.port,
        upstream,
        sorted(routes.keys()),
    )
    try:
        server.serve_forever()
    except (KeyboardInterrupt, SystemExit):
        LOG.info("Shutting down Entity Guardrail Proxy")
    finally:
        if watcher_stop is not None:
            watcher_stop.set()
        server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
