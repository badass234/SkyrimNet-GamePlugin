#!/usr/bin/env python3
"""SkyLive binary world, road network, faction, and living NPC extractor.

Reads Skyrim.esm + official DLCs + 3DNPC.esp + BSA .STRINGS + SkyPatcher RuNames +
SeverActions road_network.json & labor_curation.json + read-only entity_graph.db,
and emits normalized JSON data files for skylive_core:
  - world_graph.json
  - factions.json
  - npcs.json
"""

from __future__ import annotations

import argparse
import glob
import json
import math
import os
import re
import sqlite3
import struct
import sys
import time
import zlib
from collections import defaultdict, deque
from typing import Any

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
EXTRA_PLUGINS = ("3DNPC.esp",)

SOLSTHEIM_OFFSET_X = 260000.0
SOLSTHEIM_OFFSET_Y = 130000.0

VALID_RACES = {
    "NordRace": "Nord",
    "NordRaceVampire": "Nord",
    "ImperialRace": "Imperial",
    "ImperialRaceVampire": "Imperial",
    "BretonRace": "Breton",
    "BretonRaceVampire": "Breton",
    "RedguardRace": "Redguard",
    "RedguardRaceVampire": "Redguard",
    "DarkElfRace": "Dunmer",
    "DarkElfRaceVampire": "Dunmer",
    "HighElfRace": "Altmer",
    "HighElfRaceVampire": "Altmer",
    "WoodElfRace": "Bosmer",
    "WoodElfRaceVampire": "Bosmer",
    "OrcRace": "Orsimer",
    "OrcRaceVampire": "Orsimer",
    "KhajiitRace": "Khajiit",
    "KhajiitRaceVampire": "Khajiit",
    "ArgonianRace": "Argonian",
    "ArgonianRaceVampire": "Argonian",
    "ElderRace": "Nord",
    "ElderRaceVampire": "Nord",
}

GENERIC_RU_TITLES = {
    "бандит",
    "главарь бандитов",
    "бандит-мародёр",
    "бандит-разбойник",
    "изгой",
    "стражник",
    "имперский солдат",
    "солдат братьев бури",
    "брат бури",
    "некромант",
    "колдун",
    "вампир",
    "наёмник",
    "охотник",
    "горожанин",
    "житель",
    "драугр",
    "скелет",
    "фалмер",
    "талморский юстициар",
    "серебряная рука",
    "дозорный стендарра",
    "крестьянин",
    "шахтёр",
    "пленник",
    "узник",
    "труп",
    "знатная дама",
    "знатный господин",
    "ассассин",
    "посвященный темного братства",
    "медведь-оборотень",
    "дровосек",
    "порабощенный волшебник",
    "курьер",
    "кауриер",
}

GENERIC_EN_TITLES = {
    "bandit",
    "bandit chief",
    "bandit marauder",
    "bandit highwayman",
    "bandit outlaw",
    "bandit plunderer",
    "bandit thug",
    "forsworn",
    "guard",
    "imperial soldier",
    "stormcloak soldier",
    "necromancer",
    "warlock",
    "vampire",
    "mercenary",
    "hunter",
    "farmer",
    "miner",
    "prisoner",
    "corpse",
    "draugr",
    "skeleton",
    "falmer",
    "thalmor justiciar",
    "vigilant of stendarr",
    "citizen",
    "villager",
    "conjurer",
    "mage",
    "reaver",
    "ash spawn",
    "noblewoman",
    "nobleman",
    "assassin",
    "dark brotherhood initiate",
    "werebear",
    "lumberjack",
    "enthralled wizard",
    "courier",
}

_PHRASE_DICT = {
    "gray-wave": "Серая Волна",
    "grey-wave": "Серая Волна",
    "ice-eye": "Ледяной Глаз",
    "stone-fist": "Каменный Кулак",
    "iron-hand": "Железная Рука",
    "black-briar": "Чёрный Вереск",
    "silver-blood": "Серебряная Кровь",
    "battle-born": "Сын Битвы",
    "gray-mane": "Серая Грива",
    "shatter-shield": "Расколотый Щит",
    "snow-shod": "Снежный Башмак",
    "the bold": "Смелый",
    "the elder": "Старший",
    "the younger": "Младший",
    "the wanderer": "Странник",
    "the mad": "Безумный",
    "inn": "Таверна",
    "camp": "Лагерь",
    "fort": "Форт",
    "watchtower": "Сторожевая башня",
    "mine": "Шахта",
    "farm": "Ферма",
    "mill": "Лесопилка",
    "tower": "Башня",
    "cave": "Пещера",
    "ruins": "Руины",
    "keep": "Крепость",
    "cavern": "Грот",
    "redoubt": "Редут",
    "barrow": "Курган",
    "peak": "Пик",
    "point": "Мыс",
    "pass": "Перевал",
    "docks": "Доки",
    "harbor": "Гавань",
    "hold": "Владение",
}

_DIGRAPHS = [
    ("shch", "щ"),
    ("sch", "ш"),
    ("tion", "шн"),
    ("sion", "жн"),
    ("igh", "ай"),
    ("eau", "о"),
    ("ough", "оф"),
    ("ch", "ч"),
    ("sh", "ш"),
    ("th", "т"),
    ("ph", "ф"),
    ("zh", "ж"),
    ("kh", "х"),
    ("ts", "ц"),
    ("qu", "кв"),
    ("ck", "к"),
    ("gh", "г"),
    ("ee", "и"),
    ("oo", "у"),
    ("ea", "и"),
    ("ai", "ай"),
    ("ay", "ей"),
    ("ei", "ей"),
    ("ey", "ей"),
    ("au", "ау"),
    ("ou", "ау"),
    ("ow", "оу"),
    ("oa", "о"),
    ("ya", "я"),
    ("yo", "йо"),
    ("yu", "ю"),
    ("ye", "е"),
    ("ja", "я"),
    ("jo", "йо"),
    ("ju", "ю"),
    ("ae", "э"),
    ("oe", "э"),
]

_SINGLES = {
    "a": "а",
    "b": "б",
    "c": "к",
    "d": "д",
    "e": "е",
    "f": "ф",
    "g": "г",
    "h": "х",
    "i": "и",
    "j": "дж",
    "k": "к",
    "l": "л",
    "m": "м",
    "n": "н",
    "o": "о",
    "p": "п",
    "q": "к",
    "r": "р",
    "s": "с",
    "t": "т",
    "u": "у",
    "v": "в",
    "w": "в",
    "x": "кс",
    "y": "й",
    "z": "з",
}


def has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC_RE.search(text or ""))


def transliterate_word_en_to_ru(word: str) -> str:
    if not word or has_cyrillic(word):
        return word
    w_low = word.lower()
    out: list[str] = []
    i = 0
    n = len(w_low)
    while i < n:
        ch = w_low[i]
        if ch in "'-":
            out.append(ch)
            i += 1
            continue
        if not ("a" <= ch <= "z"):
            out.append(ch)
            i += 1
            continue
        matched = False
        for dg, rep in _DIGRAPHS:
            if w_low.startswith(dg, i):
                out.append(rep)
                i += len(dg)
                matched = True
                break
        if matched:
            continue
        if ch == "c" and i + 1 < n and w_low[i + 1] in ("e", "i", "y"):
            out.append("с")
        elif ch == "e" and i == 0:
            out.append("э")
        elif ch == "y" and i > 0 and (i == n - 1 or w_low[i + 1] not in "aeiou"):
            out.append("и")
        else:
            out.append(_SINGLES.get(ch, ch))
        i += 1
    res = "".join(out)
    if word[0].isupper() and res:
        res = res[0].upper() + res[1:]
    return res


def transliterate_en_to_ru(text: str) -> str:
    if not text or has_cyrillic(text):
        return text
    s = text.strip()
    low = s.lower()
    for en_ph, ru_ph in _PHRASE_DICT.items():
        if en_ph in low:
            idx = low.find(en_ph)
            s = s[:idx] + ru_ph + s[idx + len(en_ph) :]
            low = s.lower()
    tokens = re.split(r"(\s+|[,.:;!?()\"/])", s)
    out = [transliterate_word_en_to_ru(tok) if tok and not tok.isspace() else tok for tok in tokens]
    res = "".join(out)
    if not has_cyrillic(res):
        res = "Безымянный (" + res + ")"
    return res


def parse_strings_blob(blob: bytes) -> dict[int, str]:
    if len(blob) < 8:
        return {}
    count, _ = struct.unpack_from("<II", blob, 0)
    dir_end = 8 + count * 8
    if dir_end > len(blob):
        return {}
    result: dict[int, str] = {}
    for i in range(count):
        str_id, rel_off = struct.unpack_from("<II", blob, 8 + i * 8)
        abs_off = dir_end + rel_off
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
    out: dict[str, dict[int, str]] = {}
    if not os.path.isfile(bsa_path):
        return out
    target_suffix = f"_{language.lower()}.strings"
    fallback_suffix = "_english.strings"
    with open(bsa_path, "rb") as fh:
        hdr = fh.read(36)
        if len(hdr) < 36 or hdr[:4] != b"BSA\x00":
            return out
        _, ver, offset, aflags, folder_cnt, _, _, tot_file_len, _ = struct.unpack("<4sIIIIIIII", hdr)
        default_compressed = bool(aflags & 0x04)
        embedded_names = bool(aflags & 0x100)
        has_dir_names = bool(aflags & 0x01)
        has_file_names = bool(aflags & 0x02)
        if not (has_dir_names and has_file_names):
            return out
        fh.seek(offset)
        folder_fmt = "<QIIQ" if ver >= 105 else "<QII"
        folder_sz = struct.calcsize(folder_fmt)
        folders = [struct.unpack(folder_fmt, fh.read(folder_sz))[1] for _ in range(folder_cnt)]
        entries: list[tuple[str, int, int]] = []
        for f_count in folders:
            dlen = fh.read(1)[0]
            dname = fh.read(dlen).rstrip(b"\x00").decode("latin1")
            file_recs = [struct.unpack("<QII", fh.read(16))[1:] for _ in range(f_count)]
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


def iter_subrecords(sub: bytes):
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


def read_lstring(raw: bytes, localized: bool, str_tbl: dict[int, str], en_tbl: dict[int, str]) -> tuple[str, str]:
    if localized and len(raw) == 4:
        sid = struct.unpack_from("<I", raw, 0)[0]
        if sid == 0:
            return "", ""
        ru = str_tbl.get(sid, "").strip()
        en = en_tbl.get(sid, "").strip()
        return ru or en, en or ru
    raw_s = raw.rstrip(b"\x00")
    try:
        txt = raw_s.decode("utf-8").strip()
    except UnicodeDecodeError:
        txt = raw_s.decode("cp1251", errors="replace").strip()
    return txt, txt


def canon_fid(fid: int, plugin_name: str, masters: list[str]) -> str:
    mod_idx = (fid >> 24) & 0xFF
    local = fid & 0x00FFFFFF
    if mod_idx < len(masters):
        return f"{masters[mod_idx].lower()}:{local:06X}"
    return f"{plugin_name.lower()}:{local:06X}"


def load_skypatcher_ru_names(data_dir: str) -> dict[str, str]:
    out: dict[str, str] = {}
    ini_dir = os.path.join(data_dir, "SKSE", "Plugins", "SkyPatcher", "npc", "SkyrimNet_RuNames")
    if not os.path.isdir(ini_dir):
        return out
    for ini_path in sorted(glob.glob(os.path.join(ini_dir, "*.ini"))):
        with open(ini_path, "r", encoding="utf-8", errors="replace") as fh:
            for line in fh:
                s = line.strip()
                if not s or s.startswith((";", "#")):
                    continue
                m = _SKYPATCHER_RULE_RE.match(s)
                if not m:
                    continue
                plugin = m.group(1).strip().lower()
                local_id = int(m.group(2), 16) & 0x00FFFFFF
                ru_name = m.group(3).strip()
                if ru_name:
                    out[f"{plugin}:{local_id:06X}"] = ru_name
    return out


def load_entity_graph_hints(data_dir: str) -> tuple[dict[str, dict[str, Any]], list[tuple[str, str, str, str]]]:
    """Read Russian names, location hints, and relationship/quest edges from read-only entity_graph.db."""
    db_path = os.path.join(
        data_dir, "SKSE", "Plugins", "SkyrimNet", "tools", "entity-guardrail-proxy", "entity_graph.db"
    )
    node_hints: dict[str, dict[str, Any]] = {}
    edges: list[tuple[str, str, str, str]] = []
    if not os.path.isfile(db_path):
        return node_hints, edges
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        for row in conn.execute("SELECT node_id, name, editor_id, location, is_unique FROM nodes"):
            nid, name, edid, loc, uniq = row
            node_hints[nid.lower()] = {
                "name": name or "",
                "edid": edid or "",
                "location": loc or "",
                "is_unique": bool(uniq),
            }
        for row in conn.execute(
            "SELECT src, dst, edge_type, quest_id FROM edges "
            "WHERE edge_type IN ('relationship', 'quest_participant')"
        ):
            edges.append((row[0].lower(), row[1].lower(), row[2], row[3] or ""))
    finally:
        conn.close()
    return node_hints, edges


def parse_plugin(
    plugin_path: str,
    strings_ru: dict[str, dict[int, str]],
    strings_en: dict[str, dict[int, str]],
    state: dict[str, Any],
) -> None:
    plugin_name = os.path.basename(plugin_path)
    mod_stem = os.path.splitext(plugin_name)[0].lower()
    str_tbl = strings_ru.get(mod_stem, {})
    en_tbl = strings_en.get(mod_stem, {})

    with open(plugin_path, "rb") as fh:
        data = fh.read()

    if len(data) < 24 or data[:4] != b"TES4":
        return

    tes4_size, tes4_flags = struct.unpack_from("<II", data, 4)
    localized = bool(tes4_flags & 0x80)
    masters: list[str] = []
    for ssig, sval in iter_subrecords(data[24 : 24 + tes4_size]):
        if ssig == b"MAST":
            masters.append(sval.rstrip(b"\x00").decode("utf-8", errors="replace"))

    wanted_top = {b"KYWD", b"RACE", b"CLAS", b"FACT", b"LCTN", b"NPC_", b"RELA", b"CELL", b"WRLD"}

    def walk(pos: int, end: int, cur_wrld: str, cur_cell: str) -> None:
        while pos + 24 <= end:
            sig = data[pos : pos + 4]
            size = struct.unpack_from("<I", data, pos + 4)[0]
            if sig == b"GRUP":
                gtype = struct.unpack_from("<I", data, pos + 12)[0]
                lbl = data[pos + 8 : pos + 12]
                g_end = min(end, pos + max(24, size))
                if gtype == 0 and lbl not in wanted_top:
                    pos = g_end
                    continue
                nw, nc = cur_wrld, cur_cell
                if gtype == 1:
                    wfid = struct.unpack_from("<I", lbl, 0)[0]
                    nw = canon_fid(wfid, plugin_name, masters)
                elif gtype in (6, 8, 9, 10) and gtype == 6:
                    cfid = struct.unpack_from("<I", lbl, 0)[0]
                    nc = canon_fid(cfid, plugin_name, masters)
                if size >= 24:
                    walk(pos + 24, g_end, nw, nc)
                pos = g_end
                continue

            flags, fid = struct.unpack_from("<II", data, pos + 8)
            rec_start = pos + 24
            rec_end = min(end, rec_start + size)
            pos = rec_end

            if sig in (b"LAND", b"NAVM", b"PGRE", b"PHZD", b"PMIS", b"PARW", b"PBAR", b"PBEA", b"PCON", b"PFLA"):
                continue
            if sig not in (b"KYWD", b"RACE", b"CLAS", b"FACT", b"LCTN", b"NPC_", b"RELA", b"CELL", b"WRLD", b"REFR", b"ACHR"):
                continue

            sub = data[rec_start:rec_end]
            if flags & 0x00040000 and len(sub) >= 4:
                try:
                    sub = zlib.decompress(sub[4:])
                except zlib.error:
                    continue

            cid = canon_fid(fid, plugin_name, masters)

            if sig == b"KYWD":
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"EDID":
                        state["keywords"][cid] = sval.rstrip(b"\x00").decode("latin1", "replace")
                        break

            elif sig == b"RACE":
                edid = ""
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"EDID":
                        edid = sval.rstrip(b"\x00").decode("latin1", "replace")
                        break
                if edid:
                    state["races"][cid] = edid

            elif sig == b"CLAS":
                edid = ""
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"EDID":
                        edid = sval.rstrip(b"\x00").decode("latin1", "replace")
                        break
                if edid:
                    state["classes"][cid] = edid

            elif sig == b"FACT":
                edid = ""
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"EDID":
                        edid = sval.rstrip(b"\x00").decode("latin1", "replace")
                        break
                if edid:
                    state["factions"][cid] = edid

            elif sig == b"WRLD":
                edid = ""
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"EDID":
                        edid = sval.rstrip(b"\x00").decode("latin1", "replace")
                        break
                if edid:
                    state["wrlds"][cid] = edid

            elif sig == b"LCTN":
                prev = state["locations"].get(
                    cid,
                    {"id": cid, "edid": "", "name_ru": "", "name_en": "", "pnam": "", "mnam": "", "keywords": []},
                )
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"EDID":
                        prev["edid"] = sval.rstrip(b"\x00").decode("latin1", "replace")
                    elif ssig == b"FULL":
                        ru, en = read_lstring(sval, localized, str_tbl, en_tbl)
                        if ru:
                            prev["name_ru"] = ru
                        if en:
                            prev["name_en"] = en
                    elif ssig == b"PNAM" and len(sval) == 4:
                        pfid = struct.unpack_from("<I", sval, 0)[0]
                        if pfid:
                            prev["pnam"] = canon_fid(pfid, plugin_name, masters)
                    elif ssig == b"MNAM" and len(sval) == 4:
                        mfid = struct.unpack_from("<I", sval, 0)[0]
                        if mfid:
                            prev["mnam"] = canon_fid(mfid, plugin_name, masters)
                    elif ssig == b"KWDA":
                        prev["keywords"] = [
                            canon_fid(struct.unpack_from("<I", sval, i)[0], plugin_name, masters)
                            for i in range(0, len(sval) - 3, 4)
                        ]
                state["locations"][cid] = prev

            elif sig == b"CELL":
                xlcn = ""
                grid = None
                edid = ""
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"EDID":
                        edid = sval.rstrip(b"\x00").decode("latin1", "replace")
                    elif ssig == b"XLCN" and len(sval) == 4:
                        lfid = struct.unpack_from("<I", sval, 0)[0]
                        if lfid:
                            xlcn = canon_fid(lfid, plugin_name, masters)
                    elif ssig == b"XCLC" and len(sval) >= 8:
                        gx, gy = struct.unpack_from("<ii", sval, 0)
                        grid = (gx, gy)
                prev = state["cells"].get(cid, {"edid": "", "xlcn": "", "wrld": cur_wrld, "grid": None})
                if edid:
                    prev["edid"] = edid
                if xlcn:
                    prev["xlcn"] = xlcn
                if cur_wrld:
                    prev["wrld"] = cur_wrld
                if grid is not None:
                    prev["grid"] = grid
                state["cells"][cid] = prev

            elif sig == b"REFR":
                base_fid = 0
                pos_xy = None
                full_ru = ""
                full_en = ""
                tnam = None
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"NAME" and len(sval) == 4:
                        base_fid = struct.unpack_from("<I", sval, 0)[0]
                    elif ssig == b"DATA" and len(sval) >= 12:
                        x, y, _ = struct.unpack_from("<fff", sval, 0)
                        pos_xy = (x, y)
                    elif ssig == b"FULL":
                        full_ru, full_en = read_lstring(sval, localized, str_tbl, en_tbl)
                    elif ssig == b"TNAM" and len(sval) >= 2:
                        tnam = struct.unpack_from("<H", sval, 0)[0]
                if pos_xy is not None:
                    base_cid = canon_fid(base_fid, plugin_name, masters) if base_fid else ""
                    state["refrs"][cid] = {
                        "wrld": cur_wrld,
                        "cell": cur_cell,
                        "x": pos_xy[0],
                        "y": pos_xy[1],
                        "base": base_cid,
                        "name_ru": full_ru,
                        "name_en": full_en,
                        "tnam": tnam,
                    }

            elif sig == b"ACHR":
                if flags & 0x800:  # Initially Disabled
                    continue
                base_fid = 0
                pos_xy = None
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"NAME" and len(sval) == 4:
                        base_fid = struct.unpack_from("<I", sval, 0)[0]
                    elif ssig == b"DATA" and len(sval) >= 12:
                        x, y, _ = struct.unpack_from("<fff", sval, 0)
                        pos_xy = (x, y)
                if base_fid:
                    base_cid = canon_fid(base_fid, plugin_name, masters)
                    state["achrs"].append(
                        {
                            "base": base_cid,
                            "wrld": cur_wrld,
                            "cell": cur_cell,
                            "x": pos_xy[0] if pos_xy else None,
                            "y": pos_xy[1] if pos_xy else None,
                        }
                    )

            elif sig == b"NPC_":
                prev = state["npcs"].get(
                    cid,
                    {
                        "id": cid,
                        "plugin": plugin_name,
                        "edid": "",
                        "name_ru": "",
                        "name_en": "",
                        "acbs_flags": 0,
                        "level_raw": 1,
                        "calc_min": 1,
                        "calc_max": 0,
                        "race_cid": "",
                        "class_cid": "",
                        "tplt_cid": "",
                        "factions": [],
                    },
                )
                new_factions: list[str] = []
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"EDID":
                        prev["edid"] = sval.rstrip(b"\x00").decode("latin1", "replace")
                    elif ssig == b"FULL":
                        ru, en = read_lstring(sval, localized, str_tbl, en_tbl)
                        if ru:
                            prev["name_ru"] = ru
                        if en:
                            prev["name_en"] = en
                    elif ssig == b"ACBS" and len(sval) >= 12:
                        acbs_flags, _mag, _stam, lvl_raw, cmin, cmax = struct.unpack_from("<IHHHHH", sval, 0)
                        prev["acbs_flags"] = acbs_flags
                        prev["level_raw"] = lvl_raw
                        prev["calc_min"] = cmin
                        prev["calc_max"] = cmax
                    elif ssig == b"RNAM" and len(sval) == 4:
                        rfid = struct.unpack_from("<I", sval, 0)[0]
                        if rfid:
                            prev["race_cid"] = canon_fid(rfid, plugin_name, masters)
                    elif ssig == b"CNAM" and len(sval) == 4:
                        cfid = struct.unpack_from("<I", sval, 0)[0]
                        if cfid:
                            prev["class_cid"] = canon_fid(cfid, plugin_name, masters)
                    elif ssig == b"TPLT" and len(sval) == 4:
                        tfid = struct.unpack_from("<I", sval, 0)[0]
                        if tfid:
                            prev["tplt_cid"] = canon_fid(tfid, plugin_name, masters)
                    elif ssig == b"SNAM" and len(sval) >= 4:
                        ffid = struct.unpack_from("<I", sval, 0)[0]
                        if ffid:
                            new_factions.append(canon_fid(ffid, plugin_name, masters))
                if new_factions:
                    prev["factions"] = new_factions
                state["npcs"][cid] = prev

            elif sig == b"RELA":
                edid = ""
                for ssig, sval in iter_subrecords(sub):
                    if ssig == b"EDID":
                        edid = sval.rstrip(b"\x00").decode("latin1", "replace")
                    elif ssig == b"DATA" and len(sval) >= 12:
                        p_fid, c_fid, rflags = struct.unpack_from("<III", sval, 0)
                        state["relas"].append(
                            {
                                "src": canon_fid(p_fid, plugin_name, masters),
                                "dst": canon_fid(c_fid, plugin_name, masters),
                                "edid": edid,
                                "rank": rflags & 0xFF,
                            }
                        )

    walk(24 + tes4_size, len(data), "", "")


def build_factions() -> dict[str, Any]:
    factions = [
        {"id": "Hold_Whiterun", "name_ru": "Владение Вайтран", "kind": "hold"},
        {"id": "Hold_Haafingar", "name_ru": "Владение Хаафингар (Солитьюд)", "kind": "hold"},
        {"id": "Hold_Eastmarch", "name_ru": "Владение Истмарк (Виндхельм)", "kind": "hold"},
        {"id": "Hold_Rift", "name_ru": "Владение Рифт (Рифтен)", "kind": "hold"},
        {"id": "Hold_Reach", "name_ru": "Владение Предел (Маркарт)", "kind": "hold"},
        {"id": "Hold_Falkreath", "name_ru": "Владение Фолкрит", "kind": "hold"},
        {"id": "Hold_Pale", "name_ru": "Владение Белый Берег (Данстар)", "kind": "hold"},
        {"id": "Hold_Hjaalmarch", "name_ru": "Владение Хьялмарк (Морфал)", "kind": "hold"},
        {"id": "Hold_Winterhold", "name_ru": "Владение Винтерхолд", "kind": "hold"},
        {"id": "Hold_Solstheim", "name_ru": "Воронья Скала (Солстхейм)", "kind": "hold"},
        {"id": "ImperialLegion", "name_ru": "Имперский легион", "kind": "military"},
        {"id": "Stormcloaks", "name_ru": "Братья Бури", "kind": "military"},
        {"id": "Companions", "name_ru": "Соратники", "kind": "guild"},
        {"id": "CollegeOfWinterhold", "name_ru": "Коллегия Винтерхолда", "kind": "guild"},
        {"id": "ThievesGuild", "name_ru": "Гильдия воров", "kind": "guild"},
        {"id": "DarkBrotherhood", "name_ru": "Тёмное Братство", "kind": "guild"},
        {"id": "Dawnguard", "name_ru": "Стража Рассвета", "kind": "guild"},
        {"id": "SilverHand", "name_ru": "Серебряная рука", "kind": "hostile"},
        {"id": "Thalmor", "name_ru": "Талмор", "kind": "political"},
        {"id": "KhajiitCaravans", "name_ru": "Караваны каджитов", "kind": "trade"},
        {"id": "Mercenaries", "name_ru": "Вольные наёмники", "kind": "civil"},
        {"id": "Citizens", "name_ru": "Вольные жители Скайрима", "kind": "civil"},
        {"id": "Bandits", "name_ru": "Разбойники", "kind": "hostile"},
        {"id": "Forsworn", "name_ru": "Изгои Предела", "kind": "hostile"},
        {"id": "Vampires", "name_ru": "Кланы вампиров", "kind": "hostile"},
        {"id": "Necromancers", "name_ru": "Некроманты и колдуны", "kind": "hostile"},
        {"id": "Dragons", "name_ru": "Драконы", "kind": "hostile"},
        {"id": "Wildlife", "name_ru": "Дикая природа и драугры", "kind": "hostile"},
    ]

    ids = [f["id"] for f in factions]
    holds = {f["id"] for f in factions if f["kind"] == "hold"}
    imperial_holds = {"Hold_Haafingar", "Hold_Reach", "Hold_Falkreath", "Hold_Hjaalmarch", "Hold_Whiterun", "Hold_Solstheim"}
    stormcloak_holds = {"Hold_Eastmarch", "Hold_Rift", "Hold_Pale", "Hold_Winterhold"}
    civil_friendly = holds | {"Companions", "CollegeOfWinterhold", "Dawnguard", "KhajiitCaravans", "Mercenaries", "Citizens"}
    hostile_all = {"Bandits", "Forsworn", "Vampires", "Necromancers", "Dragons", "Wildlife", "SilverHand"}

    relations: list[dict[str, str]] = []
    for i, a in enumerate(ids):
        for j in range(i + 1, len(ids)):
            b = ids[j]
            rel = "Neutral"
            if (a in civil_friendly and b in hostile_all) or (b in civil_friendly and a in hostile_all):
                rel = "Hostile"
            elif (a in {"ImperialLegion", "Stormcloaks"} and b in hostile_all) or (b in {"ImperialLegion", "Stormcloaks"} and a in hostile_all):
                rel = "Hostile"
            elif {a, b} == {"ImperialLegion", "Stormcloaks"}:
                rel = "Hostile"
            elif {a, b} == {"Stormcloaks", "Thalmor"}:
                rel = "Hostile"
            elif {a, b} == {"Companions", "SilverHand"}:
                rel = "Hostile"
            elif {a, b} == {"Dawnguard", "Vampires"}:
                rel = "Hostile"
            elif (a in holds and b in holds) or (a in civil_friendly and b in civil_friendly):
                rel = "Friendly"
            elif (a == "ImperialLegion" and b in imperial_holds) or (b == "ImperialLegion" and a in imperial_holds):
                rel = "Allied"
            elif (a == "Stormcloaks" and b in stormcloak_holds) or (b == "Stormcloaks" and a in stormcloak_holds):
                rel = "Allied"
            elif (a == "Thalmor" and b in hostile_all) or (b == "Thalmor" and a in hostile_all):
                rel = "Hostile"
            elif a in hostile_all and b in hostile_all:
                if "Dragons" in (a, b):
                    rel = "Hostile"
                elif {a, b} in ({"Bandits", "Forsworn"}, {"Bandits", "Vampires"}, {"Forsworn", "Vampires"}):
                    rel = "Hostile"
            if rel != "Neutral":
                relations.append({"a": a, "b": b, "stance": rel})

    return {"factions": factions, "relations": relations}


def infer_hold_faction(edid: str, pnam_chain: list[str], loc_map: dict[str, Any]) -> str:
    tokens = " ".join([edid] + [loc_map.get(p, {}).get("edid", "") for p in pnam_chain]).lower()
    if "solstheim" in tokens or "ravenrock" in tokens or "dlc2" in tokens:
        return "Hold_Solstheim"
    if "whiterun" in tokens or "riverwood" in tokens or "rorikstead" in tokens:
        return "Hold_Whiterun"
    if "haafingar" in tokens or "solitude" in tokens or "dragonbridge" in tokens:
        return "Hold_Haafingar"
    if "eastmarch" in tokens or "windhelm" in tokens or "kynesgrove" in tokens:
        return "Hold_Eastmarch"
    if "rift" in tokens or "riften" in tokens or "ivarstead" in tokens or "shorsstone" in tokens or "dawnguard" in tokens or "hunterhq" in tokens:
        return "Hold_Rift"
    if "reach" in tokens or "markarth" in tokens or "karthwasten" in tokens or "oldhroldan" in tokens:
        return "Hold_Reach"
    if "falkreath" in tokens or "helgen" in tokens:
        return "Hold_Falkreath"
    if "pale" in tokens or "dawnstar" in tokens or "nightgate" in tokens:
        return "Hold_Pale"
    if "hjaalmarch" in tokens or "morthal" in tokens:
        return "Hold_Hjaalmarch"
    if "winterhold" in tokens:
        return "Hold_Winterhold"
    return "Hold_Whiterun"


def hold_by_coordinates(x: float, y: float, is_solstheim: bool) -> str:
    if is_solstheim:
        return "Hold_Solstheim"
    centers = {
        "Hold_Whiterun": (21000.0, -7000.0),
        "Hold_Haafingar": (-65000.0, 102000.0),
        "Hold_Eastmarch": (132000.0, 22000.0),
        "Hold_Rift": (165000.0, -85000.0),
        "Hold_Reach": (-155000.0, 4000.0),
        "Hold_Falkreath": (-25000.0, -85000.0),
        "Hold_Pale": (28000.0, 88000.0),
        "Hold_Hjaalmarch": (-38000.0, 62000.0),
        "Hold_Winterhold": (105000.0, 95000.0),
    }
    return min(centers, key=lambda h: (x - centers[h][0]) ** 2 + (y - centers[h][1]) ** 2)


HOLD_CAPITAL_EDIDS = {
    "whiterunlocation",
    "solitudelocation",
    "windhelmlocation",
    "riftenlocation",
    "markarthlocation",
    "falkreathlocation",
    "dawnstarlocation",
    "morthallocation",
    "winterholdlocation",
    "dlc2ravenrocklocation",
}

TAMRIEL_COORDS_WRLDS = {
    "skyrim.esm:00003C",
    "skyrim.esm:01A26F",  # WhiterunWorld
    "skyrim.esm:037EDF",  # SolitudeWorld
    "skyrim.esm:01691D",  # WindhelmWorld
    "skyrim.esm:016BB4",  # RiftenWorld
    "skyrim.esm:016D71",  # MarkarthWorld
}


def classify_terrain(edid: str, kw_names: set[str], name_en: str) -> str:
    low = edid.lower()
    nlow = name_en.lower()
    if low in HOLD_CAPITAL_EDIDS:
        return "City"
    if "LocTypeCity" in kw_names or "LocTypeHoldCapital" in kw_names:
        return "City"
    if "LocTypeTown" in kw_names or "LocTypeOrcStronghold" in kw_names:
        return "Town"
    if "LocTypeDragonLair" in kw_names:
        return "DragonLair"
    if "LocTypeForswornCamp" in kw_names:
        return "ForswornCamp"
    if "LocTypeBanditCamp" in kw_names:
        return "BanditCamp"
    if "LocTypeVampireLair" in kw_names or "LocTypeWarlockLair" in kw_names:
        return "VampireLair"
    if "LocSetDwarvenRuin" in kw_names or "LocTypeDwarvenAutomatons" in kw_names:
        return "DwarvenRuin"
    if "LocTypeDraugrCrypt" in kw_names or "LocSetNordicRuin" in kw_names or "LocTypeDragonPriestLair" in kw_names:
        return "NordicRuin"
    if "LocTypeMilitaryFort" in kw_names or "LocSetMilitaryFort" in kw_names or "hunterhq" in low:
        return "Fort"
    if "LocTypeMine" in kw_names or "mine" in nlow:
        return "Mine"
    if "LocTypeFarm" in kw_names or "LocTypeLumberMill" in kw_names or "farm" in nlow or "mill" in nlow:
        return "Farm"
    if "LocTypeInn" in kw_names and "LocTypeSettlement" not in kw_names:
        return "Inn"
    if "LocTypeSettlement" in kw_names or "LocTypeHabitation" in kw_names or "LocTypeHabitationHasInn" in kw_names:
        return "Village"
    if "LocTypeMilitaryCamp" in kw_names:
        return "Fort"
    if "LocTypeGiantCamp" in kw_names or "LocTypeAnimalDen" in kw_names or "LocTypeHagravenNest" in kw_names:
        return "BanditCamp"
    if "LocTypeDungeon" in kw_names or "LocTypeClearable" in kw_names:
        return "BanditCamp" if ("camp" in low or "watch" in low or "tower" in low) else "NordicRuin"
    return "Landmark"


def extract_world_graph(state: dict[str, Any], road_network_path: str) -> tuple[dict[str, Any], dict[str, str], dict[str, str]]:
    kw_map = state["keywords"]
    loc_map = state["locations"]
    refrs = state["refrs"]
    cells = state["cells"]

    # Map major city EDIDs to fallback Tamriel MapMarker coordinates in case MNAM sits inside CityWorld
    city_fallback_coords = {
        "whiterunlocation": (19855.0, -7423.0),
        "solitudelocation": (-64943.0, 104648.0),
        "windhelmlocation": (135026.0, 35597.0),
        "riftenlocation": (173415.0, -96600.0),
        "markarthlocation": (-174024.0, 5255.0),
        "falkreathlocation": (-30296.3, -86283.9),
        "dawnstarlocation": (30808.2, 106138.3),
        "morthallocation": (-38639.7, 66734.3),
        "winterholdlocation": (109207.5, 102864.0),
        "dlc1hunterhqlocation": (205000.0, -96000.0),
        "dlc2ravenrocklocation": (30883.7 + SOLSTHEIM_OFFSET_X, 35049.7 + SOLSTHEIM_OFFSET_Y),
    }

    # Build MapMarker name->coords lookup in Tamriel/Solstheim
    marker_coords_by_name: dict[str, tuple[float, float, bool]] = {}
    for _, r in refrs.items():
        if r["base"] == "skyrim.esm:000010" and (r["wrld"] in TAMRIEL_COORDS_WRLDS or r["wrld"] == "dragonborn.esm:000800"):
            is_sol = r["wrld"] == "dragonborn.esm:000800"
            x = r["x"] + (SOLSTHEIM_OFFSET_X if is_sol else 0.0)
            y = r["y"] + (SOLSTHEIM_OFFSET_Y if is_sol else 0.0)
            for key in (r["name_en"].lower(), r["name_ru"].lower()):
                if key:
                    marker_coords_by_name[key] = (x, y, is_sol)

    # Compute exterior CELL average coords per XLCN
    xlcn_cell_coords: dict[str, list[tuple[float, float, bool]]] = defaultdict(list)
    for _, c in cells.items():
        if c["xlcn"] and c["grid"] is not None and (c["wrld"] in TAMRIEL_COORDS_WRLDS or c["wrld"] == "dragonborn.esm:000800"):
            is_sol = c["wrld"] == "dragonborn.esm:000800"
            gx, gy = c["grid"]
            wx = gx * 4096.0 + 2048.0 + (SOLSTHEIM_OFFSET_X if is_sol else 0.0)
            wy = gy * 4096.0 + 2048.0 + (SOLSTHEIM_OFFSET_Y if is_sol else 0.0)
            xlcn_cell_coords[c["xlcn"]].append((wx, wy, is_sol))

    def get_pnam_chain(cid: str) -> list[str]:
        chain = []
        cur = loc_map.get(cid, {}).get("pnam", "")
        seen = {cid}
        while cur and cur not in seen and len(chain) < 8:
            chain.append(cur)
            seen.add(cur)
            cur = loc_map.get(cur, {}).get("pnam", "")
        return chain

    # Identify top-level settlements & standalone locations (fold interiors/sub-shops into parent settlement)
    settlement_kws = {
        "LocTypeCity",
        "LocTypeTown",
        "LocTypeSettlement",
        "LocTypeHoldCapital",
        "LocTypeOrcStronghold",
    }
    interior_fold_kws = {
        "LocTypeHouse",
        "LocTypeStore",
        "LocTypeInn",
        "LocTypeTemple",
        "LocTypeGuild",
        "LocTypeCastle",
        "LocTypeJail",
        "LocTypeBarracks",
        "LocTypePlayerHouse",
        "LocTypeStewardsDwelling",
    }
    hold_edids = {
        "whiterunholdlocation",
        "haafingarholdlocation",
        "eastmarchholdlocation",
        "riftholdlocation",
        "reachholdlocation",
        "falkreathholdlocation",
        "paleholdlocation",
        "hjaalmarchholdlocation",
        "winterholdholdlocation",
        "tamriellocation",
        "dlc2solstheimlocation",
    }

    def kw_set(cid: str) -> set[str]:
        return {kw_map.get(k, "") for k in loc_map.get(cid, {}).get("keywords", []) if kw_map.get(k, "")}

    lctn_to_terrain_edid: dict[str, str] = {}
    standalone_lctns: dict[str, dict[str, Any]] = {}
    folded_children: dict[str, list[str]] = defaultdict(list)

    for cid, loc in loc_map.items():
        edid = loc["edid"]
        low = edid.lower()
        if not edid or low in hold_edids or low.startswith(("test", "cwtest", "dlc1test", "dlc2test", "default")):
            continue
        if not (loc["name_ru"] or loc["name_en"]):
            continue
        kws = kw_set(cid)
        chain = get_pnam_chain(cid)

        # Check if an ancestor (not a hold region) is a City/Town/Settlement/Fort
        parent_settlement = ""
        for p_cid in chain:
            ped = loc_map.get(p_cid, {}).get("edid", "").lower()
            if not ped or ped in hold_edids:
                continue
            pkws = kw_set(p_cid)
            if pkws & settlement_kws or p_cid == "dawnguard.esm:001DB6" or "militaryfort" in " ".join(pkws).lower():
                parent_settlement = p_cid
                break
        if parent_settlement and (kws & interior_fold_kws or not kws or "world" in low or "exterior" in low):
            folded_children[parent_settlement].append(cid)
            continue
        if parent_settlement and not (kws & {"LocTypeFarm", "LocTypeMine", "LocTypeLumberMill", "LocTypeBanditCamp", "LocTypeNordicRuin", "LocSetNordicRuin", "LocSetDwarvenRuin"}):
            folded_children[parent_settlement].append(cid)
            continue
        # Also skip pure dungeon sub-zones whose parent is already a dungeon
        if chain:
            p0 = chain[0]
            p0_ed = loc_map.get(p0, {}).get("edid", "").lower()
            if p0_ed and p0_ed not in hold_edids and any(k in kw_set(p0) for k in ("LocTypeDungeon", "LocSetNordicRuin", "LocSetDwarvenRuin", "LocTypeDraugrCrypt", "LocTypeBanditCamp")):
                folded_children[p0].append(cid)
                continue

        # Determine Tamriel / Solstheim coordinates
        coords = None
        is_sol = "dlc2" in low or any("solstheim" in loc_map.get(p, {}).get("edid", "").lower() for p in chain)
        if low in city_fallback_coords:
            fx, fy = city_fallback_coords[low]
            coords = (fx, fy, "dlc2" in low)
        mnam = loc["mnam"]
        if coords is None and mnam in refrs:
            r = refrs[mnam]
            if r["wrld"] in TAMRIEL_COORDS_WRLDS or r["wrld"] == "dragonborn.esm:000800":
                r_sol = r["wrld"] == "dragonborn.esm:000800"
                coords = (
                    r["x"] + (SOLSTHEIM_OFFSET_X if r_sol else 0.0),
                    r["y"] + (SOLSTHEIM_OFFSET_Y if r_sol else 0.0),
                    r_sol,
                )
        if coords is None:
            for nm_key in (loc["name_en"].lower(), loc["name_ru"].lower()):
                if nm_key and nm_key in marker_coords_by_name:
                    coords = marker_coords_by_name[nm_key]
                    break
        if coords is None and cid in xlcn_cell_coords:
            pts = xlcn_cell_coords[cid]
            ax = sum(p[0] for p in pts) / len(pts)
            ay = sum(p[1] for p in pts) / len(pts)
            coords = (ax, ay, pts[0][2])

        if coords is None:
            continue

        # Ignore pocket realms outside Tamriel/Solstheim bounds unless Solstheim
        x, y, is_sol = coords
        if not is_sol and (abs(x) > 260000.0 or abs(y) > 200000.0):
            continue

        ttype = classify_terrain(edid, kws, loc["name_en"])
        # Skip obscure non-playable landmarks if we want clean strategic hubs unless useful
        if ttype == "Landmark" and not (kws & {"LocTypeShip", "LocTypeShipwreck", "LocTypeGuild", "LocTypeTemple", "LocTypeStandingStone"}):
            # Keep major named landmarks with map markers
            if mnam not in refrs:
                continue

        name_en = loc["name_en"] or edid
        name_ru = loc["name_ru"] or name_en
        if not has_cyrillic(name_ru):
            name_ru = transliterate_en_to_ru(name_ru)

        hold_fid = infer_hold_faction(edid, chain, loc_map)
        if hold_fid == "Hold_Whiterun" and not any("whiterun" in loc_map.get(p, {}).get("edid", "").lower() for p in chain):
            hold_fid = hold_by_coordinates(x, y, is_sol)

        owner_fid = hold_fid
        if ttype == "BanditCamp":
            owner_fid = "Bandits"
        elif ttype == "ForswornCamp":
            owner_fid = "Forsworn"
        elif ttype == "VampireLair":
            owner_fid = "Vampires"
        elif ttype in ("NordicRuin", "DwarvenRuin"):
            owner_fid = "Wildlife"
        elif ttype == "DragonLair":
            owner_fid = "Dragons"
        elif "dawnguard" in low or "hunterhq" in low:
            owner_fid = "Dawnguard"
        elif "thalmor" in low:
            owner_fid = "Thalmor"

        standalone_lctns[cid] = {
            "id": edid,
            "form_key": cid,
            "name_ru": name_ru,
            "name_en": name_en,
            "type": ttype,
            "x": round(x, 1),
            "y": round(y, 1),
            "is_solstheim": is_sol,
            "is_entry_port": False,
            "hold_faction_id": hold_fid,
            "owner_faction_id": owner_fid,
            "sub_locations": [],
        }

    # Attach folded sub-locations and build lctn_to_terrain_edid map
    for cid, terr in standalone_lctns.items():
        lctn_to_terrain_edid[cid] = terr["id"]
        for child_cid in folded_children.get(cid, []):
            lctn_to_terrain_edid[child_cid] = terr["id"]
            child_ed = loc_map.get(child_cid, {}).get("edid", "")
            if child_ed:
                terr["sub_locations"].append(child_ed)

    # Also recursively map any remaining unmapped child LCTN via PNAM
    for cid in loc_map:
        if cid not in lctn_to_terrain_edid:
            for p_cid in get_pnam_chain(cid):
                if p_cid in lctn_to_terrain_edid:
                    lctn_to_terrain_edid[cid] = lctn_to_terrain_edid[p_cid]
                    break

    # Add 8 explicit EntryPort border/dock hubs
    entry_ports = [
        ("Port_SolitudeDocks", "Солитьюдские доки", "Solitude Docks", -60200.0, 111000.0, "Hold_Haafingar", False),
        ("Port_WindhelmDocks", "Виндхельмские доки", "Windhelm Docks", 139000.0, 34500.0, "Hold_Eastmarch", False),
        ("Port_DawnstarHarbor", "Гавань Данстара", "Dawnstar Harbor", 28800.0, 105500.0, "Hold_Pale", False),
        ("Port_RavenRockDocks", "Пристань Вороньей Скалы", "Raven Rock Docks", 14500.0 + SOLSTHEIM_OFFSET_X, 17500.0 + SOLSTHEIM_OFFSET_Y, "Hold_Solstheim", True),
        ("Border_PalePass", "Белый проход (Сиродил)", "Pale Pass Border", 14000.0, -118000.0, "Hold_Falkreath", False),
        ("Border_FalkreathWest", "Западная застава (Хаммерфелл)", "Falkreath Western Pass", -108000.0, -106000.0, "Hold_Falkreath", False),
        ("Border_DunmethPass", "Данметский перевал (Морровинд)", "Dunmeth Pass Border", 186000.0, 15000.0, "Hold_Eastmarch", False),
        ("Border_ReachGate", "Врата Предела (Хай Рок)", "Reach Western Gate", -172000.0, 12000.0, "Hold_Reach", False),
    ]
    existing_ids = {t["id"] for t in standalone_lctns.values()}
    terrains = list(standalone_lctns.values())
    for pid, nru, nen, px, py, hold, is_sol in entry_ports:
        if pid in existing_ids:
            continue
        terrains.append(
            {
                "id": pid,
                "form_key": f"skylive:{pid}",
                "name_ru": nru,
                "name_en": nen,
                "type": "BorderPort",
                "x": px,
                "y": py,
                "is_solstheim": is_sol,
                "is_entry_port": True,
                "hold_faction_id": hold,
                "owner_faction_id": hold,
                "sub_locations": [],
            }
        )

    # Load SeverActions road_network.json & build stitched connected graph
    with open(road_network_path, "r", encoding="utf-8") as fh:
        rn = json.load(fh)

    road_nodes: list[dict[str, Any]] = []
    node_pos: dict[int, tuple[float, float]] = {}
    adj: dict[int, set[int]] = defaultdict(set)
    for n in rn["nodes"]:
        nid = int(n["id"])
        nx, ny = float(n["x"]), float(n["y"])
        road_nodes.append({"id": nid, "x": round(nx, 1), "y": round(ny, 1)})
        node_pos[nid] = (nx, ny)

    edges: list[dict[str, Any]] = []
    edge_seen: set[tuple[int, int]] = set()
    max_node_id = max(node_pos) if node_pos else 0

    def add_road_edge(u: int, v: int, is_bridge: bool = False, is_ferry: bool = False) -> None:
        if u == v:
            return
        a, b = (u, v) if u < v else (v, u)
        if (a, b) in edge_seen:
            return
        edge_seen.add((a, b))
        ux, uy = node_pos[u]
        vx, vy = node_pos[v]
        dist = math.hypot(ux - vx, uy - vy)
        if is_ferry:
            dist = max(45000.0, dist * 0.45)
        elif is_bridge:
            dist *= 1.35
        edges.append({"u": a, "v": b, "dist": round(dist, 1), "is_bridge": is_bridge, "is_ferry": is_ferry})
        adj[a].add(b)
        adj[b].add(a)

    for u_raw, v_raw in rn["edges"]:
        u, v = int(u_raw), int(v_raw)
        if u in node_pos and v in node_pos:
            add_road_edge(u, v, is_bridge=False, is_ferry=False)

    # Add road nodes for Solstheim SmartTerrains and stitch locally
    sol_nodes: list[int] = []
    for t in terrains:
        if t["is_solstheim"]:
            max_node_id += 1
            nid = max_node_id
            road_nodes.append({"id": nid, "x": t["x"], "y": t["y"]})
            node_pos[nid] = (t["x"], t["y"])
            t["anchor_road_node"] = nid
            t["access_distance"] = 0.0
            sol_nodes.append(nid)

    for i, u in enumerate(sol_nodes):
        ux, uy = node_pos[u]
        dists = sorted(((math.hypot(ux - node_pos[v][0], uy - node_pos[v][1]), v) for v in sol_nodes if v != u))
        for _, v in dists[:3]:
            add_road_edge(u, v, is_bridge=False, is_ferry=False)

    # Stitch mainland road components into 1 connected component (excluding Solstheim first)
    mainland_ids = [nid for nid in node_pos if nid not in set(sol_nodes)]

    def get_components(subset_ids: list[int]) -> list[list[int]]:
        vis: set[int] = set()
        comps: list[list[int]] = []
        allowed = set(subset_ids)
        for nid in subset_ids:
            if nid in vis:
                continue
            q = deque([nid])
            vis.add(nid)
            comp = []
            while q:
                cur = q.popleft()
                comp.append(cur)
                for nb in adj[cur]:
                    if nb in allowed and nb not in vis:
                        vis.add(nb)
                        q.append(nb)
            comps.append(comp)
        comps.sort(key=len, reverse=True)
        return comps

    comps = get_components(mainland_ids)
    # Greedily connect every secondary component to the nearest node in the main component
    main_comp = set(comps[0])
    for comp in comps[1:]:
        best = None
        for u in comp:
            ux, uy = node_pos[u]
            for v in main_comp:
                d2 = (ux - node_pos[v][0]) ** 2 + (uy - node_pos[v][1]) ** 2
                if best is None or d2 < best[0]:
                    best = (d2, u, v)
        if best is not None:
            add_road_edge(best[1], best[2], is_bridge=True, is_ferry=False)
            main_comp.update(comp)

    # Snap every mainland SmartTerrain to nearest mainland road node
    windhelm_dock_node = None
    raven_rock_dock_node = None
    for t in terrains:
        if not t["is_solstheim"]:
            tx, ty = t["x"], t["y"]
            best_nid = min(mainland_ids, key=lambda nid: (tx - node_pos[nid][0]) ** 2 + (ty - node_pos[nid][1]) ** 2)
            t["anchor_road_node"] = best_nid
            t["access_distance"] = round(math.hypot(tx - node_pos[best_nid][0], ty - node_pos[best_nid][1]), 1)
        if t["id"] == "Port_WindhelmDocks":
            windhelm_dock_node = t["anchor_road_node"]
        elif t["id"] == "Port_RavenRockDocks":
            raven_rock_dock_node = t["anchor_road_node"]

    # Ensure Solstheim sub-components (if any) are stitched, then connect Windhelm Docks <-> Raven Rock Docks ferry
    if sol_nodes:
        sol_comps = get_components(sol_nodes)
        sol_main = set(sol_comps[0])
        for sc in sol_comps[1:]:
            best = min(
                ((node_pos[u][0] - node_pos[v][0]) ** 2 + (node_pos[u][1] - node_pos[v][1]) ** 2, u, v)
                for u in sc
                for v in sol_main
            )
            add_road_edge(best[1], best[2], is_bridge=True, is_ferry=False)
            sol_main.update(sc)
    if windhelm_dock_node is not None and raven_rock_dock_node is not None:
        add_road_edge(windhelm_dock_node, raven_rock_dock_node, is_bridge=False, is_ferry=True)

    final_comps = get_components(list(node_pos.keys()))
    assert len(final_comps) == 1, f"Expected 1 connected component, got {len(final_comps)}"

    # Build quick lookup of cell_cid -> terrain_id
    cell_to_terrain: dict[str, str] = {}
    for cell_cid, cinfo in cells.items():
        if cinfo["xlcn"] and cinfo["xlcn"] in lctn_to_terrain_edid:
            cell_to_terrain[cell_cid] = lctn_to_terrain_edid[cinfo["xlcn"]]

    terrains.sort(key=lambda t: (not t["is_entry_port"], t["type"], t["id"]))
    world_graph = {
        "road_nodes": road_nodes,
        "road_edges": edges,
        "smart_terrains": terrains,
        "stats": {
            "connected_components": len(final_comps),
            "road_node_count": len(road_nodes),
            "road_edge_count": len(edges),
            "smart_terrain_count": len(terrains),
            "entry_port_count": sum(1 for t in terrains if t["is_entry_port"]),
        },
    }
    return world_graph, lctn_to_terrain_edid, cell_to_terrain


def extract_npcs(
    state: dict[str, Any],
    world_graph: dict[str, Any],
    cell_to_terrain: dict[str, str],
    skypatcher_ru: dict[str, str],
    eg_hints: dict[str, dict[str, Any]],
    eg_edges: list[tuple[str, str, str, str]],
    labor_path: str,
) -> list[dict[str, Any]]:
    races = state["races"]
    classes = state["classes"]
    factions = state["factions"]
    raw_npcs = state["npcs"]
    achrs = state["achrs"]

    terrains = world_graph["smart_terrains"]
    terrain_by_id = {t["id"]: t for t in terrains}
    terrain_by_ru_low = {t["name_ru"].lower(): t["id"] for t in terrains}
    terrain_by_en_low = {t["name_en"].lower(): t["id"] for t in terrains}
    city_fallback_by_hold = {t["hold_faction_id"]: t["id"] for t in terrains if t["type"] == "City"}

    # Placement map: base NPC FormID -> terrain_id
    base_to_terrain: dict[str, str] = {}
    for a in achrs:
        b = a["base"]
        if b in base_to_terrain:
            continue
        if a["cell"] in cell_to_terrain:
            base_to_terrain[b] = cell_to_terrain[a["cell"]]
        elif a["x"] is not None and a["y"] is not None and a["wrld"] in ("skyrim.esm:00003C", "dragonborn.esm:000800"):
            is_sol = a["wrld"] == "dragonborn.esm:000800"
            ax = a["x"] + (SOLSTHEIM_OFFSET_X if is_sol else 0.0)
            ay = a["y"] + (SOLSTHEIM_OFFSET_Y if is_sol else 0.0)
            nearest = min(terrains, key=lambda t: (ax - t["x"]) ** 2 + (ay - t["y"]) ** 2)
            base_to_terrain[b] = nearest["id"]

    # Labor curation lookup
    labor_map: dict[str, dict[str, Any]] = {}
    if os.path.isfile(labor_path):
        with open(labor_path, "r", encoding="utf-8") as fh:
            lc = json.load(fh)
        for row in lc.get("assign", []):
            w = (row.get("worker") or "").strip().lower()
            if w:
                labor_map[w] = row

    def resolve_template(rec: dict[str, Any], field: str) -> Any:
        val = rec.get(field)
        cur = rec
        depth = 0
        while not val and cur.get("tplt_cid") and depth < 6:
            nxt = raw_npcs.get(cur["tplt_cid"])
            if not nxt:
                break
            val = nxt.get(field)
            cur = nxt
            depth += 1
        return val

    CARRIAGE_HOME_MAP = {
        "carriagedriverwhiterun": "WhiterunLocation",
        "carriagedriversolitude": "SolitudeLocation",
        "carriagedriverwindhelm": "WindhelmLocation",
        "carriagedriverriften": "RiftenLocation",
        "carriagedrivermarkarth": "MarkarthLocation",
        "byohcarriagedriver1": "FalkreathLocation",
        "byohcarriagedriver2": "MorthalLocation",
        "byohcarriagedriver3": "DawnstarLocation",
        "dlc1ferrymansolitude": "Port_SolitudeDocks",
        "dlc1ferrymandawnstar": "Port_DawnstarHarbor",
        "dlc1ferrymanwindhelm": "Port_WindhelmDocks",
    }

    def has_real_bandit_faction(fac_edids: str) -> bool:
        return ("banditfaction" in fac_edids or "dlc2bandit" in fac_edids) and "banditally" not in fac_edids and "banditfriend" not in fac_edids

    def infer_macro_faction(edid: str, fac_cids: list[str], home_tid: str, role: str) -> str:
        fac_edids = " ".join(factions.get(f, "") for f in fac_cids).lower()
        ed_low = edid.lower()
        if role == "carriage_driver":
            if home_tid in terrain_by_id:
                return terrain_by_id[home_tid]["hold_faction_id"]
            return "Citizens"
        if "darkbrotherhood" in fac_edids:
            return "DarkBrotherhood"
        if "thievesguild" in fac_edids:
            return "ThievesGuild"
        if "companions" in fac_edids:
            return "Companions"
        if "collegeofwinterhold" in fac_edids:
            return "CollegeOfWinterhold"
        if "dawnguard" in fac_edids or "dlc1hunter" in fac_edids:
            return "Dawnguard"
        if "vampire" in fac_edids:
            return "Vampires"
        if "silverhand" in fac_edids:
            return "SilverHand"
        if "thalmor" in fac_edids:
            return "Thalmor"
        if "khajiitcaravan" in fac_edids:
            return "KhajiitCaravans"
        if "forsworn" in fac_edids:
            return "Forsworn"
        if has_real_bandit_faction(fac_edids):
            return "Bandits"
        if "necromancer" in fac_edids or "warlock" in fac_edids:
            return "Necromancers"
        if "cwimperial" in fac_edids or "imperiallegion" in fac_edids or "legion" in ed_low:
            return "ImperialLegion"
        if "cwsons" in fac_edids or "stormcloak" in fac_edids:
            return "Stormcloaks"
        if role == "mercenary" or (role == "adventurer" and "crimefaction" not in fac_edids):
            return "Mercenaries"
        if home_tid in terrain_by_id:
            owner = terrain_by_id[home_tid]["owner_faction_id"]
            if owner.startswith("Hold_"):
                return owner
        return "Citizens"

    def infer_role_and_arch(edid: str, class_edid: str, fac_cids: list[str], labor_row: dict[str, Any] | None) -> tuple[str, str]:
        fac_edids = " ".join(factions.get(f, "") for f in fac_cids).lower()
        cl = class_edid.lower()
        ed = edid.lower()
        lrole = (labor_row.get("role") or "").lower() if labor_row else ""

        if "carriagedriver" in ed or "ferryman" in ed:
            return "carriage_driver", "Warrior"

        # Determine combat archetype independently from civic role
        arch = "Civilian"
        if "collegeofwinterhold" in fac_edids or any(k in cl for k in ("mage", "wizard", "warlock", "necromancer", "spellsword", "battlemage", "mystic", "witchblade")):
            arch = "Mage"
        elif any(k in cl for k in ("archer", "ranger", "hunter", "marksman")):
            arch = "Archer"
        elif any(k in cl for k in ("thief", "assassin", "rogue", "nightblade")):
            arch = "Rogue"
        elif any(k in cl for k in ("warrior", "barbarian", "knight", "soldier", "guard", "combat")):
            arch = "Warrior"

        if "jarl" in fac_edids or "jarl" in lrole:
            return "jarl_ruler", "Warrior" if arch == "Civilian" else arch
        if "housecarl" in lrole or "housecarl" in ed:
            return "guard", "Warrior"
        if "steward" in lrole or "steward" in fac_edids:
            return "steward", arch
        if "wizard" in lrole or ("court" in lrole and "wizard" in cl):
            return "court_mage", "Mage"
        if "blacksmith" in fac_edids or "smith" in lrole or "smith" in cl:
            return "blacksmith", "Warrior"
        if "innkeeper" in fac_edids or "innkeeper" in lrole or "inn" in cl:
            return "innkeeper", arch
        if "merchant" in fac_edids or "merchant" in lrole or "vendor" in cl or "apothecary" in fac_edids:
            return "merchant", arch
        if "priest" in fac_edids or "priest" in cl or "priest" in lrole:
            return "priest", "Mage"
        if "bard" in fac_edids or "bard" in cl or "bard" in lrole:
            return "bard", "Rogue"
        if "guard" in fac_edids or "guard" in cl or "soldier" in cl:
            return "guard", "Warrior" if arch == "Civilian" else arch
        if has_real_bandit_faction(fac_edids) or "bandit" in cl:
            return "bandit", "Warrior" if arch == "Civilian" else arch
        if "necromancer" in fac_edids:
            return "necromancer", "Mage"
        if "farmer" in fac_edids or "farmer" in cl or "farm" in lrole:
            return "farmer", "Civilian"
        if "miner" in fac_edids or "miner" in cl or "miner" in lrole:
            return "miner", "Civilian"
        if (
            any(k in fac_edids for k in ("hireling", "mercenary", "companions", "thievesguild", "darkbrotherhood", "dawnguard"))
            or any(k in ed for k in ("hireling", "mercenary", "sellsword"))
            or any(k in cl for k in ("mercenary", "assassin", "thief"))
            or "mercenary" in lrole
        ):
            return "mercenary", "Warrior" if arch == "Civilian" else arch
        if (
            "potentialfollower" in fac_edids
            or "currentfollower" in fac_edids
            or "potentialfollower" in ed
            or any(k in cl for k in ("hunter", "scout", "adventurer"))
            or ("3dnpc" in ed and arch in ("Warrior", "Archer", "Mage", "Rogue"))
        ):
            return "adventurer", "Warrior" if arch == "Civilian" else arch
        return "citizen", arch

    extracted: list[dict[str, Any]] = []
    cid_to_idx: dict[str, int] = {}
    name_en_to_cid: dict[str, str] = {}

    for cid, rec in sorted(raw_npcs.items()):
        edid = rec["edid"]
        if not edid:
            continue
        ed_low = edid.lower()
        if ed_low == "player" or ed_low.startswith(("audiotemplate", "default", "test", "lvl", "enc", "duntransmogrify", "mq304lostsoul")):
            continue
        if any(bad in ed_low for bad in ("corpse", "dead", "ghost", "spirit", "mannequin", "skeleton", "draugr", "werebear", "thrall", "wicourier", "lumberjack", "dlc1vq03carriagedriver")):
            continue
        if "enctribal" in ed_low:
            continue

        acbs = rec["acbs_flags"]
        is_female = bool(acbs & 0x01)
        is_unique = bool(acbs & 0x20)
        is_ghost = bool(acbs & 0x00020000)
        is_dead = bool(acbs & 0x00040000)
        if is_ghost or is_dead:
            continue

        race_cid = resolve_template(rec, "race_cid") or rec["race_cid"]
        race_edid = races.get(race_cid, "")
        race_name = VALID_RACES.get(race_edid, "")
        if not race_name:
            continue

        # Must be Unique OR a named placed actor from 3DNPC.esp
        is_3dnpc = cid.startswith("3dnpc.esp:")
        if not is_unique and not (is_3dnpc and cid in base_to_terrain):
            continue

        name_en = (rec["name_en"] or resolve_template(rec, "name_en") or "").strip()
        name_ru = skypatcher_ru.get(cid) or rec["name_ru"] or eg_hints.get(cid, {}).get("name") or ""
        name_ru = name_ru.strip()
        if not name_ru and name_en:
            name_ru = transliterate_en_to_ru(name_en)
        if not name_ru:
            continue

        if name_ru.lower() in GENERIC_RU_TITLES or name_en.lower() in GENERIC_EN_TITLES:
            continue
        if len(name_ru) < 2:
            continue
        if not has_cyrillic(name_ru):
            name_ru = transliterate_en_to_ru(name_ru)

        # Decode ACBS level properly (handling PCLevelMult 0x80 -> strictly 10..20)
        lvl_raw = rec["level_raw"]
        cmin = max(1, rec["calc_min"] or 1)
        cmax = rec["calc_max"] or 0
        if acbs & 0x80:  # PCLevelMult
            mult = max(0.5, lvl_raw / 1000.0)
            level = round(12.0 * mult)
            level = max(cmin, level)
            if cmax >= 10:
                level = min(cmax, level)
            level = max(10, min(20, level))
        else:
            level = max(1, min(65, lvl_raw if lvl_raw > 0 else 4))

        fac_cids = rec["factions"] or (resolve_template(rec, "factions") or [])
        class_cid = rec["class_cid"] or (resolve_template(rec, "class_cid") or "")
        class_edid = classes.get(class_cid, "")
        labor_row = labor_map.get(name_en.lower())

        role, arch = infer_role_and_arch(edid, class_edid, fac_cids, labor_row)

        if role == "bandit":
            level = max(5, min(15, level))
        elif role in ("guard", "guard_captain"):
            level = max(15, min(30, level))
        elif role == "carriage_driver":
            level = max(6, min(14, level))

        # Resolve home_terrain_id
        home_tid = CARRIAGE_HOME_MAP.get(ed_low, "")
        if home_tid and home_tid not in terrain_by_id:
            home_tid = ""
        if not home_tid:
            home_tid = base_to_terrain.get(cid, "")
        if not home_tid and labor_row:
            wp = (labor_row.get("workplace") or "").lower()
            for t in terrains:
                if wp and (wp in t["name_en"].lower() or wp in " ".join(t["sub_locations"]).lower()):
                    home_tid = t["id"]
                    break
        if not home_tid:
            eg_loc = eg_hints.get(cid, {}).get("location", "").lower()
            if eg_loc in terrain_by_ru_low:
                home_tid = terrain_by_ru_low[eg_loc]
            elif eg_loc in terrain_by_en_low:
                home_tid = terrain_by_en_low[eg_loc]
        if not home_tid:
            # Match hold/city prefix in EDID or plugin
            for city_key, tid in (
                ("whiterun", "WhiterunLocation"),
                ("solitude", "SolitudeLocation"),
                ("windhelm", "WindhelmLocation"),
                ("riften", "RiftenLocation"),
                ("markarth", "MarkarthLocation"),
                ("falkreath", "FalkreathLocation"),
                ("dawnstar", "DawnstarLocation"),
                ("morthal", "MorthalLocation"),
                ("winterhold", "WinterholdLocation"),
                ("riverwood", "RiverwoodLocation"),
                ("rorikstead", "RoriksteadLocation"),
                ("ivarstead", "IvarsteadLocation"),
                ("ravenrock", "DLC2RavenRockLocation"),
                ("dlc2", "DLC2RavenRockLocation"),
                ("dawnguard", "DLC1HunterHQLocation"),
            ):
                if city_key in ed_low and tid in terrain_by_id:
                    home_tid = tid
                    break
        if not home_tid:
            home_tid = city_fallback_by_hold.get("Hold_Whiterun", terrains[0]["id"])

        macro_fac = infer_macro_faction(edid, fac_cids, home_tid, role)
        gear_tier = 1
        if level >= 30:
            gear_tier = 4
        elif level >= 18:
            gear_tier = 3
        elif level >= 8 or role in ("guard", "jarl_ruler", "guard_captain", "mercenary", "adventurer"):
            gear_tier = 2

        gold = 25 + level * 7 + (150 if role in ("jarl_ruler", "merchant", "steward") else 0)
        bravery = 0.72 if arch in ("Warrior", "Archer") else (0.55 if arch == "Rogue" else 0.40)
        if role in ("jarl_ruler", "guard", "guard_captain"):
            bravery = 0.80

        uid = len(extracted) + 1
        cid_to_idx[cid] = len(extracted)
        if name_en:
            name_en_to_cid[name_en.lower()] = cid

        extracted.append(
            {
                "uid": uid,
                "form_key": cid,
                "editor_id": edid,
                "name_ru": name_ru,
                "name_en": name_en or edid,
                "race": race_name,
                "gender": "F" if is_female else "M",
                "level": level,
                "gear_tier": gear_tier,
                "gold": gold,
                "bravery": round(bravery, 2),
                "role": role,
                "archetype": arch,
                "faction_id": macro_fac,
                "home_terrain_id": home_tid,
                "current_terrain_id": home_tid,
                "relationships": [],
            }
        )

    # Populate initial social edges from ESM RELA, labor_curation.json, and entity_graph.db
    rel_seen: set[tuple[int, int, str]] = set()

    def add_rel(idx_a: int, idx_b: int, kind: str) -> None:
        if idx_a == idx_b:
            return
        uid_b = extracted[idx_b]["uid"]
        if (idx_a, uid_b, kind) not in rel_seen:
            rel_seen.add((idx_a, uid_b, kind))
            extracted[idx_a]["relationships"].append({"target_uid": uid_b, "kind": kind})

    for rel in state["relas"]:
        ia = cid_to_idx.get(rel["src"])
        ib = cid_to_idx.get(rel["dst"])
        if ia is not None and ib is not None:
            rk = "Family" if ("family" in rel["edid"].lower() or "spouse" in rel["edid"].lower()) else "Friend"
            add_rel(ia, ib, rk)
            add_rel(ib, ia, rk)

    for w_low, row in labor_map.items():
        emp_low = (row.get("employer") or "").strip().lower()
        c_w = name_en_to_cid.get(w_low)
        c_e = name_en_to_cid.get(emp_low)
        if c_w in cid_to_idx and c_e in cid_to_idx:
            add_rel(cid_to_idx[c_w], cid_to_idx[c_e], "Employer")

    for src_id, dst_id, etype, _ in eg_edges:
        ia = cid_to_idx.get(src_id)
        ib = cid_to_idx.get(dst_id)
        if ia is not None and ib is not None and etype == "relationship":
            add_rel(ia, ib, "Friend")

    return extracted


def main() -> int:
    t0 = time.time()
    parser = argparse.ArgumentParser(description="Extract SkyLive world graph, factions, and living NPCs")
    parser.add_argument("--game-data", required=True, help="Path to Skyrim Data/ directory")
    parser.add_argument("--out-dir", required=True, help="Output directory for JSON files")
    args = parser.parse_args()

    data_dir = os.path.abspath(args.game_data)
    out_dir = os.path.abspath(args.out_dir)
    os.makedirs(out_dir, exist_ok=True)

    bsa_path = os.path.join(data_dir, "Skyrim - Interface.bsa")
    strings_ru = read_bsa_strings(bsa_path, "russian")
    strings_en = read_bsa_strings(bsa_path, "english")
    skypatcher_ru = load_skypatcher_ru_names(data_dir)
    eg_hints, eg_edges = load_entity_graph_hints(data_dir)

    state: dict[str, Any] = {
        "keywords": {},
        "races": {},
        "classes": {},
        "factions": {},
        "wrlds": {},
        "locations": {},
        "cells": {},
        "refrs": {},
        "achrs": [],
        "npcs": {},
        "relas": [],
    }

    data_files = {f.lower(): f for f in os.listdir(data_dir)}
    for pname in OFFICIAL_PLUGINS + EXTRA_PLUGINS:
        real = data_files.get(pname.lower())
        if real:
            parse_plugin(os.path.join(data_dir, real), strings_ru, strings_en, state)

    road_path = os.path.join(data_dir, "SKSE", "Plugins", "SeverActions", "road_network.json")
    labor_path = os.path.join(data_dir, "SKSE", "Plugins", "SeverActions", "labor_curation.json")

    world_graph, _, cell_to_terrain = extract_world_graph(state, road_path)
    factions_data = build_factions()
    npcs_data = extract_npcs(
        state, world_graph, cell_to_terrain, skypatcher_ru, eg_hints, eg_edges, labor_path
    )

    with open(os.path.join(out_dir, "world_graph.json"), "w", encoding="utf-8") as fh:
        json.dump(world_graph, fh, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, "factions.json"), "w", encoding="utf-8") as fh:
        json.dump(factions_data, fh, ensure_ascii=False, indent=2)
    with open(os.path.join(out_dir, "npcs.json"), "w", encoding="utf-8") as fh:
        json.dump({"npcs": npcs_data}, fh, ensure_ascii=False, indent=2)

    elapsed = round(time.time() - t0, 2)
    missing_cyr = sum(1 for n in npcs_data if not has_cyrillic(n["name_ru"]))
    bad_lvl = sum(1 for n in npcs_data if n["level"] > 100 or n["level"] < 1)
    print(f"SkyLive world extraction completed in {elapsed}s")
    print(f"  Connected components : {world_graph['stats']['connected_components']}")
    print(f"  Road nodes / edges   : {world_graph['stats']['road_node_count']} / {world_graph['stats']['road_edge_count']}")
    print(f"  SmartTerrains        : {world_graph['stats']['smart_terrain_count']} (EntryPorts: {world_graph['stats']['entry_port_count']})")
    print(f"  Factions / Relations : {len(factions_data['factions'])} / {len(factions_data['relations'])}")
    print(f"  Living Named NPCs    : {len(npcs_data)} (missing Cyrillic: {missing_cyr}, bad level: {bad_lvl})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
