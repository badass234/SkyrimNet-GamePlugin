#!/usr/bin/env python3
"""Binary ESM/ESP + BSA .STRINGS + SkyPatcher + SkyrimNet runtime DB indexer for EntityGraphStore."""

from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sqlite3
import struct
import sys
import zlib
from collections import defaultdict
from typing import Any

from graph_store import EntityGraphStore, EntityNode, GraphEdge

_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_SKYPATCHER_RULE_RE = re.compile(
    r"^\s*filterByNpcs\s*=\s*([^|:]+)\|([0-9A-Fa-f]+)\s*:\s*fullName\s*=\s*~([^~]+)~",
    re.IGNORECASE,
)

OFFICIAL_PLUGINS = (
    "Skyrim.esm",
    "Update.esm",
    "Dawnguard.esm",
    "HearthFires.esm",
    "Dragonborn.esm",
)
OFFICIAL_PLUGINS_LOW = frozenset(p.lower() for p in OFFICIAL_PLUGINS)

EXTRA_QUEST_PLUGINS = (
    "FuraMorrard.esp",
    "SeverActions.esp",
    "TG Alternative Endings.esp",
    "CitizensComplete.esp",
    "SM_Astrid.esp",
    "SkyrimNet.esp",
)

# Placed ACHR refs from custom plugins -> canonical base NPC_ node_ids
_SPECIAL_ACHR_TO_BASE: dict[str, str] = {
    "furamorrard.esp:000801": "furamorrard.esp:000800",
    "furamorrard.esp:000806": "furamorrard.esp:000803",
}

_CUSTOM_LOCATIONS: dict[str, str] = {
    "furamorrard.esp:000800": "Зал Мёртвых Вайтрана",
    "furamorrard.esp:000803": "Казармы стражи Вайтрана",
}

_CUSTOM_ALIASES: dict[str, list[str]] = {
    "furamorrard.esp:000800": ["Fura Morrard"],
    "furamorrard.esp:000803": ["Decimus Varro"],
}

_GENERIC_BIO_PREFIX_RE = re.compile(
    r"^(skyrim_guard|solitude_guard|whiterun_guard|windhelm_guard|riften_guard|"
    r"markarth_guard|falkreath_guard|dawnstar_guard|morthal_guard|winterhold_guard|"
    r"imperial_soldier|stormcloak_soldier|bandit|forsworn|falmer|thalmor|"
    r"skyrim_resident|pit_fan|darksteel_agent|draugr|skeleton|spider|frostbite|"
    r"wolf|bear|pig|rat|crab|horse|dog|cow|chicken|goat|deer|elk|fox|rabbit|"
    r"giant|mammoth|troll|slaughterfish|mudcrab|horker|vampire|necromancer|warlock)",
    re.IGNORECASE,
)


def _has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC_RE.search(text or ""))


def parse_strings_blob(blob: bytes) -> dict[int, str]:
    """Parse Bethesda .STRINGS binary table into {string_id: text}."""
    if len(blob) < 8:
        return {}
    count, _data_size = struct.unpack_from("<II", blob, 0)
    dir_end = 8 + count * 8
    if dir_end > len(blob):
        return {}
    data_start = dir_end
    result: dict[int, str] = {}
    for i in range(count):
        str_id, rel_off = struct.unpack_from("<II", blob, 8 + i * 8)
        abs_off = data_start + rel_off
        if abs_off >= len(blob):
            continue
        nul = blob.find(b"\x00", abs_off)
        raw = blob[abs_off:] if nul < 0 else blob[abs_off:nul]
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("cp1251", errors="replace")
        result[str_id] = text
    return result


def read_bsa_strings(bsa_path: str, language: str = "russian") -> dict[str, dict[int, str]]:
    """Extract .strings tables from an uncompressed TES5/SSE BSA archive (v105)."""
    out: dict[str, dict[int, str]] = {}
    if not os.path.isfile(bsa_path):
        return out
    target_suffix = f"_{language.lower()}.strings"
    fallback_suffix = "_english.strings"

    with open(bsa_path, "rb") as fh:
        hdr = fh.read(36)
        if len(hdr) < 36 or hdr[:4] != b"BSA\x00":
            return out
        _magic, ver, offset, aflags, folder_cnt, _file_cnt, _tot_dir_len, tot_file_len, _ = struct.unpack(
            "<4sIIIIIIII", hdr
        )
        default_compressed = bool(aflags & 0x04)
        embedded_names = bool(aflags & 0x100)
        has_dir_names = bool(aflags & 0x01)
        has_file_names = bool(aflags & 0x02)
        if not (has_dir_names and has_file_names):
            return out

        fh.seek(offset)
        folder_fmt = "<QIIQ" if ver >= 105 else "<QII"
        folder_sz = struct.calcsize(folder_fmt)
        folders: list[int] = []
        for _ in range(folder_cnt):
            vals = struct.unpack(folder_fmt, fh.read(folder_sz))
            folders.append(vals[1])

        entries: list[tuple[str, int, int]] = []
        for f_count in folders:
            dname = ""
            if has_dir_names:
                dlen = fh.read(1)[0]
                dname = fh.read(dlen).rstrip(b"\x00").decode("latin1")
            file_recs: list[tuple[int, int]] = []
            for _ in range(f_count):
                _, raw_size, raw_off = struct.unpack("<QII", fh.read(16))
                file_recs.append((raw_size, raw_off))
            for rsize, roff in file_recs:
                entries.append((dname, rsize, roff))

        names_raw = fh.read(tot_file_len).split(b"\x00")
        for idx, (dname, raw_size, raw_off) in enumerate(entries):
            if idx >= len(names_raw):
                break
            fname = names_raw[idx].decode("latin1").lower()
            if "strings" not in dname.lower():
                continue
            if not (fname.endswith(target_suffix) or fname.endswith(fallback_suffix)):
                continue

            fh.seek(raw_off)
            if embedded_names:
                skip = fh.read(1)[0]
                fh.read(skip)
                rlen = (raw_size & 0x3FFFFFFF) - skip - 1
            else:
                rlen = raw_size & 0x3FFFFFFF

            is_comp = default_compressed ^ bool(raw_size & 0x40000000)
            payload = fh.read(max(0, rlen))
            if is_comp and len(payload) > 4:
                uncomp_len = struct.unpack_from("<I", payload, 0)[0]
                try:
                    payload = zlib.decompress(payload[4:], bufsize=uncomp_len)
                except zlib.error:
                    continue

            mod_prefix = fname.rsplit("_", 1)[0]
            if fname.endswith(target_suffix) or mod_prefix not in out:
                out[mod_prefix] = parse_strings_blob(payload)
    return out


def _read_lstring(raw: bytes, localized: bool, string_table: dict[int, str]) -> str:
    if localized and len(raw) == 4:
        sid = struct.unpack_from("<I", raw, 0)[0]
        return string_table.get(sid, "")
    raw_s = raw.rstrip(b"\x00")
    try:
        return raw_s.decode("utf-8")
    except UnicodeDecodeError:
        return raw_s.decode("cp1251", errors="replace")


def _iter_subrecords(sub: bytes):
    pos = 0
    end = len(sub)
    while pos + 6 <= end:
        ssig = sub[pos : pos + 4]
        slen = struct.unpack_from("<H", sub, pos + 4)[0]
        if ssig == b"XXXX" and slen == 4 and pos + 10 <= end:
            slen = struct.unpack_from("<I", sub, pos + 6)[0]
            pos += 10
            if pos + 6 <= end:
                ssig = sub[pos : pos + 4]
                pos += 6
            else:
                break
        else:
            pos += 6
        if pos + slen > end:
            break
        yield ssig, sub[pos : pos + slen]
        pos += slen


def _canon_fid(
    fid: int,
    plugin_name: str,
    master_list: list[str],
    known_official_nids: set[str] | None = None,
) -> str:
    mod_idx = (fid >> 24) & 0xFF
    local = fid & 0x00FFFFFF
    plug_low = plugin_name.lower()
    if mod_idx < len(master_list):
        owner = master_list[mod_idx].lower()
        cand = f"{owner}:{local:06X}"
        # Handle compact ESPs (e.g., FuraMorrard.esp) whose own records use high byte 00
        if (
            plug_low not in OFFICIAL_PLUGINS_LOW
            and mod_idx == 0
            and known_official_nids is not None
            and cand not in known_official_nids
        ):
            return f"{plug_low}:{local:06X}"
        return cand
    return f"{plug_low}:{local:06X}"


def _load_skypatcher_ru_names(data_dir: str) -> dict[str, str]:
    """Read fullName=~...~ rules from SkyPatcher SkyrimNet_RuNames and SkyLive INIs."""
    out: dict[str, str] = {}
    if not data_dir:
        return out
    for sub_dir in ("SkyrimNet_RuNames", "SkyLive"):
        ini_dir = os.path.join(data_dir, "SKSE", "Plugins", "SkyPatcher", "npc", sub_dir)
        if not os.path.isdir(ini_dir):
            continue
        for ini_path in sorted(glob.glob(os.path.join(ini_dir, "*.ini"))):
            with open(ini_path, "r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    stripped = line.strip()
                    if not stripped or stripped.startswith((";", "#")):
                        continue
                    m = _SKYPATCHER_RULE_RE.match(stripped)
                    if not m:
                        continue
                    plugin = m.group(1).strip().lower()
                    local_id = int(m.group(2), 16) & 0x00FFFFFF
                    ru_name = m.group(3).strip()
                    if ru_name:
                        out[f"{plugin}:{local_id:06X}"] = ru_name
    return out


def _parse_plugin_records(
    plugin_path: str,
    strings_by_mod: dict[str, dict[int, str]],
    en_strings_by_mod: dict[str, dict[int, str]] | None = None,
    known_official_nids: set[str] | None = None,
) -> dict[str, Any]:
    """Parse raw NPC_, RELA, and QUST records from a single ESM/ESP file."""
    plugin_name = os.path.basename(plugin_path)
    mod_stem = os.path.splitext(plugin_name)[0].lower()
    str_tbl = strings_by_mod.get(mod_stem, {})
    en_tbl = (en_strings_by_mod or {}).get(mod_stem, {})

    with open(plugin_path, "rb") as fh:
        data = fh.read()

    if len(data) < 24 or data[:4] != b"TES4":
        return {"plugin": plugin_name, "npcs": [], "relas": [], "qusts": []}

    tes4_size, tes4_flags = struct.unpack_from("<II", data, 4)
    localized = bool(tes4_flags & 0x80)
    masters: list[str] = []
    for ssig, sval in _iter_subrecords(data[24 : 24 + tes4_size]):
        if ssig == b"MAST":
            masters.append(sval.rstrip(b"\x00").decode("utf-8", errors="replace"))

    npcs: list[dict[str, Any]] = []
    relas: list[dict[str, Any]] = []
    qusts: list[dict[str, Any]] = []

    def walk(pos: int, end: int) -> None:
        while pos + 24 <= end:
            sig = data[pos : pos + 4]
            size = struct.unpack_from("<I", data, pos + 4)[0]
            if sig == b"GRUP":
                g_end = min(end, pos + size)
                if size >= 24:
                    walk(pos + 24, g_end)
                pos = g_end
                continue

            flags, fid = struct.unpack_from("<II", data, pos + 8)
            rec_start = pos + 24
            rec_end = min(end, rec_start + size)
            pos = rec_end

            if sig not in (b"NPC_", b"RELA", b"QUST"):
                continue

            sub = data[rec_start:rec_end]
            if flags & 0x00040000 and len(sub) >= 4:
                try:
                    sub = zlib.decompress(sub[4:])
                except zlib.error:
                    continue

            if sig == b"NPC_":
                edid = ""
                full = ""
                en_full = ""
                gender = "M"
                is_unique = True
                tplt_nid = ""
                factions: list[str] = []
                for ssig, sval in _iter_subrecords(sub):
                    if ssig == b"EDID":
                        edid = sval.rstrip(b"\x00").decode("utf-8", errors="replace")
                    elif ssig == b"FULL":
                        full = _read_lstring(sval, localized, str_tbl).strip()
                        if localized and len(sval) == 4 and en_tbl:
                            sid = struct.unpack_from("<I", sval, 0)[0]
                            en_full = en_tbl.get(sid, "").strip()
                        elif not localized:
                            en_full = full
                    elif ssig == b"ACBS" and len(sval) >= 4:
                        acbs_flags = struct.unpack_from("<I", sval, 0)[0]
                        gender = "F" if (acbs_flags & 0x01) else "M"
                        is_unique = bool(acbs_flags & 0x20)
                    elif ssig == b"TPLT" and len(sval) == 4:
                        tplt_fid = struct.unpack_from("<I", sval, 0)[0]
                        if tplt_fid:
                            tplt_nid = _canon_fid(tplt_fid, plugin_name, masters)
                    elif ssig == b"SNAM" and len(sval) >= 4:
                        fac_fid = struct.unpack_from("<I", sval, 0)[0]
                        if fac_fid:
                            factions.append(_canon_fid(fac_fid, plugin_name, masters))

                # For non-official mods with compact FormIDs, check own plugin scope before colliding with official IDs
                mod_idx = (fid >> 24) & 0xFF
                local = fid & 0x00FFFFFF
                if (
                    plugin_name.lower() not in OFFICIAL_PLUGINS_LOW
                    and mod_idx == 0
                    and (
                        known_official_nids is None
                        or not masters
                        or f"{masters[0].lower()}:{local:06X}" not in known_official_nids
                    )
                ):
                    nid = f"{plugin_name.lower()}:{local:06X}"
                else:
                    nid = _canon_fid(fid, plugin_name, masters, known_official_nids)

                npcs.append(
                    {
                        "node_id": nid,
                        "plugin": plugin_name,
                        "edid": edid,
                        "full": full,
                        "en_full": en_full,
                        "gender": gender,
                        "is_unique": is_unique,
                        "tplt_nid": tplt_nid,
                        "factions": factions,
                    }
                )

            elif sig == b"RELA":
                edid = ""
                for ssig, sval in _iter_subrecords(sub):
                    if ssig == b"EDID":
                        edid = sval.rstrip(b"\x00").decode("utf-8", errors="replace")
                    elif ssig == b"DATA" and len(sval) >= 12:
                        parent_fid, child_fid, rank_flags = struct.unpack_from("<III", sval, 0)
                        relas.append(
                            {
                                "edge_prefix": f"rela:{plugin_name}:{fid:06X}",
                                "src": _canon_fid(parent_fid, plugin_name, masters, known_official_nids),
                                "dst": _canon_fid(child_fid, plugin_name, masters, known_official_nids),
                                "quest_id": edid or f"RELA_{fid:06X}",
                                "rank": rank_flags & 0xFF,
                            }
                        )

            elif sig == b"QUST":
                edid = ""
                alias_roles: list[tuple[str, str]] = []
                cur_alias_name = ""
                for ssig, sval in _iter_subrecords(sub):
                    if ssig == b"EDID":
                        edid = sval.rstrip(b"\x00").decode("utf-8", errors="replace")
                    elif ssig == b"ALID":
                        cur_alias_name = sval.rstrip(b"\x00").decode("utf-8", errors="replace")
                    elif ssig == b"ALUA" and len(sval) == 4:
                        actor_fid = struct.unpack_from("<I", sval, 0)[0]
                        if actor_fid:
                            actor_id = _canon_fid(actor_fid, plugin_name, masters, known_official_nids)
                            alias_roles.append((actor_id, cur_alias_name or "participant"))
                if len(alias_roles) >= 2:
                    qusts.append(
                        {
                            "quest_id": edid or f"QUST_{fid:06X}",
                            "aliases": alias_roles,
                        }
                    )

    walk(24 + tes4_size, len(data))
    return {"plugin": plugin_name, "npcs": npcs, "relas": relas, "qusts": qusts}


def _emit_quest_and_relation_edges(
    store: EntityGraphStore,
    relas: list[dict[str, Any]],
    qusts: list[dict[str, Any]],
    faction_members: dict[str, list[str]],
) -> dict[str, int]:
    counts = {"relas": 0, "quests": 0, "quest_edges": 0}
    valid_nodes = store.nodes

    for rel in relas:
        if rel["src"] in valid_nodes and rel["dst"] in valid_nodes:
            store.add_bidirectional_edge(
                edge_prefix=rel["edge_prefix"],
                node_a=rel["src"],
                node_b=rel["dst"],
                edge_type="relationship",
                quest_id=rel["quest_id"],
                role_a="parent_relation",
                role_b="child_relation",
                direct_participant=True,
                group_size=2,
                source="esm_rela",
                metadata={"rank": rel["rank"]},
            )
            counts["relas"] += 1

    for q in qusts:
        unique_actors: dict[str, str] = {}
        for aid, role in q["aliases"]:
            if aid in valid_nodes and aid not in unique_actors:
                unique_actors[aid] = role
        actor_items = list(unique_actors.items())
        grp = len(actor_items)
        if grp < 2:
            continue
        counts["quests"] += 1
        qkey = q["quest_id"]
        for i in range(grp):
            aid_a, role_a = actor_items[i]
            for j in range(i + 1, grp):
                aid_b, role_b = actor_items[j]
                store.add_bidirectional_edge(
                    edge_prefix=f"qust:{qkey}",
                    node_a=aid_a,
                    node_b=aid_b,
                    edge_type="quest_participant",
                    quest_id=qkey,
                    role_a=role_a,
                    role_b=role_b,
                    direct_participant=True,
                    group_size=grp,
                    source="esm_qust",
                )
                counts["quest_edges"] += 2

    for fac_id, members in faction_members.items():
        uniq_members = sorted(m for m in set(members) if m in valid_nodes)
        grp = len(uniq_members)
        if 2 <= grp <= 25:
            for i in range(grp):
                for j in range(i + 1, grp):
                    store.add_bidirectional_edge(
                        edge_prefix=f"fac:{fac_id}",
                        node_a=uniq_members[i],
                        node_b=uniq_members[j],
                        edge_type="faction_peer",
                        quest_id="",
                        role_a=fac_id,
                        role_b=fac_id,
                        direct_participant=False,
                        group_size=grp,
                        source="esm_faction",
                    )

    return counts


def _add_custom_quest_edges(store: EntityGraphStore) -> dict[str, int]:
    """Emit explicit quest_participant edges for custom/lore quest chains."""
    added = {"quests": 0, "quest_edges": 0}
    edid_index: dict[str, list[str]] = defaultdict(list)
    for nid, node in store.nodes.items():
        if node.editor_id:
            edid_index[node.editor_id.lower()].append(nid)

    def _pick_by_edid(edid: str) -> str:
        cands = edid_index.get(edid.lower(), [])
        for c in cands:
            if c.startswith("skyrim.esm:"):
                return c
        return cands[0] if cands else ""

    # 1. Grey Lantern story/quest chain (FuraMorrard.esp + Whiterun/Solitude vanilla NPCs)
    gl_participants: list[tuple[str, str]] = [
        ("furamorrard.esp:000800", "fura_morrard"),
        ("furamorrard.esp:000803", "decimus_varro"),
    ]
    for edid, role in (
        ("AngelineMorrard", "angeline_morrard"),
        ("VivienneOnis", "vivienne_onis"),
        ("CaptainAldis", "captain_aldis"),
        ("CommanderCaius", "commander_caius"),
        ("Andurs", "andurs"),
    ):
        nid = _pick_by_edid(edid)
        if nid:
            gl_participants.append((nid, role))

    gl_valid = [(nid, r) for nid, r in gl_participants if nid in store.nodes]
    if len(gl_valid) >= 2:
        added["quests"] += 1
        grp = len(gl_valid)
        for i in range(grp):
            for j in range(i + 1, grp):
                store.add_bidirectional_edge(
                    edge_prefix="qust:GreyLantern",
                    node_a=gl_valid[i][0],
                    node_b=gl_valid[j][0],
                    edge_type="quest_participant",
                    quest_id="GreyLantern",
                    role_a=gl_valid[i][1],
                    role_b=gl_valid[j][1],
                    direct_participant=True,
                    location="Вайтран / Солитьюд",
                    group_size=grp,
                    source="custom_quest_lore",
                )
                added["quest_edges"] += 2

    # 2. SeverActions Imperial Fiscal Levy patrol cohort
    levy_nodes = sorted(
        (nid, node.editor_id or nid)
        for nid, node in store.nodes.items()
        if nid.startswith("severactions.esp:")
    )
    if len(levy_nodes) >= 2:
        added["quests"] += 1
        grp = len(levy_nodes)
        for i in range(grp):
            for j in range(i + 1, grp):
                store.add_bidirectional_edge(
                    edge_prefix="qust:SeverActions_LevyPatrolQuest",
                    node_a=levy_nodes[i][0],
                    node_b=levy_nodes[j][0],
                    edge_type="quest_participant",
                    quest_id="SeverActions_LevyPatrolQuest",
                    role_a=levy_nodes[i][1],
                    role_b=levy_nodes[j][1],
                    direct_participant=True,
                    group_size=grp,
                    source="severactions_esp",
                )
                added["quest_edges"] += 2

    return added


def ingest_plugin(
    store: EntityGraphStore,
    plugin_path: str,
    strings_by_mod: dict[str, dict[int, str]],
    en_strings_by_mod: dict[str, dict[int, str]] | None = None,
) -> dict[str, int]:
    """Parse NPC_, RELA, and QUST records from a single ESM/ESP into EntityGraphStore."""
    parsed = _parse_plugin_records(plugin_path, strings_by_mod, en_strings_by_mod)
    staged: dict[str, dict[str, Any]] = {}
    for rec in parsed["npcs"]:
        staged[rec["node_id"]] = rec

    # Local template resolution within single plugin
    faction_members: dict[str, list[str]] = defaultdict(list)
    npcs_count = 0
    for nid, rec in staged.items():
        full = rec["full"]
        en_full = rec["en_full"]
        gender = rec["gender"]
        factions = list(rec["factions"])
        tptr = rec["tplt_nid"]
        depth = 0
        while not full and tptr and depth < 5:
            trec = staged.get(tptr)
            if not trec:
                break
            full = trec["full"]
            en_full = en_full or trec["en_full"]
            gender = trec["gender"] or gender
            if not factions:
                factions = list(trec["factions"])
            tptr = trec["tplt_nid"]
            depth += 1

        if not full or rec["edid"].startswith(("AudioTemplate", "DEFAULT", "Test")):
            continue
        aliases = [en_full] if (en_full and en_full != full) else []
        node = EntityNode(
            node_id=nid,
            name=full,
            editor_id=rec["edid"],
            gender=gender,
            is_unique=rec["is_unique"],
            is_alive=True,
            factions=factions,
            aliases=aliases,
        )
        store.upsert_node(node)
        npcs_count += 1
        if rec["is_unique"]:
            for fac in factions:
                faction_members[fac].append(nid)

    edge_counts = _emit_quest_and_relation_edges(store, parsed["relas"], parsed["qusts"], faction_members)
    return {"npcs": npcs_count, **edge_counts}


def build_graph(
    *,
    data_dir: str,
    plugins: list[str],
    strings_by_mod: dict[str, dict[int, str]],
    en_strings_by_mod: dict[str, dict[int, str]],
    skyrimnet_db: str,
    output_path: str,
) -> dict[str, Any]:
    """Build complete multigraph across official ESMs + custom quest ESPs + SkyPatcher + runtime DB."""
    store = EntityGraphStore(db_path=output_path)
    skypatcher_ru = _load_skypatcher_ru_names(data_dir)

    # Phase 1: Parse official ESMs first so cross-ESM TPLT inheritance resolves
    official_paths = [p for p in plugins if os.path.basename(p).lower() in OFFICIAL_PLUGINS_LOW]
    custom_paths = [p for p in plugins if os.path.basename(p).lower() not in OFFICIAL_PLUGINS_LOW]

    staged_official: dict[str, dict[str, Any]] = {}
    all_relas: list[dict[str, Any]] = []
    all_qusts: list[dict[str, Any]] = []

    for p in official_paths:
        parsed = _parse_plugin_records(p, strings_by_mod, en_strings_by_mod)
        for rec in parsed["npcs"]:
            nid = rec["node_id"]
            prev = staged_official.get(nid)
            if prev is None:
                staged_official[nid] = rec
            else:
                if rec["full"]:
                    prev["full"] = rec["full"]
                if rec["en_full"]:
                    prev["en_full"] = rec["en_full"]
                if rec["edid"] and not prev["edid"]:
                    prev["edid"] = rec["edid"]
                if rec["factions"]:
                    prev["factions"] = rec["factions"]
                if rec["tplt_nid"] and not prev["tplt_nid"]:
                    prev["tplt_nid"] = rec["tplt_nid"]
                prev["is_unique"] = prev["is_unique"] or rec["is_unique"]
        all_relas.extend(parsed["relas"])
        all_qusts.extend(parsed["qusts"])

    official_nids = set(staged_official.keys())
    faction_members: dict[str, list[str]] = defaultdict(list)
    npcs_count = 0

    for nid, rec in staged_official.items():
        full = rec["full"]
        en_full = rec["en_full"]
        gender = rec["gender"]
        factions = list(rec["factions"])
        tptr = rec["tplt_nid"]
        depth = 0
        while not full and tptr and depth < 5:
            trec = staged_official.get(tptr)
            if not trec:
                break
            full = trec["full"]
            en_full = en_full or trec["en_full"]
            gender = trec["gender"] or gender
            if not factions:
                factions = list(trec["factions"])
            tptr = trec["tplt_nid"]
            depth += 1

        if not full or rec["edid"].startswith(("AudioTemplate", "DEFAULT", "Test")):
            continue

        # Apply SkyPatcher override if any, keeping English BSA in aliases
        ru_name = skypatcher_ru.get(nid, full)
        aliases: list[str] = []
        for al in (en_full, full if full != ru_name else ""):
            if al and al != ru_name and al not in aliases:
                aliases.append(al)

        store.upsert_node(
            EntityNode(
                node_id=nid,
                name=ru_name,
                editor_id=rec["edid"],
                gender=gender,
                is_unique=rec["is_unique"],
                is_alive=True,
                factions=factions,
                aliases=aliases,
            )
        )
        npcs_count += 1
        if rec["is_unique"]:
            for fac in factions:
                faction_members[fac].append(nid)

    # Phase 2: Ingest custom quest ESPs (only keep nodes with Russian display names, plus all their RELA/QUST)
    for p in custom_paths:
        parsed = _parse_plugin_records(p, strings_by_mod, en_strings_by_mod, known_official_nids=official_nids)
        for rec in parsed["npcs"]:
            nid = rec["node_id"]
            if rec["edid"].startswith(("AudioTemplate", "DEFAULT", "Test")):
                continue
            sp_ru = skypatcher_ru.get(nid, "")
            orig_full = rec["full"].strip()
            ru_name = sp_ru or (orig_full if _has_cyrillic(orig_full) else "")
            if not ru_name:
                # Skip unlocalized third-party extras (e.g., CitizensComplete extras / backpacks)
                continue

            aliases: list[str] = []
            if orig_full and orig_full != ru_name:
                aliases.append(orig_full)
            for ca in _CUSTOM_ALIASES.get(nid, []):
                if ca not in aliases and ca != ru_name:
                    aliases.append(ca)

            existing = store.nodes.get(nid)
            if existing:
                new_aliases = list(existing.aliases)
                new_name = existing.name
                for al in aliases:
                    if al not in new_aliases and al != new_name:
                        new_aliases.append(al)
                if not _has_cyrillic(existing.name) and _has_cyrillic(ru_name):
                    if existing.name and existing.name not in new_aliases:
                        new_aliases.append(existing.name)
                    new_name = ru_name
                if new_aliases != existing.aliases or new_name != existing.name:
                    store.upsert_node(
                        EntityNode(
                            node_id=existing.node_id,
                            name=new_name,
                            editor_id=existing.editor_id or rec["edid"],
                            gender=existing.gender,
                            is_unique=existing.is_unique,
                            is_alive=existing.is_alive,
                            location=existing.location or _CUSTOM_LOCATIONS.get(nid, ""),
                            factions=list(existing.factions),
                            aliases=new_aliases,
                            metadata=dict(existing.metadata),
                        )
                    )
            else:
                store.upsert_node(
                    EntityNode(
                        node_id=nid,
                        name=ru_name,
                        editor_id=rec["edid"],
                        gender=rec["gender"],
                        is_unique=rec["is_unique"],
                        is_alive=True,
                        location=_CUSTOM_LOCATIONS.get(nid, ""),
                        factions=list(rec["factions"]),
                        aliases=aliases,
                    )
                )
                npcs_count += 1
                if rec["is_unique"]:
                    for fac in rec["factions"]:
                        faction_members[fac].append(nid)
        all_relas.extend(parsed["relas"])
        all_qusts.extend(parsed["qusts"])

    # Phase 3: Emit RELA, QUST, faction_peer (strictly zero dangling edges), and custom quest chains
    edge_counts = _emit_quest_and_relation_edges(store, all_relas, all_qusts, faction_members)
    custom_q = _add_custom_quest_edges(store)
    edge_counts["quests"] += custom_q["quests"]
    edge_counts["quest_edges"] += custom_q["quest_edges"]

    # Phase 4: Enrich with runtime SkyrimNet DB without clobbering Russian names
    rt_stats = ingest_skyrimnet_db(store, skyrimnet_db)
    store.save_sqlite(output_path)

    return {
        "static_ingest": {"npcs": npcs_count, **edge_counts},
        "runtime_ingest": rt_stats,
        "graph_stats": store.stats(),
        "bsa_string_tables": sorted(strings_by_mod.keys()),
    }


def _canonicalize_runtime_nid(mod: str, lid: int) -> str:
    mod_l = (mod or "skyrim.esm").strip().lower()
    if mod_l in ("skylive_sandbox.esp", "skylivesandbox.esp"):
        if 0x000A01 <= lid <= 0x000BFF:
            return f"skylive_sandbox.esp:{(lid - 0x200):06X}"
        if 0x000801 <= lid <= 0x0009FF:
            return f"skylive_sandbox.esp:{lid:06X}"
        if 0x002001 <= lid <= 0x002FFF:
            return f"skylivesandbox.esp:{(lid - 0x1000):06X}"
        if 0x001001 <= lid <= 0x001FFF:
            return f"skylivesandbox.esp:{lid:06X}"
    return f"{mod_l}:{lid:06X}"


def _load_banished_nids_for_db(db_path: str) -> set[str]:
    ban: set[str] = {"bpufxelzazfollower.esp:0198b7", "skyrim.esm:013363", "skyrim.esm:01b07c"}
    data_dir = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(db_path)))))
    manifest_p = os.path.join(data_dir, "SKSE", "Plugins", "SkyLive", "skylive_sandbox_manifest.json")
    if os.path.isfile(manifest_p):
        try:
            with open(manifest_p, "r", encoding="utf-8") as fh:
                sm = json.load(fh)
            for rr in sm.get("resident_replacements") or []:
                sn = rr.get("stock_npc") if isinstance(rr, dict) else None
                if isinstance(sn, dict) and sn.get("form_key"):
                    ban.add(str(sn["form_key"]).strip().lower())
            for b in sm.get("banish_stock_refs") or []:
                bfk = str(b.get("form_key") if isinstance(b, dict) else b or "").strip().lower()
                if bfk:
                    ban.add(bfk)
        except Exception:
            pass
    return ban


def _resolve_runtime_target_nid(
    store: EntityGraphStore,
    raw_nid: str,
    name: str,
    bio_template: str,
) -> str:
    """Resolve a runtime uuid_mappings row to an existing canonical node_id when appropriate."""
    mapped = _SPECIAL_ACHR_TO_BASE.get(raw_nid.lower(), raw_nid)
    if mapped in store.nodes:
        return mapped
    if mapped.startswith("skylivesandbox.esp:"):
        alt = "skylive_sandbox.esp:" + mapped.split(":", 1)[1]
        if alt in store.nodes:
            return alt
    elif mapped.startswith("skylive_sandbox.esp:"):
        alt = "skylivesandbox.esp:" + mapped.split(":", 1)[1]
        if alt in store.nodes:
            return alt

    if not _GENERIC_BIO_PREFIX_RE.match(bio_template or ""):
        matches = store.resolve_name(name, prefer_unique=True)
        uniq_alive = [m for m in matches if m.is_alive and m.is_unique]
        if len(uniq_alive) == 1:
            return uniq_alive[0].node_id
    return mapped


def ingest_skyrimnet_db(store: EntityGraphStore, db_path: str) -> dict[str, int]:
    """Enrich graph with runtime UUID mappings and recent dialogue/scene events from SkyrimNet DB."""
    if not db_path or not os.path.isfile(db_path):
        return {"uuid_nodes": 0, "runtime_edges": 0}

    stats = {"uuid_nodes": 0, "runtime_edges": 0}
    uuid_to_node: dict[str, str] = {}
    banished_nids = _load_banished_nids_for_db(db_path)

    con = sqlite3.connect(db_path, timeout=10.0)
    try:
        for row in con.execute(
            "SELECT uuid, form_id, actor_name, bio_template_name, mod_file, local_form_id "
            "FROM uuid_mappings WHERE actor_name IS NOT NULL AND actor_name != ''"
        ):
            uuid_val, form_id, raw_name, bio_tpl, mod_file, local_fid = row
            name = (raw_name or "").strip()
            if not name or name.lower() == "unknown":
                continue

            mod = (mod_file or "skyrim.esm").lower()
            lid = int(local_fid) if local_fid is not None else (int(form_id) & 0x00FFFFFF)
            raw_nid = _canonicalize_runtime_nid(mod, lid)
            if raw_nid.lower() in banished_nids:
                continue
            nid = _resolve_runtime_target_nid(store, raw_nid, name, str(bio_tpl or ""))
            if nid.lower() in banished_nids:
                continue
            uuid_str = str(uuid_val)
            uuid_to_node[uuid_str] = nid

            existing = store.nodes.get(nid)
            if existing:
                if not existing.is_alive or existing.metadata.get("banished_by_skylive"):
                    continue
                new_aliases = list(existing.aliases)
                new_name = existing.name
                new_meta = dict(existing.metadata)
                changed = False
                if _has_cyrillic(existing.name):
                    # Preserve canonical Russian display name; add incoming variant to aliases
                    if name != existing.name and name not in new_aliases:
                        new_aliases.append(name)
                        changed = True
                elif _has_cyrillic(name):
                    # Promote Russian display name over Latin-only name
                    if existing.name and existing.name not in new_aliases:
                        new_aliases.append(existing.name)
                    new_name = name
                    changed = True
                elif name != existing.name and name not in new_aliases:
                    new_aliases.append(name)
                    changed = True

                if "skyrimnet_uuid" not in new_meta:
                    new_meta["skyrimnet_uuid"] = uuid_str
                    changed = True
                if changed:
                    store.upsert_node(
                        EntityNode(
                            node_id=existing.node_id,
                            name=new_name,
                            editor_id=existing.editor_id,
                            gender=existing.gender,
                            is_unique=existing.is_unique,
                            is_alive=existing.is_alive,
                            location=existing.location,
                            factions=list(existing.factions),
                            aliases=new_aliases,
                            metadata=new_meta,
                        )
                    )
            else:
                store.upsert_node(
                    EntityNode(
                        node_id=nid,
                        name=name,
                        is_unique=not bool(_GENERIC_BIO_PREFIX_RE.match(str(bio_tpl or ""))),
                        is_alive=True,
                        location=_CUSTOM_LOCATIONS.get(nid, ""),
                        aliases=list(_CUSTOM_ALIASES.get(nid, [])),
                        metadata={"skyrimnet_uuid": uuid_str},
                    )
                )
            stats["uuid_nodes"] += 1

        # Recent runtime dialogue and scene interactions (only between valid existing nodes)
        for row in con.execute(
            "SELECT id, event_type, location, game_time, actor_UUIDs, originating_actor_UUID, target_actor_UUID "
            "FROM events ORDER BY id DESC LIMIT 1500"
        ):
            ev_id, ev_type, loc, game_time, actors_raw, orig_uuid, tgt_uuid = row
            ts = float(game_time or 0.0)
            loc_str = str(loc or "").split(",")[0].strip()

            src_nid = uuid_to_node.get(str(orig_uuid)) if orig_uuid else None
            dst_nid = uuid_to_node.get(str(tgt_uuid)) if tgt_uuid else None
            if src_nid and dst_nid and src_nid != dst_nid and src_nid in store.nodes and dst_nid in store.nodes:
                store.add_bidirectional_edge(
                    edge_prefix=f"rt_dlg:{ev_id}",
                    node_a=src_nid,
                    node_b=dst_nid,
                    edge_type="dialogue_interaction",
                    direct_participant=True,
                    location=loc_str,
                    group_size=2,
                    timestamp=ts,
                    source="skyrimnet_db",
                    metadata={"event_type": ev_type},
                )
                stats["runtime_edges"] += 2
                continue

            if actors_raw and actors_raw != "null":
                try:
                    auuids = json.loads(actors_raw)
                except Exception:
                    auuids = []
                mapped = [
                    uuid_to_node[str(u)]
                    for u in auuids
                    if str(u) in uuid_to_node and uuid_to_node[str(u)] in store.nodes
                ]
                uniq = list(dict.fromkeys(mapped))
                if 2 <= len(uniq) <= 8:
                    for i in range(len(uniq)):
                        for j in range(i + 1, len(uniq)):
                            store.add_bidirectional_edge(
                                edge_prefix=f"rt_scene:{ev_id}",
                                node_a=uniq[i],
                                node_b=uniq[j],
                                edge_type="scene_witness",
                                direct_participant=False,
                                location=loc_str,
                                group_size=len(uniq),
                                timestamp=ts,
                                source="skyrimnet_db",
                            )
                            stats["runtime_edges"] += 2
    finally:
        con.close()

    return stats


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build Typed Property Multigraph SQLite DB from Skyrim plugins")
    parser.add_argument("--data-dir", default="", help="Skyrim Data/ directory")
    parser.add_argument("--plugin", action="append", default=[], help="Explicit ESM/ESP paths")
    parser.add_argument("--bsa", default="", help="Path to Skyrim - Interface.bsa (for localized names)")
    parser.add_argument("--lang", default="russian", help="Localization language inside BSA (default: russian)")
    parser.add_argument("--skyrimnet-db", default="", help="Optional runtime SkyrimNet-*.db for live events")
    parser.add_argument("--output", required=True, help="Output SQLite graph DB path")
    args = parser.parse_args(argv)

    plugins = list(args.plugin)
    if args.data_dir and not plugins:
        data_files = {f.lower(): f for f in os.listdir(args.data_dir)}
        for pat in OFFICIAL_PLUGINS + EXTRA_QUEST_PLUGINS:
            real = data_files.get(pat.lower())
            if real:
                plugins.append(os.path.join(args.data_dir, real))

    if not plugins:
        print("Error: supply --data-dir or --plugin", file=sys.stderr)
        return 2

    bsa_path = args.bsa or (os.path.join(args.data_dir, "Skyrim - Interface.bsa") if args.data_dir else "")
    strings_by_mod = read_bsa_strings(bsa_path, language=args.lang) if bsa_path else {}
    en_strings_by_mod = read_bsa_strings(bsa_path, language="english") if (bsa_path and args.lang.lower() != "english") else {}

    report = build_graph(
        data_dir=args.data_dir,
        plugins=plugins,
        strings_by_mod=strings_by_mod,
        en_strings_by_mod=en_strings_by_mod,
        skyrimnet_db=args.skyrimnet_db,
        output_path=args.output,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
