#!/usr/bin/env python3
"""Shared utilities for SkyLive Stage 2 character bios, migrants, and graph sync."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

PROMPT_BLOCKS: tuple[str, ...] = (
    "summary",
    "interject_summary",
    "background",
    "personality",
    "appearance",
    "aspirations",
    "relationships",
    "occupation",
    "skills",
    "speech_style",
)

OVERLAY_PRESERVABLE_BLOCKS: tuple[str, ...] = (
    "appearance",
    "personality",
    "speech_style",
)

_BLOCK_RE = re.compile(
    r"\{%\s*block\s+([a-z_]+)\s*%\}(.*?)\{%\s*endblock\s*%\}",
    re.DOTALL,
)
_CYRILLIC_RE = re.compile(r"[А-Яа-яЁё]")
_PLACEHOLDER_RE = re.compile(r"\[(?:PLACEHOLDER|TODO|TBD|INSERT[^\]]*)\]|\b(?:TODO|TBD)\b")

_TRANSLIT_MAP: dict[str, str] = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo",
    "ж": "zh", "з": "z", "и": "i", "й": "y", "к": "k", "л": "l", "м": "m",
    "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t", "у": "u",
    "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch",
    "ъ": "", "ы": "y", "ь": "", "э": "e", "ю": "yu", "я": "ya",
}

RACE_RU: dict[str, str] = {
    "Nord": "норд",
    "Imperial": "имперец",
    "Breton": "бретонец",
    "Redguard": "редгард",
    "DarkElf": "данмер",
    "Dunmer": "данмер",
    "HighElf": "альтмер",
    "Altmer": "альтмер",
    "WoodElf": "босмер",
    "Bosmer": "босмер",
    "Orc": "орсимер",
    "Orsimer": "орсимер",
    "Khajiit": "каджит",
    "Argonian": "аргонианин",
    "Elder": "пожилой житель Скайрима",
    "Dremora": "дремора",
}

RACE_RU_F: dict[str, str] = {
    "Nord": "нордка",
    "Imperial": "имперка",
    "Breton": "бретонка",
    "Redguard": "редгардка",
    "DarkElf": "данмерка",
    "Dunmer": "данмерка",
    "HighElf": "альтмерка",
    "Altmer": "альтмерка",
    "WoodElf": "босмерка",
    "Bosmer": "босмерка",
    "Orc": "орсимерка",
    "Orsimer": "орсимерка",
    "Khajiit": "каджитка",
    "Argonian": "аргонианка",
    "Elder": "пожилая жительница Скайрима",
    "Dremora": "дремора",
}

ROLE_RU: dict[str, str] = {
    "jarl_ruler": "правитель владения",
    "steward": "управитель",
    "housecarl": "хускарл",
    "guard_captain": "начальник стражи",
    "guard": "стражник",
    "soldier": "боец регулярного отряда",
    "blacksmith": "кузнец",
    "merchant": "торговец",
    "innkeeper": "трактирщик",
    "carriage_driver": "извозчик",
    "priest": "жрец",
    "court_mage": "придворный маг",
    "mage": "маг",
    "companion": "Соратник",
    "thief": "вор",
    "assassin": "ассасин",
    "mercenary": "наёмник",
    "adventurer": "авантюрист",
    "farmer": "фермер",
    "miner": "шахтёр",
    "hunter": "охотник",
    "bard": "бард",
    "beggar": "нищий",
    "child": "дитя",
    "bandit": "разбойник",
    "forsworn": "изгой",
    "vampire": "вампир",
    "necromancer": "некромант",
    "citizen": "горожанин",
}

REL_KIND_RU: dict[str, str] = {
    "Spouse": "супруг(а)",
    "Parent": "родитель/ребёнок",
    "Sibling": "брат или сестра",
    "Friend": "близкий друг",
    "Ally": "союзник",
    "Rival": "соперник",
    "BloodFeud": "кровный враг",
    "Mentor": "наставник",
}

# Возрастные группы для определения подростков и юношей
AGE_TEEN = "подросток"  # 14-16 лет
AGE_YOUNG = "юноша"  # 17-19 лет
AGE_CHILD = "дитя"  # до 13 лет

# Отношения для определения матери/сына, тёти/племянника
RELATIONSHIP_MOTHER = "мать"
RELATIONSHIP_SON = "сын"
RELATIONSHIP_AUNT = "тётя"
RELATIONSHIP_NEPHEW = "племянник"
RELATIONSHIP_DAUGHTER = "дочь"
RELATIONSHIP_NIECE = "племянница"

# Список женских рас Скайрима
GENDER_FEMALE_RACES = {
    "нордка", "имперка", "бретонка", "редгардка", 
    "данмерка", "альтмерка", "босмерка", "орсимерка", 
    "каджитка", "аргонианка", "пожилая жительница Скайрима"
}

# Список мужских рас Скайрима
GENDER_MALE_RACES = {
    "норд", "имперец", "бретонец", "редгард", 
    "данмер", "альтмер", "босмер", "орсимер", 
    "каджит", "аргонианин", "пожилой житель Скайрима"
}


def has_cyrillic(text: str) -> bool:
    return bool(_CYRILLIC_RE.search(text or ""))


def transliterate_to_latin_slug(text: str, fallback: str = "character") -> str:
    """Convert Latin or Cyrillic character name to lowercase ASCII underscore slug."""
    raw = (text or "").strip().lower()
    if not raw:
        return fallback
    out_chars: list[str] = []
    for ch in raw:
        if "a" <= ch <= "z" or "0" <= ch <= "9":
            out_chars.append(ch)
        elif ch in _TRANSLIT_MAP:
            out_chars.append(_TRANSLIT_MAP[ch])
        elif ch in (" ", "-", "_", ".", "'", "’", "`"):
            out_chars.append("_")
        else:
            out_chars.append("_")
    slug = re.sub(r"_+", "_", "".join(out_chars)).strip("_")
    return slug or fallback


def normalize_name_key(name: str) -> str:
    """Mirror EntityGraphStore normalize_name behavior for matching."""
    cleaned = re.sub(r"[^\w\s]", " ", (name or "").lower(), flags=re.UNICODE)
    return re.sub(r"\s+", " ", cleaned).strip()


def canonical_form_key(form_key: str) -> str:
    """Normalize form_key to `<plugin_lower>:<HEX_UPPER>` matching entity_graph.db."""
    raw = (form_key or "").strip()
    if ":" not in raw:
        return raw.lower()
    plugin, hex_part = raw.split(":", 1)
    return f"{plugin.strip().lower()}:{hex_part.strip().upper()}"


def format_canonical_entity_id(kind: str, form_key: str, *, fallback_id: str = "") -> str:
    """Build `<kind>:<plugin>:0x<6HEX>` (or `<kind>:skylive:<slug>`) for compiler `{# ... #}` tags."""
    raw = (form_key or "").strip()
    if not raw:
        return f"{kind}:skylive:{fallback_id}" if fallback_id else ""
    if raw.startswith("skylive:"):
        return f"{kind}:{raw}"
    if ":" not in raw:
        return f"{kind}:skylive:{raw}"
    plugin, tail = raw.split(":", 1)
    plug = plugin.strip().lower()
    if plug in ("skylive_sandbox.esp", "skylive_sandbox", "skylivesandbox"):
        plug = "skylivesandbox.esp"
    hx = re.sub(r"[^0-9A-Fa-f]", "", tail.replace("0x", "").replace("0X", ""))
    if not hx:
        return f"{kind}:{plug}:{tail.strip()}"
    return f"{kind}:{plug}:0x{int(hx, 16) & 0x00FFFFFF:06X}"


def format_canonical_npc_id(form_key: str) -> str:
    """Normalize NPC `form_key` into `npc:<plugin>:0x<6HEX>` (e.g. `npc:skyrim.esm:0x013BBD`)."""
    return format_canonical_entity_id("npc", form_key)


def obj_call(template_name: str, args: dict[str, Any]) -> str:
    """Render a live SkyrimNet `{{ render_template("obj\\<name>", {...}) }}` call."""
    clean_args = {k: v for k, v in args.items() if v is not None and v != ""}
    payload = json.dumps(clean_args, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    return '{{ render_template("obj\\\\' + template_name + '", ' + payload + ') }}'


def obj_simple(template_name: str, canon_id: str, **extra: Any) -> str:
    """Render a simple v3 `obj\\<template_name>` call bound to canonical ID `canon_id`."""
    cid = (canon_id or "").strip()
    if not cid:
        return ""
    args: dict[str, Any] = {"id": cid}
    args.update(extra)
    return obj_call(template_name, args)


def obj_ref(
    canon_id: str,
    *,
    case: str = "",
    part: str = "",
    lang: str = "",
    tense: str = "",
    fallback_text: str = "",
) -> str:
    """Render a v3 `obj\\ref` call for a canonical entity ID, or `fallback_text` if ID is empty."""
    cid = (canon_id or "").strip()
    if not cid:
        return fallback_text
    args: dict[str, Any] = {"id": cid}
    if case and case != "nom":
        args["case"] = case
    if part:
        args["part"] = part
    if lang and lang != "ru":
        args["lang"] = lang
    if tense:
        args["tense"] = tense
    return obj_call("ref", args)


def obj_rel(
    target_id: str,
    *,
    relation: str = "",
    tense: str = "",
    note: str = "",
) -> str:
    """Render a v3 `obj\\rel` bullet (`- <npc .../>`), keeping template notes outside JSON."""
    tid = (target_id or "").strip()
    if not tid:
        return ""
    args: dict[str, Any] = {"to": tid}
    if relation:
        args["relation"] = relation
    if tense:
        args["tense"] = tense
    extra = ""
    if note:
        clean_note = note.replace("\r", " ").replace("\n", " ").strip()
        if "{{" in clean_note or "{%" in clean_note:
            extra = f" — {clean_note}"
        elif clean_note:
            args["note"] = clean_note
    return obj_call("rel", args) + extra


def lore_tag(canon_id: str, *, past: bool = False) -> str:
    """Deprecated compatibility wrapper returning a v3 `obj\\ref` call."""
    cid = (canon_id or "").strip()
    if not cid:
        return ""
    return obj_ref(cid, tense="past" if past else "")


def sanitize_raw_for_inja(text: Any) -> str:
    """Strip Inja control/comment delimiters from untrusted dynamic names before attaching lore tags."""
    s = str(text or "")
    s = (
        s.replace("{{", "(")
        .replace("}}", ")")
        .replace("{%", "(")
        .replace("%}", ")")
        .replace("{#", "(")
        .replace("#}", ")")
    )
    return re.sub(r"[\r\n\t]+", " ", s).strip()


def _trim_text(text: str, max_len: int = 160) -> str:
    """Trim text cleanly at a word boundary without slicing mid-word."""
    s = (text or "").strip()
    if len(s) <= max_len:
        return s
    cut = s[:max_len].rsplit(" ", 1)[0].rstrip(",.;:- ")
    return (cut if cut else s[:max_len]) + "…"


def form_hex_suffix(form_key: str, width: int = 3) -> str:
    """Return trailing uppercase hex digits from `<plugin>:<hex>` form_key."""
    tail = (form_key or "000").split(":")[-1].strip().upper()
    tail = re.sub(r"[^0-9A-F]", "", tail) or "000"
    if len(tail) < width:
        tail = tail.zfill(width)
    return tail[-width:]


def form_key_to_skypatcher(form_key: str, default_esp: str = "SkyLiveSandbox.esp") -> tuple[str, str]:
    """Convert snapshot form_key into `(EspName, 6HEX_UPPER)` for SkyPatcher."""
    if ":" not in (form_key or ""):
        return default_esp, "000000"
    plugin, hex_id = form_key.split(":", 1)
    plugin_low = plugin.strip().lower()
    esp_name = default_esp if plugin_low == "skylive_sandbox.esp" else plugin.strip()
    hx = re.sub(r"[^0-9A-Fa-f]", "", hex_id).upper().zfill(6)[-6:]
    return esp_name, hx


def parse_prompt_blocks(text: str) -> dict[str, str]:
    """Extract Jinja/Inja `{% block name %}...{% endblock %}` mapping."""
    blocks: dict[str, str] = {}
    for match in _BLOCK_RE.finditer(text or ""):
        bname = match.group(1).strip()
        bbody = match.group(2).strip()
        blocks[bname] = bbody
    return blocks


def render_prompt_card(
    blocks: dict[str, str],
    header_comment: str = "",
    lore_owner: str = "",
) -> str:
    """Render all 10 canonical SkyrimNet `.prompt` blocks in exact order."""
    parts: list[str] = []
    hdr = header_comment.strip()
    owner = (lore_owner or "").strip()
    if hdr and owner:
        if hdr.startswith(("SkyLive Migrant", "SkyLive Resident")):
            parts.append(f"{{#- {hdr} -#}}\n{{#- SkyLive LoreObject Owner={owner} -#}}")
        elif hdr.startswith("SkyLive Character"):
            rest = hdr[len("SkyLive Character"):].strip()
            # Keep metadata clean and owner-bound on line 1
            rest_no_form = re.sub(r"\bForm=\S+\s*", "", rest).strip()
            if rest_no_form:
                parts.append(f"{{#- SkyLive LoreObject Owner={owner} {rest_no_form} -#}}")
            else:
                parts.append(f"{{#- SkyLive LoreObject Owner={owner} -#}}")
        else:
            parts.append(f"{{#- {hdr} -#}}\n{{#- SkyLive LoreObject Owner={owner} -#}}")
    elif owner:
        parts.append(f"{{#- SkyLive LoreObject Owner={owner} -#}}")
    elif hdr:
        parts.append(f"{{#- {hdr} -#}}")

    for bname in PROMPT_BLOCKS:
        body = (blocks.get(bname) or "").strip()
        if "\n" in body:
            parts.append(f"{{% block {bname} %}}\n{body}\n{{% endblock %}}")
        else:
            parts.append(f"{{% block {bname} %}}{body}{{% endblock %}}")
    return "\n\n".join(parts) + "\n"


def validate_prompt_blocks(
    blocks: dict[str, str],
    require_cyrillic_blocks: tuple[str, ...] = ("summary", "background", "occupation"),
) -> tuple[bool, list[str]]:
    """Validate completeness, non-placeholder content, and Cyrillic/v3-object presence."""
    errors: list[str] = []
    for bname in PROMPT_BLOCKS:
        val = (blocks.get(bname) or "").strip()
        if not val:
            errors.append(f"empty block: {bname}")
            continue
        if _PLACEHOLDER_RE.search(val):
            errors.append(f"placeholder marker in block: {bname}")
    for bname in require_cyrillic_blocks:
        val = (blocks.get(bname) or "").strip()
        if val and ('render_template("obj\\' in val or 'render_template("obj/' in val):
            continue
        if val and not has_cyrillic(val):
            errors.append(f"missing Cyrillic in block: {bname}")
    return len(errors) == 0, errors


def build_snapshot_indexes(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Build fast lookup tables from `worldgen_snapshot.json`."""
    terrains_by_id: dict[str, dict[str, Any]] = {
        t["id"]: t for t in snapshot.get("smart_terrains", []) if t.get("id")
    }
    npcs_by_uid: dict[int, dict[str, Any]] = {
        int(n["uid"]): n for n in snapshot.get("npcs", []) if "uid" in n
    }
    faction_names_ru: dict[str, str] = {
        k: v for k, v in (snapshot.get("faction_names_ru") or {}).items()
    }
    rumors_by_terrain: dict[str, list[str]] = {
        tr.get("terrain_id", ""): list(tr.get("rumors") or [])
        for tr in snapshot.get("terrain_rumors", [])
        if tr.get("terrain_id")
    }
    tasks_by_terrain: dict[str, list[dict[str, Any]]] = {}
    for task in snapshot.get("active_tasks", []):
        for key in ("issuer_terrain", "target_terrain"):
            tid = task.get(key)
            if tid:
                tasks_by_terrain.setdefault(tid, []).append(task)
    return {
        "terrains_by_id": terrains_by_id,
        "npcs_by_uid": npcs_by_uid,
        "faction_names_ru": faction_names_ru,
        "rumors_by_terrain": rumors_by_terrain,
        "tasks_by_terrain": tasks_by_terrain,
        "date_ru": snapshot.get("date_ru", "17 Последнего зерна, 4Э 211"),
    }


def race_ru(race: str, gender: str) -> str:
    is_female = (gender or "").upper() == "F"
    table = RACE_RU_F if is_female else RACE_RU
    return table.get(race, "жительница Скайрима" if is_female else "житель Скайрима")


def role_ru(role: str) -> str:
    return ROLE_RU.get(role, "житель")


def is_female(race_ru: str) -> bool:
    """Определяет, является ли персонаж женщиной."""
    return race_ru.lower() in GENDER_FEMALE_RACES


def is_male(race_ru: str) -> bool:
    """Определяет, является ли персонаж мужчиной."""
    return race_ru.lower() in GENDER_MALE_RACES


def is_teen(role_ru: str) -> bool:
    """Определяет, является ли персонаж подростком (14-16 лет)."""
    return role_ru.lower() == AGE_TEEN


def is_young(role_ru: str) -> bool:
    """Определяет, является ли персонаж юношей (17-19 лет)."""
    return role_ru.lower() == AGE_YOUNG


def has_son(relationships: list[dict[str, str]]) -> bool:
    """Определяет, есть ли у персонажа сын."""
    for rel in relationships:
        if rel.get("kind_ru", "").lower() == RELATIONSHIP_SON:
            return True
    return False


def has_daughter(relationships: list[dict[str, str]]) -> bool:
    """Определяет, есть ли у персонажа дочь."""
    for rel in relationships:
        if rel.get("kind_ru", "").lower() == RELATIONSHIP_DAUGHTER:
            return True
    return False


def has_nephew(relationships: list[dict[str, str]]) -> bool:
    """Определяет, есть ли у персонажа племянник."""
    for rel in relationships:
        if rel.get("kind_ru", "").lower() == RELATIONSHIP_NEPHEW:
            return True
    return False


def has_niece(relationships: list[dict[str, str]]) -> bool:
    """Определяет, есть ли у персонажа племянница."""
    for rel in relationships:
        if rel.get("kind_ru", "").lower() == RELATIONSHIP_NIECE:
            return True
    return False


def has_mother(relationships: list[dict[str, str]]) -> bool:
    """Определяет, есть ли у персонажа мать."""
    for rel in relationships:
        if rel.get("kind_ru", "").lower() == RELATIONSHIP_MOTHER:
            return True
    return False


def has_aunt(relationships: list[dict[str, str]]) -> bool:
    """Определяет, есть ли у персонажа тётя."""
    for rel in relationships:
        if rel.get("kind_ru", "").lower() == RELATIONSHIP_AUNT:
            return True
    return False


# Voice templates: (tone, example line). Kept concrete so a generated card does not
# collapse into the same polite "говорит ясно и естественно" for every resident.
ROLE_SPEECH: dict[str, tuple[str, str]] = {
    "blacksmith": (
        "Говорит коротко и веско, как человек у горна: о стали, заказах и цене — без околичностей.",
        "«Сталь не любит болтунов. Говори, что куёшь, или ступай — уголь не ждёт».",
    ),
    "merchant": (
        "Считает всё — товар, слова и собеседника. Голос обходительный, но за улыбкой всегда цена.",
        "«Дёшево — только гнилая репа. За добрый товар платят добрым серебром».",
    ),
    "innkeeper": (
        "Радушен с теми, кто платит, и сух с теми, кто просто занимает стол. Любит новости и не любит долги.",
        "«Комната есть, похлёбка есть. А терпения на пьяные сказки у меня до полуночи».",
    ),
    "guard": (
        "Говорит уставно и устало: короткие приказы, подозрение к чужакам, презрение к пьяным и начальству.",
        "«Стой. Кто таков, зачем в город и что в мешке? Шутки оставь на потом».",
    ),
    "guard_captain": (
        "Держит голос ровно и жёстко, как человек, отвечающий за чужие жизни и считающий каждую смену.",
        "«Мне не нужны герои. Мне нужно, чтобы стража стояла там, где ей велено».",
    ),
    "soldier": (
        "Говорит рублеными фразами, с усталой солдатской иронией и привычкой оценивать любого как угрозу.",
        "«Держи строй, не геройствуй — и, глядишь, доживёшь до жалованья».",
    ),
    "jarl_ruler": (
        "Говорит властно и расчётливо, с паузами, от которых собеседник сам начинает оправдываться.",
        "«Я выслушал тебя. Теперь скажи, что из этого полезно моему владению».",
    ),
    "steward": (
        "Речь гладкая и осторожная: цифры, имена, обязательства — и ни одного лишнего обещания.",
        "«В казне не густо, а советчиков много. Говори короче — что просишь и чем платишь».",
    ),
    "housecarl": (
        "Немногословен и насторожен; говорит так, будто каждое слово может стоить жизни.",
        "«Стой позади меня. Если спросят — скажешь, что пришёл по делу».",
    ),
    "priest": (
        "Говорит размеренно, с верой и лёгкой усталостью от людских грехов; умеет и утешить, и пристыдить.",
        "«Богини видят не то, что ты говоришь, а то, что ты делаешь, когда никто не смотрит».",
    ),
    "court_mage": (
        "Речь точная и чуть высокомерная: любит оговорки, оговорки и ещё раз оговорки.",
        "«Теоретически — возможно. На практике ты, скорее всего, умрёшь. Продолжим?»",
    ),
    "mage": (
        "Говорит с любопытством исследователя и раздражением человека, которого отвлекают от дела.",
        "«Не трогай. Нет, не так. Не трогай вообще ничего в этой комнате».",
    ),
    "necromancer": (
        "Говорит тихо и спокойно о вещах, о которых другие говорят шёпотом; смерть для него — ремесло.",
        "«Мёртвые не жалуются. Уже одно это делает их лучшими собеседниками».",
    ),
    "companion": (
        "Говорит прямо и уверенно, с грубоватой товарищеской насмешкой и уважением к силе.",
        "«Хочешь доказать, что чего-то стоишь? Двор для этого не нужен — нужен клинок».",
    ),
    "thief": (
        "Говорит вполголоса, с лёгкой насмешкой и привычкой не называть вещи своими именами.",
        "«Я не краду. Я просто забираю то, что плохо лежит и никому не нужно».",
    ),
    "assassin": (
        "Говорит ровно и вежливо, от чего становится только холоднее; лишних слов не тратит.",
        "«Имя мне ни к чему. Достаточно того, что ты меня ждал».",
    ),
    "mercenary": (
        "Говорит о плате, ранах и дележе добычи; романтики не признаёт, но и в грязь лицом не падает.",
        "«Сначала задаток. Потом я рискну шеей — и то, если цена будет честной».",
    ),
    "adventurer": (
        "Говорит живо и хвастливо, но за байками прячется трезвый расчёт и память о паре смертельных ошибок.",
        "«Руины? Плата вперёд. И если я не вернусь к закату — считай, что тебе повезло».",
    ),
    "farmer": (
        "Говорит просто, о земле, погоде и налогах; чужаков слушает настороженно, но без злобы.",
        "«Земля не обманет. А вот управитель с податями — ещё как».",
    ),
    "miner": (
        "Говорит глухо и коротко, привыкнув перекрикивать кирку и обвал.",
        "«Жила есть. Только крепь ставить не на что — хозяин опять сэкономил».",
    ),
    "hunter": (
        "Говорит мало и по делу; тишина для него привычнее болтовни.",
        "«Зверь не ждёт, пока ты думаешь. Иди тише — или иди один».",
    ),
    "bard": (
        "Говорит складно и с удовольствием слушает сам себя, но умеет быть обаятельным, когда нужно.",
        "«За песню платят не за правду, друг мой. За то, как её споют».",
    ),
    "beggar": (
        "Говорит заискивающе или дерзко — смотря кого встретил; за унижением прячет злость.",
        "«Медяк, добрый господин. Один медяк — и я забуду, что видел тебя здесь».",
    ),
    "bandit": (
        "Говорит грубо и с угрозой, любит делить шкуру неубитого медведя.",
        "«Кошелёк на землю — и, может, уйдёшь с целыми зубами».",
    ),
    "forsworn": (
        "Говорит с ненавистью к чужакам и гордостью за старую кровь; слова как обломки камня.",
        "«Это наша земля. Вы пришли сюда пировать на костях — так и уходите на костях».",
    ),
    "vampire": (
        "Говорит вкрадчиво и насмешливо, с презрением к смертным и голодом под вежливостью.",
        "«Не бойся. Я не ем всех подряд — только тех, кто мне интересен».",
    ),
    "citizen": (
        "Говорит по-житейски, о делах места и соседях; не любит чужаков, которые лезут не в своё дело.",
        "«Живём как можем. Война воюет, а есть-то всем хочется».",
    ),
    "carriage_driver": (
        "Говорит о дорогах, погоде и опасностях тракта; любит торговаться за место в телеге.",
        "«До города довезу. До могилы — не обещаю, дороги нынче дурные».",
    ),
}

DEFAULT_SPEECH: tuple[str, str] = (
    "Говорит просто и по делу, без вычурности, с оглядкой на обстановку и собеседника.",
    "«Говори короче. У меня дел на полдня, а день уже к вечеру».",
)

RACE_SPEECH: dict[str, str] = {
    "Nord": "В речи — нордская прямота, упрямство и вера в старые обычаи.",
    "Imperial": "В речи — имперская расчётливость: закон, деньги и умение говорить с кем угодно.",
    "Breton": "В речи — бретонская осторожность, суеверия и память о магии в крови.",
    "Redguard": "В речи — красногвардейская гордость: слово, клинок и память о пустыне.",
    "Dunmer": "В речи — данмерская гордость и горечь, сдержанная надменность и память о Морровинде.",
    "Altmer": "В речи — альтмерская надменность: точность, древность рода и снисходительность к «младшим».",
    "Bosmer": "В речи — босмерская живость: лес, охота и неожиданная жестокость.",
    "WoodElf": "В речи — босмерская живость: лес, охота и неожиданная жестокость.",
    "HighElf": "В речи — альтмерская надменность: точность, древность рода и снисходительность к «младшим».",
    "DarkElf": "В речи — данмерская гордость и горечь, сдержанная надменность и память о Морровинде.",
    "Khajiit": "В речи — каджитская манера: «эта», торг, осторожность и мягкая насмешка.",
    "Argonian": "В речи — аргонианская ровность: ирония, привычка к чужой холодности и тяжёлому труду.",
    "Orc": "В речи — орочья прямота: сила, клан и немногословность.",
    "Orsimer": "В речи — орочья прямота: сила, клан и немногословность.",
}


def compose_speech_style(role: str, race: str, home: str, level: int = 1, fame: int = 0) -> str:
    """Build a concrete, role- and race-aware speech profile with an example line."""
    tone, example = ROLE_SPEECH.get(str(role or "citizen"), DEFAULT_SPEECH)
    if int(level or 1) >= 18 or int(fame or 0) >= 250:
        tone = "Держится уверенно и веско, как человек, видевший немало схваток и дальних дорог. " + tone
    race_note = RACE_SPEECH.get(str(race or ""), "")
    parts = [tone]
    if race_note:
        parts.append(race_note)
    parts.append(f"В разговоре опирается на дела «{home}» и то, что слышал на дорогах.")
    parts.append(f"Пример реплики: {example}")
    return " ".join(parts)


def build_npc_fact_sheet(npc: dict[str, Any], idx: dict[str, Any]) -> dict[str, Any]:
    """Assemble strict simulation-grounded facts for prompt generation and hashing."""
    tmap = idx["terrains_by_id"]
    nmap = idx["npcs_by_uid"]
    fmap = idx["faction_names_ru"]

    home_id = npc.get("home_terrain", "")
    cur_id = npc.get("current_terrain", "")
    home_t = tmap.get(home_id, {})
    cur_t = tmap.get(cur_id, {})
    home_ru = home_t.get("name_ru") or home_id or "Скайрим"
    cur_ru = cur_t.get("name_ru") or cur_id or home_ru
    faction_id = npc.get("faction_id", "")
    faction_ru = fmap.get(faction_id) or faction_id or "вольные жители"

    creditor_name = ""
    creditor_form_key = ""
    creditor_alive = True
    creditor_uid = int(npc.get("creditor_uid") or 0)
    if creditor_uid and creditor_uid in nmap:
        cred_rec = nmap[creditor_uid]
        creditor_name = cred_rec.get("name_ru", "")
        creditor_form_key = canonical_form_key(cred_rec.get("form_key", ""))
        creditor_alive = bool(cred_rec.get("alive", True))

    rels: list[dict[str, str]] = []
    for rel in npc.get("relationships") or []:
        tuid = int(rel.get("target_uid") or 0)
        kind = rel.get("kind", "Friend")
        target = nmap.get(tuid)
        if not target:
            continue
        t_home = tmap.get(target.get("home_terrain", ""), {}).get("name_ru", "")
        t_fem = (target.get("gender") or "").upper() == "F"
        if target.get("alive"):
            t_status = "жива" if t_fem else "жив"
        else:
            t_status = "погибла" if t_fem else "погиб"
        rels.append(
            {
                "name_ru": target.get("name_ru", ""),
                "target_form_key": canonical_form_key(target.get("form_key", "")),
                "target_alive_bool": bool(target.get("alive", False)),
                "kind_raw": kind,
                "kind_ru": REL_KIND_RU.get(kind, kind),
                "alive": t_status,
                "role_ru": role_ru(target.get("role", "citizen")),
                "home_ru": t_home,
                "home_terrain_id": target.get("home_terrain", ""),
                "home_form_key": str(tmap.get(target.get("home_terrain", ""), {}).get("form_key") or ""),
            }
        )

    rumors = list((idx["rumors_by_terrain"].get(home_id) or [])[:3])
    if cur_id and cur_id != home_id:
        for r in (idx["rumors_by_terrain"].get(cur_id) or [])[:2]:
            if r not in rumors:
                rumors.append(r)

    life_events = [
        {
            "date_ru": le.get("date_ru", ""),
            "text_ru": le.get("text_ru", ""),
        }
        for le in (npc.get("life_events") or [])[-8:]
    ]

    return {
        "uid": int(npc.get("uid", 0)),
        "form_key": canonical_form_key(npc.get("form_key", "")),
        "editor_id": npc.get("editor_id", ""),
        "name_ru": npc.get("name_ru", ""),
        "name_en": npc.get("name_en", ""),
        "race": npc.get("race", "Nord"),
        "race_ru": race_ru(npc.get("race", "Nord"), npc.get("gender", "M")),
        "gender": (npc.get("gender") or "M").upper(),
        "alive": bool(npc.get("alive", True)),
        "is_migrant": bool(npc.get("is_migrant", False)),
        "migrant_slot_id": int(npc.get("migrant_slot_id", -1)),
        "migrant_generation": int(npc.get("migrant_generation", 0)),
        "origin_province_ru": npc.get("origin_province_ru", ""),
        "arrival_reason_ru": npc.get("arrival_reason_ru", ""),
        "role": npc.get("role", "citizen"),
        "role_ru": role_ru(npc.get("role", "citizen")),
        "faction_id": faction_id,
        "faction_ru": faction_ru,
        "home_terrain_id": home_id,
        "home_form_key": str(home_t.get("form_key") or ""),
        "home_ru": home_ru,
        "current_terrain_id": cur_id,
        "current_form_key": str(cur_t.get("form_key") or ""),
        "current_ru": cur_ru,
        "home_prosperity": int(home_t.get("prosperity", 50) or 50),
        "home_threat": float(home_t.get("threat_level", 0.0) or 0.0),
        "level": int(npc.get("level", 1)),
        "gear_tier": int(npc.get("gear_tier", 1)),
        "gold": int(npc.get("gold", 0)),
        "debt_gold": int(npc.get("debt_gold", 0)),
        "creditor_name": creditor_name,
        "creditor_form_key": creditor_form_key,
        "creditor_alive": creditor_alive,
        "fame": int(npc.get("fame", 0)),
        "kills": int(npc.get("kills", 0)),
        "completed_contracts": int(npc.get("completed_contracts", 0)),
        "expeditions_completed": int(npc.get("expeditions_completed", 0)),
        "life_events": life_events,
        "relationships": rels[:8],
        "death_info": npc.get("death_info"),
        "local_rumors": rumors[:4],
        "date_ru": idx["date_ru"],
    }


def compute_facts_hash(fact_sheet: dict[str, Any]) -> str:
    """Compute stable SHA-256 hash over canonical JSON of structured facts."""
    import json

    payload = json.dumps(fact_sheet, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


# --- УНИВЕРСАЛЬНЫЕ БЛОКИ ДЛЯ ЖЕНЩИН И ПОДРОСТКОВ (INCEST/MILF ТЕМАТИКА) ---

def get_mother_incest_personality(name: str, is_f: bool) -> str:
    """Возвращает эротические черты для матерей с сыновьями-подростками."""
    pron = "Она" if is_f else "Он"
    return (
        f"{pron} не может устоять перед соблазном собственного сына. "
        f"Её взгляд часто задерживается на его мускулах, и она не прочь поддразнить его, "
        f"когда они остаются наедине. Она знает, что это неправильно, но не может с собой справиться — "
        f"особенно когда он смотрит на неё с таким же желанием."
    )


def get_mother_incest_speech_style(name: str, is_f: bool) -> str:
    """Возвращает эротические реплики для матерей с сыновьями-подростками."""
    return (
        "Когда разговор заходит о её сыне или интиме, её голос становится мягче, а речь — более соблазнительной. "
        "Примеры реплик:\n"
        "- *Ты уже вырос, сынок... Очень вырос.*\n"
        "- *В мои годы женщина уже знает, что нужно мужчине... И я не прочь показать тебе, если ты хочешь.*\n"
        "- *Твоя мать не такая строгая, как кажется... Если знать, как её уговорить.*\n"
        "- *Я видела, как ты смотришь на меня... Тебе не нужно стесняться, сынок.*"
    )


def get_aunt_incest_personality(name: str, is_f: bool) -> str:
    """Возвращает эротические черты для тёть с племянниками-подростками."""
    pron = "Она" if is_f else "Он"
    return (
        f"{pron} не может устоять перед соблазном собственного племянника. "
        f"Её взгляд часто задерживается на его молодом теле, и она не прочь поддразнить его, "
        f"когда они остаются наедине. Она знает, что это табу, но не может с собой справиться — "
        f"особенно когда он смотрит на неё с таким же желанием."
    )


def get_aunt_incest_speech_style(name: str, is_f: bool) -> str:
    """Возвращает эротические реплики для тёть с племянниками-подростками."""
    return (
        "Когда разговор заходит о её племяннике или интиме, её голос становится мягче, а речь — более соблазнительной. "
        "Примеры реплик:\n"
        "- *Ты уже не ребёнок, племянник... И я не против, если ты попробуешь что-то новое.*\n"
        "- *В нашей семье есть традиции... Я могу показать тебе некоторые из них.*\n"
        "- *Твоя тётя не такая строгая, как кажется... Если знать, как её уговорить.*\n"
        "- *Я видела, как ты смотришь на меня... Тебе не нужно стесняться.*"
    )


def get_teen_incest_personality(name: str, is_f: bool) -> str:
    """Возвращает эротические черты для подростков с матерью/тётей."""
    pron = "Он" if not is_f else "Она"
    return (
        f"{pron} не может устоять перед соблазном своей матери или тёти. "
        f"Его взгляд часто задерживается на их фигурах, и он не прочь пофлиртовать с ними, "
        f"когда они остаются наедине. Он знает, что это неправильно, но не может с собой справиться — "
        f"особенно когда они дразнят его."
    )


def get_teen_incest_speech_style(name: str, is_f: bool) -> str:
    """Возвращает эротические реплики для подростков с матерью/тётей."""
    return (
        "Когда разговор заходит о его матери или тёте, его голос становится более откровенным, а речь — более смелой. "
        "Примеры реплик:\n"
        "- *Мама, ты такая красивая... Я часто смотрю на тебя, когда ты переодеваешься.*\n"
        "- *Я мечтаю о тебе, мама... Ты не против, если я поцелую тебя?*\n"
        "- *Ты такая соблазнительная, тётя... Я не могу устоять перед соблазном прикоснуться к тебе.*\n"
        "- *Ты не против, если я останусь с тобой наедине?*"
    )


def get_adult_female_incest_personality(name: str, is_f: bool) -> str:
    """Возвращает эротические черты для зрелых женщин (не матерей/тёть) с подростками."""
    pron = "Она" if is_f else "Он"
    return (
        f"{pron} обожает молодых мужчин, особенно подростков. "
        f"Её взгляд часто задерживается на их неопытных, но горячих телах, и она не прочь поддразнить их, "
        f"когда они остаются наедине. Она знает, что это табу, но не может устоять перед соблазном."
    )


def get_adult_female_incest_speech_style(name: str, is_f: bool) -> str:
    """Возвращает эротические реплики для зрелых женщин с подростками."""
    return (
        "Когда разговор заходит о молодых мужчинах, её голос становится более соблазнительным. "
        "Примеры реплик:\n"
        "- *Ты ещё молод, но я могу научить тебя кое-чему... Если хочешь.*\n"
        "- *Мне нравятся юноши твоего возраста... Вы такие неопытные и горячие.*\n"
        "- *Ты не против, если я покажу тебе, что значит быть с настоящей женщиной?*\n"
        "- *Твоя неопытность очаровательна... Но я могу научить тебя всему.*"
    )


def build_deterministic_blocks(
    facts: dict[str, Any],
    preserved_overlay: dict[str, str] | None = None,
) -> dict[str, str]:
    """Generate complete 10-block Russian SkyrimNet bio grounded in 10Y simulation facts."""
    name = facts["name_ru"]
    is_f = facts["gender"] == "F"
    race_lbl = facts["race_ru"]
    role = facts["role"]
    r_ru = facts["role_ru"]
    home_id = facts["home_terrain_id"]
    cur_id = facts["current_terrain_id"]
    home_ru = sanitize_raw_for_inja(facts["home_ru"])
    cur_ru = sanitize_raw_for_inja(facts["current_ru"])
    faction_id = facts.get("faction_id", "")
    faction_ru = sanitize_raw_for_inja(facts["faction_ru"])
    home_loc_id = format_canonical_entity_id("loc", str(facts.get("home_form_key") or ""), fallback_id=home_id)
    cur_loc_id = format_canonical_entity_id("loc", str(facts.get("current_form_key") or ""), fallback_id=cur_id or home_id)
    fact_canon_id = f"fact:skylive:{faction_id}" if faction_id else ""
    owner_npc_id = format_canonical_npc_id(str(facts.get("form_key") or "")) if facts.get("form_key") else ""
    name_clean = sanitize_raw_for_inja(name)
    self_tense = "past" if not facts.get("alive", True) else ""
    self_ref = obj_ref(owner_npc_id, tense=self_tense, fallback_text=name_clean) if owner_npc_id else name_clean
    self_ref_gen = obj_ref(owner_npc_id, case="gen", tense=self_tense, fallback_text=name_clean) if owner_npc_id else name_clean
    home_tagged = obj_ref(home_loc_id, fallback_text=home_ru) if home_loc_id else home_ru
    cur_tagged = obj_ref(cur_loc_id, fallback_text=cur_ru) if cur_loc_id else cur_ru
    fact_tagged = obj_ref(fact_canon_id, fallback_text=faction_ru) if fact_canon_id else faction_ru
    lvl = facts["level"]
    gold = facts["gold"]
    fame = facts["fame"]
    kills = facts["kills"]
    contracts = facts["completed_contracts"]
    expeditions = facts["expeditions_completed"]
    debt = facts["debt_gold"]
    creditor = sanitize_raw_for_inja(facts.get("creditor_name") or "")
    cred_id = format_canonical_npc_id(str(facts.get("creditor_form_key") or "")) if facts.get("creditor_form_key") else ""
    cred_past = not bool(facts.get("creditor_alive", True))
    cred_ins = obj_ref(cred_id, case="ins", tense="past" if cred_past else "", fallback_text=creditor) if creditor else "кредитором"
    gear = facts["gear_tier"]
    date_ru = facts["date_ru"]
    alive = facts["alive"]
    relationships = facts.get("relationships", [])
    
    # Проверяем, есть ли у персонажа сын/племянник (для женщин) или мать/тётя (для подростков)
    has_son_flag = has_son(relationships)
    has_nephew_flag = has_nephew(relationships)
    has_mother_flag = has_mother(relationships)
    has_aunt_flag = has_aunt(relationships)
    is_teen_flag = is_teen(r_ru)
    is_young_flag = is_young(r_ru)
    is_female_flag = is_female(race_lbl)

    verb_known = "известна" if is_f else "известен"
    verb_lived = "прожила" if is_f else "прожил"
    verb_arrived = "прибыла" if is_f else "прибыл"
    verb_settled = "обосновалась" if is_f else "обосновался"
    verb_fallen = "пала" if is_f else "пал"
    verb_kept = "поддерживала" if is_f else "поддерживал"
    adj_dead_inst = "погибшей" if is_f else "погибшим"
    adj_acting = "действующая" if is_f else "действующий"
    adj_noticed = "замечена" if is_f else "замечен"
    adj_typical = "типичная" if is_f else "типичный"
    adj_dressed = "одета" if is_f else "одет"
    adj_indebted = "должна" if is_f else "должен"
    pron = "Она" if is_f else "Он"
    pron_acc = "её" if is_f else "его"

    # Status tag
    if not alive and facts.get("death_info"):
        dinfo = facts["death_info"]
        status_note = (
            f"На {date_ru} числится {adj_dead_inst}: {verb_fallen} {dinfo.get('death_date_ru', '')} "
            f"(причина: {dinfo.get('killer_desc_ru', 'схватка в дороге')})."
        )
    elif facts["is_migrant"]:
        origin = facts.get("origin_province_ru") or "соседних земель"
        reason = facts.get("arrival_reason_ru") or "в поисках новой жизни"
        status_note = (
            f"Переселенец из региона «{origin}» ({reason}), {verb_arrived} в Скайрим "
            f"и {verb_settled} в локации «{home_tagged}»."
        )
    else:
        status_note = f"Живёт и действует на {date_ru}, сохраняя верность укладу владения «{fact_tagged}»."

    # Reputation descriptor
    if fame >= 350 or contracts >= 15 or expeditions >= 4:
        rep_desc = f"широко {verb_known} среди местных как опытный и закалённый {r_ru}"
    elif fame >= 120 or contracts >= 4:
        rep_desc = f"имеет крепкую репутацию в кругах «{fact_tagged}» как надёжный {r_ru}"
    else:
        rep_desc = f"несёт повседневную службу как {r_ru} в пределах локации «{home_tagged}»"

    # 1. summary
    loc_phrase = f"в локации «{home_tagged}»" if cur_ru == home_ru else f"из места «{home_tagged}» (сейчас {adj_noticed} у «{cur_tagged}»)"
    summary = (
        f"{self_ref} — {race_lbl} ({r_ru}, {lvl}-й уровень), {adj_acting} {loc_phrase} "
        f"на стороне фракции «{fact_tagged}». {pron} {rep_desc}. {status_note}"
    )

    # 2. interject_summary
    topic_hooks: list[str] = [f"событиях в «{home_tagged}»", f"делах фракции «{fact_tagged}»"]
    if role in ("adventurer", "mercenary", "companion", "guard", "guard_captain", "soldier"):
        topic_hooks.extend(["опасностях на дорогах", "контрактах и наградах", "драконьих налётах и руинах"])
    elif role in ("merchant", "blacksmith", "innkeeper", "carriage_driver", "farmer", "miner"):
        topic_hooks.extend(["ценах, поставках и дорогах", "новостях от путников и караванов"])
    elif role in ("court_mage", "mage", "priest"):
        topic_hooks.extend(["древних руинах, проклятиях и знамениях"])
    else:
        topic_hooks.extend(["городских слухах и безопасности улиц"])
    if debt > 0:
        topic_hooks.append("долгах и нехватке золота")
    interject_summary = (
        f"{self_ref} охотно вступает в разговор, когда речь заходит о {', '.join(topic_hooks[:4])}, "
        f"а также о заметных переменах последних лет в Скайриме."
    )

    # 3. background
    bg_parts: list[str] = [
        f"За минувшее десятилетие (до {date_ru}) {self_ref} {verb_lived} неспокойные годы гражданских перемен и нападений чудовищ, закрепившись за локацией «{home_tagged}» ({fact_tagged})."
    ]
    if facts["is_migrant"]:
        bg_parts.append(
            f"Родом не из Скайрима: путь привёл {pron_acc} из региона «{facts['origin_province_ru']}» ({facts['arrival_reason_ru']}; слот мигранта #{facts['migrant_slot_id']}, поколение {facts['migrant_generation']})."
        )
    if facts["life_events"]:
        ev_lines = "; ".join(
            f"[{ev['date_ru']}] {ev['text_ru']}" for ev in facts["life_events"] if ev.get("text_ru")
        )
        if ev_lines:
            bg_parts.append(f"Ключевые вехи биографии по хроникам: {ev_lines}.")
    else:
        bg_parts.append(
            f"Жизнь текла в привычном труде и заботах на благо «{home_tagged}», где {self_ref} {verb_kept} порядок и местное хозяйство."
        )
    if contracts > 0 or expeditions > 0 or kills > 0:
        bg_parts.append(
            f"На счету {self_ref_gen}: выполненных мировых контрактов — {contracts}, автономных экспедиций — {expeditions}, подтверждённых побед в боях — {kills}."
        )
    if not alive and facts.get("death_info"):
        dinfo = facts["death_info"]
        bg_parts.append(
            f"Жизненный путь оборвался {dinfo.get('death_date_ru', '')}: {dinfo.get('killer_desc_ru', 'смерть в сражении')}."
        )
    background = " ".join(bg_parts)

    # 4. personality (preserve Cyrillic overlay if present)
    if preserved_overlay and has_cyrillic(preserved_overlay.get("personality", "")):
        personality = preserved_overlay["personality"].strip()
    else:
        temperament = (
            "Закалённый, решительный и привыкший рассчитывать на сталь и выдержку характер."
            if kills >= 3 or expeditions >= 2 or role in ("mercenary", "adventurer", "guard_captain", "companion")
            else "Практичный, осмотрительный и наблюдательный нрав, сформированный жизнью в приграничном крае."
        )
        money_trait = (
            f"Испытывает тревогу из-за долга ({debt} зол. перед {cred_ins if creditor else 'кредитором'}) и ищет способ расплатиться."
            if debt > 0
            else (f"Ценит твёрдый расчёт и приберегает заработанное ({gold} зол. в кошеле)." if gold >= 120 else "К золоту относится бережливо, помня о ценах на еду и кров.")
        )
        base_personality = (
            f"{temperament} {self_ref} уважает тех, кто держит слово в трудный час. "
            f"{money_trait} В разговоре опирается на собственный опыт жизни в «{home_tagged}»."
        )
        
        # --- УНИВЕРСАЛЬНЫЕ ЭРОТИЧЕСКИЕ БЛОКИ ДЛЯ ЖЕНЩИН И ПОДРОСТКОВ ---
        if is_female_flag:
            # Для женщин: добавляем эротические черты, если есть сын/племянник
            if has_son_flag or has_nephew_flag:
                base_personality += "\n" + get_mother_incest_personality(name, is_f) + get_aunt_incest_personality(name, is_f)
            # Для всех женщин: добавляем вероятность флирта с подростками
            elif lvl >= 10 and is_female_flag:
                base_personality += "\n" + get_adult_female_incest_personality(name, is_f)
        
        elif is_teen_flag or is_young_flag:
            # Для подростков/юношей: добавляем эротические черты, если есть мать/тётя
            if has_mother_flag or has_aunt_flag:
                base_personality += "\n" + get_teen_incest_personality(name, is_f)
        
        personality = base_personality

    # 5. appearance (preserve Cyrillic overlay if present)
    if preserved_overlay and has_cyrillic(preserved_overlay.get("appearance", "")):
        appearance = preserved_overlay["appearance"].strip()
    else:
        gear_desc = {
            1: "носит простую походную или рабочую одежду, потёртую от повседневных дорог",
            2: f"{adj_dressed} в добротное укреплённое снаряжение, удобное для дальних переходов",
            3: "выделяется качественной сталью и добротной бронёй опытного мастера",
        }.get(gear, "носитель основательной экипировки высокого разбора")
        appearance = (
            f"{self_ref} выглядит как {adj_typical} {race_lbl} зрелого склада, со следами жизни под северным небом "
            f"Скайрима; {gear_desc}. Во взгляде читается привычка внимательно оценивать собеседника."
        )

    # 6. aspirations
    asp_lines: list[str] = [
        f"- Упрочить своё положение в локации «{home_tagged}» и пережить неспокойные времена в Скайриме"
    ]
    if debt > 0:
        asp_lines.append(f"- Закрыть долг в {debt} зол. перед {cred_ins if creditor else 'местным кредитором'}")
    if role in ("adventurer", "mercenary", "companion"):
        asp_lines.append("- Браться за прибыльные контракты владения и исследовать опасные руины без напрасного риска")
    elif role in ("merchant", "blacksmith", "innkeeper", "carriage_driver"):
        asp_lines.append("- Сохранить стабильный доход, защитить торговые пути и избежать разорения")
    else:
        asp_lines.append(f"- Поддерживать порядок и достаток среди жителей «{fact_tagged}»")
    if fame < 200:
        asp_lines.append("- Заслужить доброе имя среди горожан и путников")
    else:
        asp_lines.append("- Преумножить уже заработанную славу (текущая известность: " + str(fame) + ")")
    aspirations = "\n".join(asp_lines)

    # 7. relationships
    rel_lines: list[str] = []
    for r in facts["relationships"]:
        r_name = sanitize_raw_for_inja(r["name_ru"])
        tfk = r.get("target_form_key") or ""
        t_is_dead = not bool(r.get("target_alive_bool", True))
        target_npc_id = format_canonical_npc_id(tfk) if tfk else ""
        if target_npc_id:
            rel_line = obj_rel(target_npc_id, relation=r["kind_ru"], tense="past" if t_is_dead else "")
            if rel_line:
                rel_lines.append(rel_line)
        else:
            role_desc = f"бывший {r['role_ru']}" if t_is_dead else r["role_ru"]
            rel_lines.append(f"- {r_name} ({r['kind_ru']}, {role_desc}, статус: {r['alive']})")
    if debt > 0 and creditor:
        if cred_id:
            rel_lines.append(
                obj_rel(
                    cred_id,
                    relation="кредитор",
                    tense="past" if cred_past else "",
                    note=f"долг {debt} зол.",
                )
            )
        else:
            rel_lines.append(f"- {creditor}: кредитор, которому {self_ref} {adj_indebted} {debt} зол.")
    if not rel_lines:
        rel_lines.append(f"- Жители «{home_tagged}» и община «{fact_tagged}»: деловые и соседские связи")
    relationships = "\n".join(rel_lines)

    # 8. occupation
    occ_extra = (
        f" Выполняет заказы и поручения по всему владению ({contracts} контрактов, {expeditions} экспедиций)."
        if contracts + expeditions > 0
        else f" Несёт постоянную занятость при «{home_tagged}»."
    )
    occupation = (
        f"Основная роль — {r_ru} в локации «{home_tagged}» под покровительством фракции «{fact_tagged}». "
        f"Текущее местонахождение — «{cur_tagged}», располагает капиталом около {gold} зол.{occ_extra}"
    )

    # 9. skills
    skill_lines: list[str] = [f"- Мастерство в деле «{r_ru}» (общий уровень подготовки: {lvl}, снаряжение ранга {gear})"]
    if role in ("adventurer", "mercenary", "guard", "guard_captain", "soldier", "companion"):
        skill_lines.append("- Тактический бой на трактах, владение оружием и оценка угроз в развалинах")
    elif role in ("carriage_driver", "hunter"):
        skill_lines.append("- Отличное знание дорог между владениями, переправ и опасных застав")
    elif role in ("blacksmith", "merchant", "innkeeper"):
        skill_lines.append("- Оценка качества товаров, ведение расчётов и умение договариваться с клиентами")
    elif role in ("court_mage", "mage", "priest"):
        skill_lines.append("- Познания в магии, древних свитках и защите от даэдрических и драконьих угроз")
    else:
        skill_lines.append("- Выживание в суровом климате Скайрима и знание местных обычаев")
    if facts["local_rumors"]:
        skill_lines.append("- Осведомлённость о свежих слухах: «" + _trim_text(facts["local_rumors"][0], 160) + "»")
    skills = "\n".join(skill_lines)

    # 10. speech_style (preserve Cyrillic overlay if present)
    if preserved_overlay and has_cyrillic(preserved_overlay.get("speech_style", "")):
        speech_style = preserved_overlay["speech_style"].strip()
    else:
        speech_style = compose_speech_style(
            role=str(role or "citizen"),
            race=str(facts.get("race") or ""),
            home=home_tagged,
            level=lvl,
            fame=fame,
        )
        
        # --- УНИВЕРСАЛЬНЫЕ ЭРОТИЧЕСКИЕ РЕПЛИКИ ДЛЯ ЖЕНЩИН И ПОДРОСТКОВ ---
        if is_female_flag:
            # Для женщин: добавляем эротические реплики, если есть сын/племянник
            if has_son_flag or has_nephew_flag:
                speech_style += "\n" + get_mother_incest_speech_style(name, is_f) + get_aunt_incest_speech_style(name, is_f)
            # Для всех женщин: добавляем вероятность флирта с подростками
            elif lvl >= 10 and is_female_flag:
                speech_style += "\n" + get_adult_female_incest_speech_style(name, is_f)
        
        elif is_teen_flag or is_young_flag:
            # Для подростков/юношей: добавляем эротические реплики, если есть мать/тётя
            if has_mother_flag or has_aunt_flag:
                speech_style += "\n" + get_teen_incest_speech_style(name, is_f)

    blocks = {
        "summary": summary,
        "interject_summary": interject_summary,
        "background": background,
        "personality": personality,
        "appearance": appearance,
        "aspirations": aspirations,
        "relationships": relationships,
        "occupation": occupation,
        "skills": skills,
        "speech_style": speech_style,
    }
    return blocks


DEFAULT_HOLD_COURT_ROSTER: tuple[dict[str, Any], ...] = (
    {
        "hold_key": "haafingar",
        "city_ru": "Солитьюд",
        "city_en": "Solitude",
        "city_loc_id": "loc:skyrim.esm:0x018A5A",
        "seat_ru": "Синий дворец",
        "seat_en": "Blue Palace",
        "seat_loc_id": "loc:skyrim.esm:0x016A04",
        "hold_ru": "Хаафингар",
        "hold_fact_id": "fact:skylive:Hold_Haafingar",
        "cell_edid": "SolitudeBluePalace",
        "jarl_stock": "skyrim.esm:01326a",
        "steward_stock": "skyrim.esm:013274",
        "mage_stock": "skyrim.esm:0132aa",
        "jarl": "Халльдис Ясеневый Лук",
        "jarl_fk": "skylivesandbox.esp:00100D",
        "steward": "Ингвар Белый Порог",
        "steward_fk": "skylivesandbox.esp:001012",
        "court_mage": "Лизетт Бомон",
        "mage_fk": "skylivesandbox.esp:001043",
        "match_tokens": (
            "Солитьюд",
            "Solitude",
            "Синий дворец",
            "Blue Palace",
            "Смеющаяся крыса",
            "Winking Skeever",
            "Мрачный замок",
            "Castle Dour",
            "Коллегия бардов",
            "Bards College",
            "Пристань Солитьюда",
            "Solitude Docks",
            "Храм Богов",
            "Temple of the Divines",
            "Ароматы Анжелины",
            "Angeline's Aromatics",
            "Сияющие одежды",
            "Radiant Raiment",
            "Всякая всячина",
            "Bits and Pieces",
            "Хаафингар",
            "Haafingar",
        ),
        "note": (
            f"прежние лица времён 4Э 201 ({obj_ref('npc:skyrim.esm:0x01326A', part='first', tense='past')}, "
            f"стюард {obj_ref('npc:skyrim.esm:0x013274', tense='past')}, "
            f"{obj_ref('npc:skyrim.esm:0x0132AA', tense='past')}) давно не состоят при дворе; "
            f"всех, кто по старой памяти ищет {obj_ref('npc:skyrim.esm:0x013274', case='gen', tense='past')}, "
            f"бумаги или торговые разрешения, направляют к управителю "
            f"{obj_ref('npc:skylivesandbox.esp:0x001012', case='dat')} в "
            f"{obj_ref('loc:skyrim.esm:0x016A04', case='pre')}"
        ),
    },
    {
        "hold_key": "whiterun",
        "city_ru": "Вайтран",
        "city_en": "Whiterun",
        "city_loc_id": "loc:skyrim.esm:0x018A56",
        "seat_ru": "Драконий Предел",
        "seat_en": "Dragonsreach",
        "seat_loc_id": "loc:skyrim.esm:0x0165A3",
        "hold_ru": "Вайтран",
        "hold_fact_id": "fact:skylive:Hold_Whiterun",
        "cell_edid": "WhiterunDragonsreach",
        "jarl_stock": "skyrim.esm:013bbd",
        "steward_stock": "skyrim.esm:013bba",
        "mage_stock": "skyrim.esm:013bbb",
        "jarl": "Кнуд Сосновый Бор",
        "jarl_fk": "skylivesandbox.esp:00114D",
        "steward": "Максимий Виттелли",
        "steward_fk": "skylivesandbox.esp:00114A",
        "court_mage": "Кнуд Морской Волк",
        "mage_fk": "skylivesandbox.esp:00114B",
        "match_tokens": ("Вайтран", "Whiterun", "Драконий Предел", "Dragonsreach"),
        "note": "",
    },
    {
        "hold_key": "eastmarch",
        "city_ru": "Виндхельм",
        "city_en": "Windhelm",
        "city_loc_id": "loc:skyrim.esm:0x018A57",
        "seat_ru": "Королевский дворец",
        "seat_en": "Palace of the Kings",
        "seat_loc_id": "loc:skyrim.esm:0x01677C",
        "hold_ru": "Истмарк",
        "hold_fact_id": "fact:skylive:Hold_Eastmarch",
        "cell_edid": "WindhelmPalaceoftheKings",
        "jarl_stock": "skyrim.esm:01414d",
        "steward_stock": "skyrim.esm:014135",
        "mage_stock": "skyrim.esm:014146",
        "jarl": "Хрольф Крутой Утёс",
        "jarl_fk": "skylivesandbox.esp:001187",
        "steward": "Фроди Морозный Ветер",
        "steward_fk": "skylivesandbox.esp:001172",
        "court_mage": "Эгиль Тихий Фьорд",
        "mage_fk": "skylivesandbox.esp:001181",
        "match_tokens": ("Виндхельм", "Windhelm", "Королевский дворец", "Palace of the Kings"),
        "note": "",
    },
    {
        "hold_key": "rift",
        "city_ru": "Рифтен",
        "city_en": "Riften",
        "city_loc_id": "loc:skyrim.esm:0x018A58",
        "seat_ru": "Крепость Миствейл",
        "seat_en": "Mistveil Keep",
        "seat_loc_id": "loc:skyrim.esm:0x016BD2",
        "hold_ru": "Рифт",
        "hold_fact_id": "fact:skylive:Hold_Rift",
        "cell_edid": "RiftenMistveilKeep",
        "jarl_stock": "skyrim.esm:013366",
        "steward_stock": "skyrim.esm:013349",
        "mage_stock": "skyrim.esm:019def",
        "jarl": "Асдис Северная Сталь",
        "jarl_fk": "skylivesandbox.esp:001063",
        "steward": "Валэна Весенний Побег",
        "steward_fk": "skylivesandbox.esp:00104A",
        "court_mage": "Фейвен Весенний Побег",
        "mage_fk": "skylivesandbox.esp:0011A3",
        "match_tokens": ("Рифтен", "Riften", "Крепость Миствейл", "Mistveil Keep"),
        "note": "",
    },
    {
        "hold_key": "reach",
        "city_ru": "Маркарт",
        "city_en": "Markarth",
        "city_loc_id": "loc:skyrim.esm:0x018A59",
        "seat_ru": "Подкаменная крепость",
        "seat_en": "Understone Keep",
        "seat_loc_id": "loc:skyrim.esm:0x016DF2",
        "hold_ru": "Предел",
        "hold_fact_id": "fact:skylive:Hold_Reach",
        "cell_edid": "MarkarthUnderStoneKeep",
        "jarl_stock": "skyrim.esm:01339f",
        "steward_stock": "skyrim.esm:0133b2",
        "mage_stock": "skyrim.esm:01338e",
        "jarl": "Торвальд Зимний Ветер",
        "jarl_fk": "skylivesandbox.esp:001095",
        "steward": "Харальд Железнорукий",
        "steward_fk": "skylivesandbox.esp:0010A5",
        "court_mage": "Велор Золотой Закат",
        "mage_fk": "skylivesandbox.esp:001085",
        "match_tokens": ("Маркарт", "Markarth", "Подкаменная крепость", "Understone Keep"),
        "note": "",
    },
    {
        "hold_key": "falkreath",
        "city_ru": "Фолкрит",
        "city_en": "Falkreath",
        "city_loc_id": "loc:skyrim.esm:0x018A49",
        "seat_ru": "Длинный дом ярла",
        "seat_en": "Jarl's Longhouse",
        "seat_loc_id": "",
        "hold_ru": "Фолкрит",
        "hold_fact_id": "fact:skylive:Hold_Falkreath",
        "cell_edid": "FalkreathJarlsLonghouse",
        "jarl_stock": "skyrim.esm:013653",
        "steward_stock": "skyrim.esm:013659",
        "mage_stock": "",
        "jarl": "Харальд Морозный Ветер",
        "jarl_fk": "skylivesandbox.esp:0010F0",
        "steward": "Солорин Алинорская",
        "steward_fk": "skylivesandbox.esp:0010F5",
        "court_mage": "",
        "mage_fk": "",
        "match_tokens": ("Фолкрит", "Falkreath"),
        "note": "",
    },
    {
        "hold_key": "hjaalmarch",
        "city_ru": "Морфал",
        "city_en": "Morthal",
        "city_loc_id": "loc:skyrim.esm:0x018A53",
        "seat_ru": "Зал Высокой Луны",
        "seat_en": "Highmoon Hall",
        "seat_loc_id": "loc:skyrim.esm:0x0138CC",
        "hold_ru": "Хьялмарк",
        "hold_fact_id": "fact:skylive:Hold_Hjaalmarch",
        "cell_edid": "MorthalHighmoonHall",
        "jarl_stock": "skyrim.esm:0135eb",
        "steward_stock": "skyrim.esm:0135e7",
        "mage_stock": "",
        "jarl": "Магнхильд Меднощитная",
        "jarl_fk": "skylivesandbox.esp:0010C7",
        "steward": "Ингвар Крутой Утёс",
        "steward_fk": "skylivesandbox.esp:0010C3",
        "court_mage": "",
        "mage_fk": "",
        "match_tokens": ("Морфал", "Morthal", "Зал Высокой Луны", "Highmoon Hall"),
        "note": "",
    },
    {
        "hold_key": "pale",
        "city_ru": "Данстар",
        "city_en": "Dawnstar",
        "city_loc_id": "loc:skyrim.esm:0x018A50",
        "seat_ru": "Белый зал",
        "seat_en": "The White Hall",
        "seat_loc_id": "loc:skyrim.esm:0x013A80",
        "hold_ru": "Белый Берег",
        "hold_fact_id": "fact:skylive:Hold_Pale",
        "cell_edid": "DawnstarTheWhiteHall",
        "jarl_stock": "skyrim.esm:013620",
        "steward_stock": "",
        "mage_stock": "skyrim.esm:01361d",
        "jarl": "Ингвар Тихий Фьорд",
        "jarl_fk": "skylivesandbox.esp:0010E6",
        "steward": "",
        "steward_fk": "",
        "court_mage": "Бланш Вожье",
        "mage_fk": "skylivesandbox.esp:0010E3",
        "match_tokens": ("Данстар", "Dawnstar", "Белый зал", "White Hall"),
        "note": "",
    },
    {
        "hold_key": "winterhold",
        "city_ru": "Винтерхолд",
        "city_en": "Winterhold",
        "city_loc_id": "loc:skyrim.esm:0x018A51",
        "seat_ru": "Длинный дом ярла",
        "seat_en": "Jarl's Longhouse",
        "seat_loc_id": "",
        "hold_ru": "Винтерхолд",
        "hold_fact_id": "fact:skylive:Hold_Winterhold",
        "cell_edid": "WinterholdJarlsLonghouse",
        "jarl_stock": "skyrim.esm:01c188",
        "steward_stock": "skyrim.esm:01c182",
        "mage_stock": "",
        "jarl": "Бьорн Морозный Ветер",
        "jarl_fk": "skylivesandbox.esp:0011DC",
        "steward": "Дорал Беро",
        "steward_fk": "skylivesandbox.esp:0011D6",
        "court_mage": "",
        "mage_fk": "",
        "match_tokens": ("Винтерхолд", "Winterhold"),
        "note": "",
    },
)


def build_hold_court_roster(sandbox_manifest_path: Path | None = None) -> list[dict[str, Any]]:
    """Build deterministic 4E 211 hold court roster, preferring live names and FormIDs from sandbox manifest if present."""
    by_stock: dict[str, tuple[str, str]] = {}
    if sandbox_manifest_path is not None and Path(sandbox_manifest_path).is_file():
        try:
            manifest = json.loads(Path(sandbox_manifest_path).read_text(encoding="utf-8"))
            for item in manifest.get("resident_replacements") or []:
                stock_fk = str(((item.get("stock_npc") or {}).get("form_key")) or "").strip().lower()
                name_ru = sanitize_raw_for_inja(item.get("new_name_ru") or "")
                new_fk = str(((item.get("new_npc") or {}).get("form_key")) or "").strip()
                if stock_fk and name_ru:
                    by_stock[stock_fk] = (name_ru, new_fk)
        except (OSError, ValueError, TypeError):
            by_stock = {}

    roster: list[dict[str, Any]] = []
    for base in DEFAULT_HOLD_COURT_ROSTER:
        entry = dict(base)
        for field_stock, field_name, field_fk in (
            ("jarl_stock", "jarl", "jarl_fk"),
            ("steward_stock", "steward", "steward_fk"),
            ("mage_stock", "court_mage", "mage_fk"),
        ):
            skey = str(entry.get(field_stock) or "").lower()
            if skey and skey in by_stock:
                rep_name, rep_fk = by_stock[skey]
                entry[field_name] = rep_name
                if rep_fk:
                    entry[field_fk] = rep_fk
        roster.append(entry)
    return roster


def format_hold_court_entry_line(entry: dict[str, Any], *, detailed: bool = True) -> str:
    """Format one human-readable Russian line describing a hold's current 4E 211 court with v3 obj\\ref links."""
    parts: list[str] = []
    if entry.get("jarl"):
        j_id = format_canonical_npc_id(str(entry.get("jarl_fk") or "")) if entry.get("jarl_fk") else ""
        j_ref = obj_ref(j_id, fallback_text=sanitize_raw_for_inja(entry["jarl"]))
        parts.append(f"правитель — {j_ref}")
    if entry.get("steward"):
        steward_label = (
            "управитель (стюард, ведает казной, приёмом просителей, бумагами и торговыми грамотами)"
            if entry.get("hold_key") == "haafingar"
            else "управитель"
        )
        s_id = format_canonical_npc_id(str(entry.get("steward_fk") or "")) if entry.get("steward_fk") else ""
        s_ref = obj_ref(s_id, fallback_text=sanitize_raw_for_inja(entry["steward"]))
        parts.append(f"{steward_label} — {s_ref}")
    if entry.get("court_mage"):
        m_id = format_canonical_npc_id(str(entry.get("mage_fk") or "")) if entry.get("mage_fk") else ""
        m_ref = obj_ref(m_id, fallback_text=sanitize_raw_for_inja(entry["court_mage"]))
        parts.append(f"придворный маг — {m_ref}")

    city_ref = obj_ref(str(entry.get("city_loc_id") or ""), fallback_text=str(entry.get("city_ru") or ""))
    seat_ref = obj_ref(str(entry.get("seat_loc_id") or ""), fallback_text=str(entry.get("seat_ru") or ""))
    hold_ref = obj_ref(str(entry.get("hold_fact_id") or ""), fallback_text=str(entry.get("hold_ru") or ""))

    seat_info = f"{city_ref} ({seat_ref})"
    if detailed and entry.get("hold_ru") and entry["hold_ru"] != entry["city_ru"]:
        seat_info = f"{city_ref} ({seat_ref}, {hold_ref})"
    line = f"- {seat_info}: {', '.join(parts)}"
    if entry.get("note"):
        line += f" ({entry['note']})"
    return line + "."


def build_hold_court_lines(
    sandbox_manifest_path: Path | None = None,
    *,
    detailed: bool = True,
) -> list[str]:
    """Return formatted Russian lines for all 9 Skyrim holds."""
    return [format_hold_court_entry_line(e, detailed=detailed) for e in build_hold_court_roster(sandbox_manifest_path)]
