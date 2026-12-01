#!/usr/bin/env python3
"""SkyLive world roster: deterministic table of real, living persons for the quest coordinator.

Each row: ``id | name | position | place``.
``id`` is ``<Plugin.esp>#<decimal local FormID>`` of the placed reference (ACHR) so Papyrus can
resolve it via ``Game.GetFormFromFile``. Rows without a known placed reference get ``-``.

Outputs (under ``<bundle>/prompts/skylive_roster/``):
  * ``<hold>.prompt``   full roster of one hold (city + villages + farms)
  * ``current.prompt``  copy of the hold where the player currently is (from player_location_probe)
  * ``caravans.prompt`` travelling Khajiit caravans (always relevant)
  * ``index.prompt``    compact list of every other living named person in Skyrim (existence check)
and ``world_roster.json`` next to the runtime files.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sqlite3
import struct
import zlib
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[3]
DATA_DIR = REPO_ROOT / "Data"
DEFAULT_GRAPH_DB = DATA_DIR / "SKSE/Plugins/SkyrimNet/tools/entity-guardrail-proxy/entity_graph_skylive.db"
DEFAULT_SANDBOX_MANIFEST = DATA_DIR / "SKSE/Plugins/SkyLive/skylive_sandbox_manifest.json"
DEFAULT_MIGRANT_MANIFEST = DATA_DIR / "SKSE/Plugins/SkyLive/runtime/migrant_manifest.json"
DEFAULT_EVENT_LOG = DATA_DIR / "SKSE/Plugins/SkyLive/runtime/runtime_events.jsonl"
DEFAULT_WORLD_GRAPH = DATA_DIR / "SKSE/Plugins/SkyLive/data/world_graph.json"
DEFAULT_BUNDLE_DIR = DATA_DIR / "SKSE/Plugins/SkyrimNet/library/skylive.worldgen"
DEFAULT_ACHR_CACHE = DATA_DIR / "SKSE/Plugins/SkyLive/data/achr_index.json"
DEFAULT_ROSTER_JSON = DATA_DIR / "SKSE/Plugins/SkyLive/runtime/world_roster.json"

SANDBOX_PLUGIN = "SkyLiveSandbox.esp"

HOLDS: dict[str, tuple[str, str]] = {
    "Hold_Haafingar": ("haafingar", "Хаафингар (столица — Солитьюд)"),
    "Hold_Whiterun": ("whiterun", "Вайтран"),
    "Hold_Eastmarch": ("eastmarch", "Истмарк (столица — Виндхельм)"),
    "Hold_Rift": ("rift", "Рифт (столица — Рифтен)"),
    "Hold_Reach": ("reach", "Предел (столица — Маркарт)"),
    "Hold_Falkreath": ("falkreath", "Фолкрит"),
    "Hold_Pale": ("pale", "Белая Падь (столица — Данстар)"),
    "Hold_Hjaalmarch": ("hjaalmarch", "Хьялмарк (столица — Морфал)"),
    "Hold_Winterhold": ("winterhold", "Винтерхолд"),
    "Hold_Solstheim": ("solstheim", "Солстхейм (Вороний Утёс)"),
}

# role -> (male, female, duties)
ROLE_RU: dict[str, tuple[str, str, str]] = {
    "jarl_ruler": ("ярл", "ярл", "правитель владения, последнее слово в делах владения"),
    "steward": ("управитель", "управительница", "казна, пошлины, торговые грамоты и разрешения, дела владения"),
    "court_mage": ("придворный маг", "придворная волшебница", "советник ярла по магии"),
    "guard": ("стражник", "стражница", "охрана, порядок, аресты"),
    "innkeeper": ("трактирщик", "трактирщица", "комнаты, еда, выпивка, слухи"),
    "blacksmith": ("кузнец", "кузнец", "оружие, доспехи, ковка и починка"),
    "merchant": ("торговец", "торговка", "торговля товарами"),
    "priest": ("жрец", "жрица", "храм, обряды, исцеление"),
    "bard": ("бард", "бард", "песни, сказания, вести"),
    "carriage_driver": ("возница", "возница", "поездки между городами"),
    "farmer": ("фермер", "фермерша", "ферма, урожай"),
    "miner": ("шахтёр", "шахтёрка", "добыча руды"),
    "mercenary": ("наёмник", "наёмница", "охрана и работа за плату"),
    "adventurer": ("искатель приключений", "искательница приключений", "походы, контракты"),
    "citizen": ("житель", "жительница", ""),
    "child": ("ребёнок", "ребёнок", "не поручать опасных дел"),
    "bandit": ("разбойник", "разбойница", "вне закона"),
}
ROLE_ORDER = [
    "jarl_ruler", "steward", "court_mage", "noble", "aide", "legion_commander", "guard", "innkeeper",
    "blacksmith", "merchant", "priest", "bard", "carriage_driver", "mercenary", "adventurer", "farmer",
    "miner", "citizen", "child", "bandit",
]
ROLE_RU.update(
    {
        "noble": ("знатный горожанин, тан", "знатная горожанка, тан", "влиятельный дом, приближённый ярла"),
        "aide": ("помощник знатного дома", "помощница знатного дома", "дела и поручения хозяина"),
        "legion_commander": ("военачальник Имперского легиона", "военачальница Имперского легиона", "командует гарнизоном легиона"),
    }
)
# Precise position by the stock (vanilla) NPC a SkyLive resident replaced.
SITTING_JARL_EDIDS = {
    "elisifthefair", "balgruufthegreater", "ulfric", "laila", "igmund", "siddgeir", "skaldtheelder",
    "idgrodravencrone", "korir",
}
STEWARD_EDIDS = {
    "falkfirebeard", "proventusavenicci", "jorleif", "anuriel", "raerek", "nenya", "aslfur", "maluruseloth",
    "malurseloth", "jod",
}
LEGION_EDIDS = {"generaltullius", "legaterikke"}
FACTION_HINT_RU = {
    "ThievesGuild": "Гильдия воров",
    "Companions": "Соратники",
    "CollegeOfWinterhold": "Коллегия Винтерхолда",
    "KhajiitCaravans": "каджитский караван",
    "Thalmor": "Талмор",
    "ImperialLegion": "Имперский легион",
    "Stormcloaks": "Братья Бури",
    "Dawnguard": "Стража Рассвета",
    "Mercenaries": "наёмники",
}
EXCLUDED_PLACES = {"holding cell", "skylive_holdingcell", ""}
GENERIC_NAMES = {
    "патрон", "венч", "норд", "редгуард", "вуд элф", "имперец", "имперка", "бретонец", "бретонка", "данмер",
    "альтмер", "босмер", "орк", "орчиха", "каджит", "аргонианин", "аргонианка", "стражник", "бандит",
}
GENERIC_EDID_PREFIXES = ("dbrecurring", "we", "treas", "encounter", "dunpatrol", "mq", "cwsiege")
_LATIN_RE = re.compile(r"[A-Za-z]")


def _is_generic_person(name: str, editor_id: str) -> bool:
    low = (name or "").strip().lower()
    if not low or low in GENERIC_NAMES or _LATIN_RE.search(name or ""):
        return True
    ed = (editor_id or "").lower()
    if "wench" in ed or ed.startswith("patron"):
        return True
    return ed.startswith(GENERIC_EDID_PREFIXES)


def _norm_key(form_key: str) -> tuple[str, int] | None:
    s = (form_key or "").strip()
    if ":" not in s:
        return None
    plug, hx = s.split(":", 1)
    hx = re.sub(r"[^0-9A-Fa-f]", "", hx)
    if not hx:
        return None
    return plug.strip().lower(), int(hx, 16) & 0x00FFFFFF


def _real_plugin_names(data_dir: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    try:
        for name in os.listdir(data_dir):
            if name.lower().endswith((".esm", ".esp", ".esl")):
                out[name.lower()] = name
    except OSError:
        pass
    out.setdefault("skylive_sandbox.esp", out.get("skylivesandbox.esp", SANDBOX_PLUGIN))
    return out


def _papyrus_id(plugin_lower: str, local_id: int, plugin_names: dict[str, str]) -> str:
    plug = plugin_names.get(plugin_lower)
    if plugin_lower in ("skylive_sandbox.esp", "skylivesandbox.esp"):
        plug = plugin_names.get("skylivesandbox.esp", SANDBOX_PLUGIN)
    if not plug:
        return "-"
    return f"{plug}#{local_id}"


# ---------------------------------------------------------------------------
# ACHR index (base NPC_ -> placed reference) for vanilla / 3DNPC survivors
# ---------------------------------------------------------------------------


def _iter_sub(sub: bytes):
    i = 0
    n = len(sub)
    big = 0
    while i + 6 <= n:
        sig = sub[i : i + 4]
        size = struct.unpack_from("<H", sub, i + 4)[0]
        i += 6
        if sig == b"XXXX":
            big = struct.unpack_from("<I", sub, i)[0]
            i += size
            continue
        if big:
            size = big
            big = 0
        yield sig, sub[i : i + size]
        i += size


def _scan_plugin_achrs(path: Path, wanted_bases: set[tuple[str, int]]) -> dict[tuple[str, int], tuple[str, int]]:
    data = path.read_bytes()
    if data[:4] != b"TES4":
        return {}
    plugin_lower = path.name.lower()
    tes4_size = struct.unpack_from("<I", data, 4)[0]
    masters: list[str] = []
    for sig, val in _iter_sub(data[24 : 24 + tes4_size]):
        if sig == b"MAST":
            masters.append(val.rstrip(b"\x00").decode("utf-8", "replace").lower())

    def canon(fid: int) -> tuple[str, int]:
        idx = (fid >> 24) & 0xFF
        owner = masters[idx] if idx < len(masters) else plugin_lower
        return owner, fid & 0x00FFFFFF

    found: dict[tuple[str, int], tuple[str, int]] = {}
    pos = 24 + tes4_size
    end = len(data)
    stack: list[int] = []
    while pos + 24 <= end:
        while stack and pos >= stack[-1]:
            stack.pop()
        sig = data[pos : pos + 4]
        size = struct.unpack_from("<I", data, pos + 4)[0]
        if sig == b"GRUP":
            gtype = struct.unpack_from("<I", data, pos + 12)[0]
            label = data[pos + 8 : pos + 12]
            if gtype == 0 and label not in (b"CELL", b"WRLD"):
                pos += size
                continue
            stack.append(pos + size)
            pos += 24
            continue
        flags, fid = struct.unpack_from("<II", data, pos + 8)
        rec_start = pos + 24
        pos = rec_start + size
        if sig != b"ACHR" or (flags & 0x800):
            continue
        sub = data[rec_start:pos]
        if flags & 0x00040000:
            try:
                sub = zlib.decompress(sub[4:])
            except zlib.error:
                continue
        for ssig, val in _iter_sub(sub):
            if ssig == b"NAME" and len(val) == 4:
                base = canon(struct.unpack_from("<I", val, 0)[0])
                if base in wanted_bases and base not in found:
                    found[base] = canon(fid)
                break
    return found


def load_or_build_achr_index(
    data_dir: Path, wanted: set[tuple[str, int]], cache_path: Path, plugin_names: dict[str, str]
) -> dict[tuple[str, int], tuple[str, int]]:
    cache: dict[str, Any] = {}
    if cache_path.is_file():
        try:
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            cache = {}
    mtimes = cache.get("plugin_mtimes") or {}
    mapping: dict[str, str] = cache.get("map") or {}
    scanned: dict[str, list[str]] = cache.get("scanned") or {}

    by_plugin: dict[str, set[tuple[str, int]]] = {}
    for base in wanted:
        by_plugin.setdefault(base[0], set()).add(base)

    dirty = False
    for plug_l, bases in sorted(by_plugin.items()):
        real = plugin_names.get(plug_l)
        if not real:
            continue
        path = data_dir / real
        try:
            mt = int(path.stat().st_mtime)
        except OSError:
            continue
        done = set(scanned.get(plug_l) or [])
        need = {f"{b[0]}:{b[1]:06X}" for b in bases}
        if mtimes.get(plug_l) == mt and need <= done:
            continue
        found = _scan_plugin_achrs(path, bases)
        for b, r in found.items():
            mapping[f"{b[0]}:{b[1]:06X}"] = f"{r[0]}:{r[1]:06X}"
        mtimes[plug_l] = mt
        scanned[plug_l] = sorted(done | need)
        dirty = True

    if dirty:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(
            json.dumps({"plugin_mtimes": mtimes, "scanned": scanned, "map": mapping}, ensure_ascii=False, sort_keys=True),
            encoding="utf-8",
        )
        os.replace(tmp, cache_path)

    out: dict[tuple[str, int], tuple[str, int]] = {}
    for k, v in mapping.items():
        a = _norm_key(k)
        b = _norm_key(v)
        if a and b:
            out[a] = b
    return out


# ---------------------------------------------------------------------------
# Roster collection
# ---------------------------------------------------------------------------


def _load_json(path: Path | None) -> Any:
    if not path or not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _position_ru(role: str, female: bool, faction: str) -> str:
    male_ru, female_ru, duties = ROLE_RU.get(role, ROLE_RU["citizen"])
    title = female_ru if female else male_ru
    extra = FACTION_HINT_RU.get(faction, "")
    parts = [title]
    if extra and extra not in title:
        parts.append(extra)
    pos = ", ".join(parts)
    if duties:
        pos += f" ({duties})"
    return pos


def _clean(s: str) -> str:
    s = re.sub(r"[{}|\r\n]+", " ", str(s or "")).strip()
    return re.sub(r"\s{2,}", " ", s)


def collect_roster(
    graph_db: Path,
    sandbox_manifest: Path | None,
    migrant_manifest: Path | None,
    world_graph: Path | None,
    achr_cache: Path,
    data_dir: Path = DATA_DIR,
) -> list[dict[str, Any]]:
    plugin_names = _real_plugin_names(data_dir)
    wg = _load_json(world_graph) or {}
    terrains = {t["id"]: t for t in (wg.get("smart_terrains") or []) if isinstance(t, dict) and t.get("id")}

    def terrain_hold(tid: str) -> str:
        t = terrains.get(tid or "") or terrains.get(resolve_terrain(tid) or "")
        return (t or {}).get("hold_faction_id") or ""

    def terrain_ru(tid: str) -> str:
        t = terrains.get(tid or "") or terrains.get(resolve_terrain(tid) or "")
        return (t or {}).get("name_ru") or ""

    # building/cell EDID -> settlement terrain via sub_locations and longest EDID prefix
    sub_parent: dict[str, str] = {}
    prefixes: list[tuple[str, str]] = []
    for tid, t in terrains.items():
        for sub in t.get("sub_locations") or []:
            if isinstance(sub, str):
                sub_parent.setdefault(sub.lower(), tid)
        if t.get("type") in ("City", "Town", "Village"):
            stem = re.sub(r"(Location|Exterior)$", "", tid)
            if len(stem) >= 4:
                prefixes.append((stem.lower(), tid))
    prefixes.sort(key=lambda x: -len(x[0]))

    def resolve_terrain(edid: str) -> str:
        low = (edid or "").lower()
        if not low:
            return ""
        if low in sub_parent:
            return sub_parent[low]
        for stem, tid in prefixes:
            if low.startswith(stem):
                return tid
        return ""

    rows: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    con = sqlite3.connect(f"file:{graph_db}?mode=ro", uri=True, timeout=10)
    try:
        nodes = con.execute(
            "SELECT node_id, name, gender, is_unique, is_alive, location, metadata_json, editor_id FROM nodes"
        ).fetchall()
    finally:
        con.close()

    survivors_wanted: set[tuple[str, int]] = set()
    pending_survivors: list[tuple[tuple[str, int], dict[str, Any]]] = []
    index_only: list[dict[str, Any]] = []
    edid_by_node = {str(n[0]).lower(): str(n[7] or "").lower() for n in nodes}

    def refine_role(role: str, stock_key: str) -> str:
        sed = edid_by_node.get((stock_key or "").lower(), "")
        if not sed:
            return role
        if sed in LEGION_EDIDS:
            return "legion_commander"
        if role == "jarl_ruler":
            return "jarl_ruler" if sed in SITTING_JARL_EDIDS else "noble"
        if role == "steward":
            return "steward" if sed in STEWARD_EDIDS else "aide"
        return role

    for nid, name, gender, is_unique, is_alive, location, mj, editor_id in nodes:
        if not is_alive or not name:
            continue
        try:
            meta = json.loads(mj or "{}")
        except ValueError:
            meta = {}
        if meta.get("banished_by_skylive") or meta.get("is_animal") or meta.get("is_creature"):
            continue
        key = _norm_key(nid)
        if not key:
            continue
        female = str(gender or "").upper().startswith("F") or bool(meta.get("is_female"))
        if meta.get("skylive_resident"):
            loc_ru = _clean(location or meta.get("location_ru") or "")
            if loc_ru.lower() in EXCLUDED_PLACES:
                continue
            role = "child" if meta.get("is_child") else (meta.get("role") or "citizen")
            role = refine_role(role, meta.get("stock_npc_form_key") or "")
            faction = meta.get("faction_id") or ""
            home = meta.get("home_terrain") or ""
            settle_tid = home if home in terrains and terrains[home].get("type") in ("City", "Town", "Village", "Farm", "Inn", "BorderPort", "Mine", "Fort", "Landmark") else ""
            if not settle_tid:
                settle_tid = resolve_terrain(home) or home
            hold = faction if faction in HOLDS else terrain_hold(settle_tid)
            settlement = terrain_ru(settle_tid)
            achr = _norm_key(meta.get("new_achr_form_key") or "")
            pid = _papyrus_id(achr[0], achr[1], plugin_names) if achr else "-"
            place = loc_ru
            if settlement and settlement != loc_ru and loc_ru in ("Скайрим", ""):
                place = settlement
            elif settlement and settlement not in loc_ru:
                place = f"{loc_ru}, {settlement}"
            rows.append(
                {
                    "id": pid, "node": nid, "name": _clean(name), "female": female, "role": role,
                    "faction": faction, "hold": hold, "settlement": settlement or loc_ru, "place": place,
                    "kind": "resident",
                }
            )
            continue
        sk = meta.get("skylive")
        if isinstance(sk, dict):
            if sk.get("is_migrant"):
                continue  # migrants come from migrant_manifest (current names)
            if _is_generic_person(name, editor_id or ""):
                continue
            role = sk.get("role") or "citizen"
            faction = sk.get("faction_id") or ""
            home = sk.get("home_terrain_id") or ""
            hold = faction if faction in HOLDS else terrain_hold(home)
            settlement = sk.get("home_terrain_ru") or terrain_ru(home)
            survivors_wanted.add(key)
            pending_survivors.append(
                (
                    key,
                    {
                        "id": "-", "node": nid, "name": _clean(name), "female": female, "role": role,
                        "faction": faction, "hold": hold, "settlement": _clean(settlement),
                        "place": _clean(settlement), "kind": "survivor",
                    },
                )
            )
            continue
        if is_unique and not _is_generic_person(name, editor_id or ""):
            index_only.append({"name": _clean(name), "place": _clean(location or "")})

    achr_map = load_or_build_achr_index(data_dir, survivors_wanted, achr_cache, plugin_names)
    for key, row in pending_survivors:
        ref = achr_map.get(key)
        if ref:
            row["id"] = _papyrus_id(ref[0], ref[1], plugin_names)
        rows.append(row)

    # Migrants: current living generation from migrant_manifest
    mig = _load_json(migrant_manifest) or {}
    slot_refs: dict[int, int] = {}
    sm = _load_json(sandbox_manifest) or {}
    for s in sm.get("migrant_slots") or []:
        try:
            slot_refs[int(s["slot_id"])] = int(str(s.get("ref_fid") or "0"), 16) & 0x00FFFFFF
        except (KeyError, ValueError, TypeError):
            continue
    for s in mig.get("slots") or []:
        if not s.get("alive") or not s.get("name_ru"):
            continue
        try:
            slot_id = int(s.get("slot_id"))
        except (TypeError, ValueError):
            continue
        ref_local = slot_refs.get(slot_id)
        home = s.get("home_terrain") or ""
        rows.append(
            {
                "id": _papyrus_id("skylivesandbox.esp", ref_local, plugin_names) if ref_local else "-",
                "node": s.get("form_key") or "", "name": _clean(s["name_ru"]),
                "female": str(s.get("gender") or "").upper().startswith("F"), "role": s.get("role") or "citizen",
                "faction": "", "hold": terrain_hold(home), "settlement": terrain_ru(home),
                "place": terrain_ru(home), "kind": "migrant",
            }
        )

    # Deterministic dedupe by id/name+place and sort
    out: list[dict[str, Any]] = []
    for r in rows:
        dedupe = r["id"] if r["id"] != "-" else f"{r['name']}|{r['place']}"
        if dedupe in seen_ids:
            continue
        seen_ids.add(dedupe)
        r["position"] = _position_ru(r["role"], r["female"], r["faction"])
        out.append(r)
    role_rank = {r: i for i, r in enumerate(ROLE_ORDER)}
    out.sort(
        key=lambda r: (
            r["hold"] or "~", r["settlement"] or "~", role_rank.get(r["role"], 99), r["name"], r["id"],
        )
    )
    known = {r["name"] for r in out}
    extra = sorted({(x["name"], x["place"]) for x in index_only if x["name"] not in known})
    for name, place in extra:
        out.append(
            {"id": "-", "node": "", "name": name, "female": False, "role": "", "faction": "", "hold": "",
             "settlement": place, "place": place, "position": "", "kind": "index"}
        )
    return out


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------


def _row_line(r: dict[str, Any]) -> str:
    return f"{r['id']} | {r['name']} | {r['position']} | {r['place']}"


def render_hold_prompt(hold_id: str, rows: list[dict[str, Any]]) -> str:
    title = HOLDS.get(hold_id, (hold_id, hold_id))[1]
    lines = [f"### Владение {title}: реальные живые жители (id | имя | должность | где)"]
    cur = None
    places: list[str] = []
    for r in rows:
        if r["settlement"] != cur:
            cur = r["settlement"]
            lines.append(f"- {cur or 'окрестности'}:")
        lines.append(f"  {_row_line(r)}")
        if r["place"] and r["place"] not in places:
            places.append(r["place"])
    lines.append("Места с людьми во владении: " + "; ".join(places[:80]))
    return "\n".join(lines) + "\n"


def render_caravans_prompt(rows: list[dict[str, Any]]) -> str:
    lines = ["### Каджитские караваны (кочуют между городами; id | имя | должность | где обычно)"]
    for r in rows:
        lines.append(f"  {_row_line(r)}")
    return "\n".join(lines) + "\n"


def render_index_prompt(rows: list[dict[str, Any]]) -> str:
    lines = [
        "### Все остальные живые именные персонажи Скайрима (имя — поселение/место). "
        "Если имени нет ни здесь, ни в таблицах выше — такого человека в мире НЕТ."
    ]
    chunk: list[str] = []
    for r in rows:
        chunk.append(f"{r['name']} — {r['settlement'] or r['place'] or '?'}")
    for i in range(0, len(chunk), 6):
        lines.append("; ".join(chunk[i : i + 6]))
    return "\n".join(lines) + "\n"


def latest_player_hold(event_log: Path | None, terrains: dict[str, Any]) -> str:
    if not event_log or not event_log.is_file():
        return ""
    try:
        size = event_log.stat().st_size
        with event_log.open("rb") as fh:
            if size > 400_000:
                fh.seek(size - 400_000)
            tail = fh.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return ""
    for line in reversed(tail):
        if "player_location_probe" not in line:
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        tid = ev.get("terrain_id") or ""
        hold = (terrains.get(tid) or {}).get("hold_faction_id") or ""
        if hold in HOLDS:
            return hold
    return ""


def _write_if_changed(path: Path, content: str) -> bool:
    try:
        if path.is_file() and path.read_text(encoding="utf-8") == content:
            return False
    except OSError:
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(content, encoding="utf-8")
    os.replace(tmp, path)
    return True


def write_world_roster(
    *,
    graph_db: Path = DEFAULT_GRAPH_DB,
    sandbox_manifest: Path | None = DEFAULT_SANDBOX_MANIFEST,
    migrant_manifest: Path | None = DEFAULT_MIGRANT_MANIFEST,
    world_graph: Path | None = DEFAULT_WORLD_GRAPH,
    event_log: Path | None = DEFAULT_EVENT_LOG,
    bundle_dir: Path = DEFAULT_BUNDLE_DIR,
    achr_cache: Path = DEFAULT_ACHR_CACHE,
    roster_json: Path | None = DEFAULT_ROSTER_JSON,
    data_dir: Path = DATA_DIR,
) -> dict[str, Any]:
    rows = collect_roster(graph_db, sandbox_manifest, migrant_manifest, world_graph, achr_cache, data_dir)
    out_dir = bundle_dir / "prompts" / "skylive_roster"
    wg = _load_json(world_graph) or {}
    terrains = {t["id"]: t for t in (wg.get("smart_terrains") or []) if isinstance(t, dict) and t.get("id")}

    caravans = [r for r in rows if r["faction"] == "KhajiitCaravans"]
    caravan_ids = {id(r) for r in caravans}
    written: list[str] = []
    hold_rows: dict[str, list[dict[str, Any]]] = {}
    for r in rows:
        if id(r) in caravan_ids or r["kind"] == "index":
            continue
        if r["hold"] in HOLDS:
            hold_rows.setdefault(r["hold"], []).append(r)
    for hold_id, (key, _title) in HOLDS.items():
        text = render_hold_prompt(hold_id, hold_rows.get(hold_id, []))
        if _write_if_changed(out_dir / f"{key}.prompt", text):
            written.append(key)
    if _write_if_changed(out_dir / "caravans.prompt", render_caravans_prompt(caravans)):
        written.append("caravans")

    index_rows = [r for r in rows if r["kind"] == "index" or (r["hold"] not in HOLDS and id(r) not in caravan_ids)]
    if _write_if_changed(out_dir / "index.prompt", render_index_prompt(index_rows)):
        written.append("index")

    cur_hold = latest_player_hold(event_log, terrains) or "Hold_Haafingar"
    cur_text = (
        f"(Игрок сейчас во владении {HOLDS[cur_hold][1]}.)\n" + render_hold_prompt(cur_hold, hold_rows.get(cur_hold, []))
    )
    if _write_if_changed(out_dir / "current.prompt", cur_text):
        written.append("current")

    # Compact listing of other holds' key officials for cross-hold assignments
    other_lines = ["### Должностные лица других владений (id | имя | должность | где)"]
    key_roles = {"jarl_ruler", "steward", "court_mage", "legion_commander", "innkeeper"}
    for hold_id in HOLDS:
        if hold_id == cur_hold:
            continue
        for r in hold_rows.get(hold_id, []):
            if r["role"] in key_roles:
                other_lines.append(f"  {_row_line(r)}")
    if _write_if_changed(out_dir / "officials_other.prompt", "\n".join(other_lines) + "\n"):
        written.append("officials_other")

    if roster_json is not None:
        payload = {
            "current_hold": cur_hold,
            "rows": [{k: v for k, v in r.items() if k != "female"} | {"gender": "F" if r["female"] else "M"} for r in rows],
        }
        _write_if_changed(roster_json, json.dumps(payload, ensure_ascii=False, indent=1) + "\n")

    return {
        "rows": len(rows),
        "with_ref_id": sum(1 for r in rows if r["id"] != "-"),
        "holds": {HOLDS[h][0]: len(v) for h, v in sorted(hold_rows.items())},
        "caravans": len(caravans),
        "index": len(index_rows),
        "current_hold": cur_hold,
        "written": written,
    }


_LAST_SIG: dict[str, Any] = {}


def refresh_world_roster_if_needed(**kwargs: Any) -> dict[str, Any] | None:
    """Cheap mtime-signature check, regenerate only when inputs changed (called from the bridge loop)."""
    sig_paths = [
        kwargs.get("graph_db", DEFAULT_GRAPH_DB),
        kwargs.get("migrant_manifest", DEFAULT_MIGRANT_MANIFEST),
        kwargs.get("sandbox_manifest", DEFAULT_SANDBOX_MANIFEST),
        kwargs.get("event_log", DEFAULT_EVENT_LOG),
    ]
    sig = []
    for p in sig_paths:
        try:
            sig.append(int(Path(p).stat().st_mtime)) if p else sig.append(0)
        except OSError:
            sig.append(0)
    if _LAST_SIG.get("sig") == sig:
        return None
    res = write_world_roster(**kwargs)
    _LAST_SIG["sig"] = sig
    return res


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="Build SkyLive world roster prompt tables")
    p.add_argument("--graph-db", default=str(DEFAULT_GRAPH_DB))
    p.add_argument("--sandbox-manifest", default=str(DEFAULT_SANDBOX_MANIFEST))
    p.add_argument("--migrant-manifest", default=str(DEFAULT_MIGRANT_MANIFEST))
    p.add_argument("--world-graph", default=str(DEFAULT_WORLD_GRAPH))
    p.add_argument("--event-log", default=str(DEFAULT_EVENT_LOG))
    p.add_argument("--bundle-dir", default=str(DEFAULT_BUNDLE_DIR))
    p.add_argument("--achr-cache", default=str(DEFAULT_ACHR_CACHE))
    p.add_argument("--roster-json", default=str(DEFAULT_ROSTER_JSON))
    a = p.parse_args(argv)
    res = write_world_roster(
        graph_db=Path(a.graph_db),
        sandbox_manifest=Path(a.sandbox_manifest),
        migrant_manifest=Path(a.migrant_manifest),
        world_graph=Path(a.world_graph),
        event_log=Path(a.event_log),
        bundle_dir=Path(a.bundle_dir),
        achr_cache=Path(a.achr_cache),
        roster_json=Path(a.roster_json) if a.roster_json else None,
    )
    print(json.dumps(res, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
