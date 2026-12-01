#!/usr/bin/env python3
"""Extract living stock residents from official ESMs and assign new unscripted identities."""

from __future__ import annotations

import json
import struct
import zlib
from pathlib import Path
from typing import Any

from skylive_bio_common import transliterate_to_latin_slug
from tes5_writer import load_skyrim_strings, unpack_subrecords

OFFICIAL_MASTERS: tuple[str, ...] = (
    "Skyrim.esm",
    "Update.esm",
    "Dawnguard.esm",
    "HearthFires.esm",
    "Dragonborn.esm",
)
_MASTER_INDEX = {name.lower(): idx for idx, name in enumerate(OFFICIAL_MASTERS)}

FID_RESIDENT_NPC_BASE = 0x05001000
FID_RESIDENT_ACHR_BASE = 0x05002000

OTFT_FARM_CLOTHES = 0x0001DC10
OTFT_CHILD_CLOTHES = 0x0006D92E
KYWD_ACTOR_TYPE_NPC = 0x00013794
CLAS_CITIZEN = 0x0001326B
CLAS_CHILD = 0x00013279

_EXCLUDED_STOCK_NPCS = {
    0x00000007,  # Player
    0x02002B6C,  # Serana
}
_EXCLUDED_STOCK_ACHRS = {
    0x00000014,  # PlayerRef
    0x02002B74,  # SeranaRef
}

_HUMANOID_RACE_TO_KEY: dict[str, tuple[str, bool]] = {
    "NordRace": ("Nord", False),
    "NordRaceVampire": ("Nord", False),
    "NordRaceChild": ("Nord", True),
    "ImperialRace": ("Imperial", False),
    "ImperialRaceVampire": ("Imperial", False),
    "ImperialRaceChild": ("Imperial", True),
    "BretonRace": ("Breton", False),
    "BretonRaceVampire": ("Breton", False),
    "BretonRaceChild": ("Breton", True),
    "RedguardRace": ("Redguard", False),
    "RedguardRaceVampire": ("Redguard", False),
    "RedguardRaceChild": ("Redguard", True),
    "DarkElfRace": ("Dunmer", False),
    "DarkElfRaceVampire": ("Dunmer", False),
    "HighElfRace": ("Altmer", False),
    "HighElfRaceVampire": ("Altmer", False),
    "WoodElfRace": ("Bosmer", False),
    "WoodElfRaceVampire": ("Bosmer", False),
    "OrcRace": ("Orsimer", False),
    "OrcRaceVampire": ("Orsimer", False),
    "KhajiitRace": ("Khajiit", False),
    "ArgonianRace": ("Argonian", False),
    "ElderRace": ("Nord", False),
}

_BAD_EDID_TOKENS = (
    "corpse",
    "dead",
    "ghost",
    "spirit",
    "specter",
    "phantom",
    "mannequin",
    "test",
    "dummy",
    "preset",
    "player",
    "astrid",
    "babette",
    "nazir",
    "festus",
    "vezara",
    "gabriella",
    "arnbjorn",
    "cicero",
    "serana",
    "mq101",
    "mq102",
    "db0",
    "dbentrance",
    "skeleton",
    "draugr",
    "hadvar",
    "ralof",
    "lokir",
    "voice",
)

_BAD_CELL_TOKENS = (
    "warehouse",
    "test",
    "qasmoke",
    "unowned",
    "widow",
    "default",
    "holding",
    "debug",
    "helgen",
    "darkbrotherhood",
    "dawnstarsanctuary",
    "abandonedshack",
)

# Clean lore-friendly pools curated to exclude prominent canonical Skyrim NPCs.
# Format for surnames: str (invariable) or (masculine, feminine).
_NAME_POOLS: dict[str, dict[str, list[Any]]] = {
    "Nord": {
        "male": [
            "Торвальд", "Хрольф", "Бьорн", "Хакон", "Сигурд", "Ульфгар", "Торгрим",
            "Эйрик", "Стейнар", "Хальвор", "Олаф", "Арнвид", "Бранд", "Гуннар",
            "Ингвар", "Кнуд", "Лейф", "Оддвар", "Рунар", "Снорри", "Трюгве",
            "Фроди", "Харальд", "Эгиль", "Ярлстен", "Вемунд", "Драгомир", "Орм",
        ],
        "female": [
            "Фрейя", "Хельга", "Брунгильда", "Сигрид", "Тора", "Гуннхильд", "Вигдис",
            "Асдис", "Бергтора", "Гудрун", "Идунн", "Йорунн", "Катла", "Лив",
            "Магнхильд", "Нанна", "Рагнхильд", "Сив", "Турид", "Унна", "Фрида",
            "Халльдис", "Эйвор", "Ярнгерд", "Сванхильд", "Хельви", "Гейрдис", "Оса",
        ],
        "child_male": [
            "Тим", "Снорре", "Бьорк", "Оле", "Кетиль", "Ульрик", "Миккель",
            "Ларс-Юн", "Ари", "Торе", "Йон", "Сигги",
        ],
        "child_female": [
            "Майя", "Аста", "Сигне", "Тира", "Лилли", "Фрея", "Грета",
            "Агне", "Ида", "Ронья", "Ханна", "Эльза",
        ],
        "surnames": [
            ("Железнорукий", "Железнорукая"),
            "Медвежья Шкура",
            "Волчий Зуб",
            "Ледоруб",
            "Каменный Щит",
            "Морозный Ветер",
            "Буревестник",
            "Крепкий Молот",
            "Снежный Клык",
            "Ясеневый Лук",
            "Морской Волк",
            "Сосновый Бор",
            "Вороний Хребет",
            "Белый Порог",
            "Рудный Склон",
            "Тихий Фьорд",
            ("Северная Сталь", "Северная Сталь"),
            "Зимний Ветер",
            "Крутой Утёс",
            "Дубовый Венец",
            ("Меднощитный", "Меднощитная"),
            ("Ясноглазый", "Ясноглазая"),
            "Ледяная Река",
            "Глубокий Снег",
            "Соколиный Глаз",
            "Вечерний Очаг",
        ],
    },
    "Imperial": {
        "male": [
            "Аврелий", "Валерий", "Марк", "Октавиан", "Луций", "Кассий", "Гай",
            "Юлий", "Сервилий", "Теренций", "Корнелий", "Флавий", "Максимий",
            "Децим", "Квинт", "Публий", "Руфий", "Фабий", "Тиберий", "Эмилий",
        ],
        "female": [
            "Аурелия", "Валерия", "Клавдия", "Ливия", "Корнелия", "Флавия",
            "Октавия", "Юлия", "Марция", "Септимия", "Лавиния", "Паулина",
            "Порция", "Друзилла", "Сабина", "Лукреция", "Антония", "Тертулла",
        ],
        "child_male": ["Маркус", "Юлиан", "Тит", "Лукан", "Павел", "Кесар", "Нико", "Феликс"],
        "child_female": ["Лидия-Мария", "Клара", "Вивиана", "Юстина", "Амелия", "Флора", "Стела", "Роза"],
        "surnames": [
            "Виттелли", "Атрий", "Септимий", "Карон", "Маро", "Дециан", "Лентул",
            "Коро", "Лаурентий", "Веллений", "Рутилиан", "Аквилий", "Сильван",
            "Тарквиний", "Плавций", "Варон", "Севериан", "Вергилий",
        ],
    },
    "Breton": {
        "male": [
            "Этьен", "Ансель", "Лоран", "Гаспар", "Жан", "Роланд", "Себастьен",
            "Тристан", "Филипп", "Рене", "Арно", "Марсель", "Бернар", "Анри",
            "Гийом", "Матье", "Тибо", "Клеман", "Рауль", "Джулиан",
        ],
        "female": [
            "Изабель", "Селина", "Клер", "Мирей", "Жозефина", "Марго", "Элоиз",
            "Вивьенн", "Колетт", "Соланж", "Аделаида", "Лизетт", "Бланш",
            "Одетт", "Сильви", "Эстель", "Марион", "Клодин", "Жюли", "Нелли",
        ],
        "child_male": ["Люк", "Пьер", "Поль", "Тома", "Лео", "Эмиль", "Реми", "Антуан"],
        "child_female": ["Манон", "Луиза", "Клео", "Алиса", "Софи", "Мари", "Нина", "Эва"],
        "surnames": [
            "Дельмон", "Вожье", "Морель", "Шателье", "Ланье", "Монтклер",
            "Ришар", "Дюбуа", "Фурье", "Лефевр", "Галльен", "Беланже",
            "Ларош", "Верне", "Бомон", "Дюпре", "Мерсье", "Камю",
        ],
    },
    "Redguard": {
        "male": [
            "Кемаль", "Тарик", "Саир", "Рашид", "Захир", "Малик", "Карим",
            "Азиз", "Джафар", "Саид", "Хасан", "Исмаил", "Халид", "Фарис",
            "Набиль", "Омар", "Ясин", "Сами", "Дауд", "Латиф",
        ],
        "female": [
            "Амина", "Лейла", "Зара", "Надия", "Ясмин", "Фарида", "Сальма",
            "Хадиджа", "Шахира", "Малика", "Дания", "Румайза", "Аиша",
            "Самира", "Захира", "Ламия", "Нура", "Сурайя", "Халима", "Иман",
        ],
        "child_male": ["Зайд", "Амир", "Башир", "Камиль", "Рами", "Самир", "Хамза", "Талиб"],
        "child_female": ["Лина", "Мира", "Яра", "Дина", "Салима", "Рания", "Зарина", "Алия"],
        "surnames": [
            "аль-Рихад", "аль-Сентинель", "аль-Танет", "ибн-Салим", "аль-Скат",
            "ат-Алик'р", "Песчаный Сокол", "Железная Сабля", "Звёздный Путь",
            "аль-Хаммерфелл", "аль-Строс", "аль-Бергама", "аль-Абах",
            "Тень Пустыни", "Клинок Зари", "Солёный Ветер",
        ],
    },
    "Dunmer": {
        "male": [
            "Тален", "Атин", "Брелин", "Велин", "Садрин", "Малбор", "Ромал",
            "Фарвел", "Галин", "Дорал", "Илас", "Бервен", "Драрин", "Ирвас",
            "Мерил", "Орин", "Релвин", "Сендил", "Торас", "Ульвес",
        ],
        "female": [
            "Арания", "Дренила", "Ирани", "Варела", "Мирани", "Таления", "Дравина",
            "Алвисия", "Тилена", "Фалена", "Неруса", "Ралена", "Белвене", "Венда",
            "Галвиса", "Дилиса", "Илмени", "Малва", "Нараса", "Севрина",
        ],
        "surnames": [
            "Сарети", "Релоро", "Индорил", "Редоран", "Телванни", "Хлаалу",
            "Дрес", "Венду", "Сеним", "Оморан", "Андас", "Садри",
            "Арено", "Беро", "Веним", "Дарис", "Морвейн", "Отрелас",
        ],
    },
    "Altmer": {
        "male": [
            "Калано", "Фарендар", "Аранве", "Нерион", "Сирион", "Тарион",
            "Валерион", "Эстельмар", "Эльдарин", "Алкар", "Велор", "Гилион",
            "Ильданар", "Келанор", "Ларион", "Мирадор", "Ортан", "Талмир",
        ],
        "female": [
            "Калане", "Арвен", "Солорин", "Селара", "Валарие", "Фиориэль",
            "Алинарэ", "Веланда", "Гиларие", "Ирэнди", "Лианэль", "Миранье",
            "Нариэль", "Оранье", "Сильвиэль", "Талиане", "Эланиэ", "Яннель",
        ],
        "surnames": [
            ("Алинорский", "Алинорская"),
            "Солнечный Луч",
            "Златолист",
            "Звёздный Взор",
            "Кристальный Род",
            "Белый Шпиль",
            "Тень Заката",
            "Высокая Башня",
            "Чистый Свет",
            "Ясный Голос",
            "Сапфировый Берег",
            "Перламутровый Свод",
            ("Сияющий", "Сияющая"),
            "Лунная Пыль",
            "Древний Свиток",
            "Золотой Закат",
        ],
    },
    "Bosmer": {
        "male": [
            "Энир", "Галмор", "Лирнил", "Балиор", "Дагнир", "Тарон", "Орфин",
            "Сардин", "Вилнор", "Келебор", "Миндор", "Арагор", "Белрос",
            "Вендил", "Гаэль", "Дорин", "Лариэль", "Нарвиль",
        ],
        "female": [
            "Ануриэль", "Нимриэль", "Брианет", "Гилвен", "Элинир", "Ланиэль",
            "Фейвен", "Мелиэль", "Сариэн", "Вираэль", "Нориэль", "Аланис",
            "Бельвен", "Валэна", "Гвеннель", "Дилиэль", "Ильвен", "Сильвен",
        ],
        "surnames": [
            "Зелёный Лист",
            "Тихий Шаг",
            "Лесной Стрелок",
            "Моховой Корень",
            "Сосновая Тень",
            "Быстрый Олень",
            "Ветвистый Лук",
            "Дубовый Щит",
            "Светлая Крона",
            "Лесной Ручей",
            "Тонкая Стрела",
            "Чуткое Ухо",
            "Весенний Побег",
            "Мягкий Мох",
            "Шелест Листвы",
            "Звонкая Тетива",
        ],
    },
    "Orsimer": {
        "male": [
            "Мотул", "Боргул", "Дурзог", "Мурбул", "Гхарзол", "Шум", "Баграк",
            "Азук", "Бурз", "Гарзул", "Друг", "Зарг", "Крог", "Луг",
            "Марук", "Нагрук", "Рог", "Тург",
        ],
        "female": [
            "Голза", "Мурул", "Язга", "Бурзуб", "Урзул", "Мазака", "Шела",
            "Дула", "Агроб", "Багра", "Ворза", "Граза", "Дурза", "Зуг",
            "Куза", "Мога", "Рагза", "Угра",
        ],
        "surnames": [
            ("гро-Бургул", "гра-Бургул"),
            ("гро-Малкош", "гра-Малкош"),
            ("гро-Ларгаш", "гра-Ларгаш"),
            ("гро-Душник", "гра-Душник"),
            ("гро-Нарзул", "гра-Нарзул"),
            ("гро-Шатул", "гра-Шатул"),
            ("гро-Кхазгур", "гра-Кхазгур"),
            ("гро-Баграк", "гра-Баграк"),
            ("гро-Орсиниум", "гра-Орсиниум"),
            ("гро-Зул", "гра-Зул"),
            ("гро-Могрул", "гра-Могрул"),
            ("гро-Ротгар", "гра-Ротгар"),
            ("гро-Каз", "гра-Каз"),
            ("гро-Узгаш", "гра-Узгаш"),
            ("гро-Шадбак", "гра-Шадбак"),
            ("гро-Дурзуб", "гра-Дурзуб"),
        ],
    },
    "Khajiit": {
        "male": [
            "Дро'мараш", "Акари", "Ра'жирр", "Ма'дра", "Джо'дат", "Дар'ракки",
            "За'кир", "С'ратар", "Ба'кир", "Джа'зир", "До'кари", "Кха'рин",
            "Ма'кир", "Ра'шад", "Ри'заки", "С'вада", "Та'мир", "Фа'зир",
        ],
        "female": [
            "А'хари", "Кисара", "Ма'шани", "До'рава", "Тса'ни", "Ша'зара",
            "Би'риша", "На'зирра", "Ра'шади", "Ки'рати", "Ми'сари", "Да'нира",
            "Джа'шани", "Ка'мира", "Ла'риса", "Си'вара", "Та'шади", "Ша'мири",
        ],
        "surnames": [
            "из Эльсвейра",
            "Мягкая Лапа",
            "Лунный Сахар",
            "Зоркий Глаз",
            "Быстрая Тень",
            "Шёлковый Хвост",
            "Пустынный Ветер",
            "Золотой Коготь",
            "Тёплый Песок",
            "Дальний Прыжок",
            "Острый Слух",
            "Весёлый Ус",
            "Звёздная Ночь",
            "Хитрый Взгляд",
            "Белая Шерсть",
            "Полуденная Дрёма",
        ],
    },
    "Argonian": {
        "male": [
            "Джи-Лей", "Талин-Джей", "Нии-Джай", "Мей-Кей", "Визи-Джей",
            "Хай-Сей", "Тзун-Джей", "Скар-Тей", "Джул-Ай", "Гам-Ди",
            "Дар-Ма", "Зел-Джей", "Кил-Тей", "Наз-Ай", "Окан-Кей", "Раш-Сей",
        ],
        "female": [
            "Ди-Джа", "Лии-Сей", "Тали-Джа", "Нии-Ма", "Ша-Рей", "Мей-Джа",
            "Хист-Лей", "Аш-Сей", "Бил-Джа", "Вин-Тей", "Ил-Ма", "Кеш-Лей",
            "Мил-Джа", "Нал-Рей", "Сил-Кей", "Тир-Сей",
        ],
        "surnames": [
            "Стоящий-в-Глубине",
            "Плывущий-против-Течения",
            "Острый-Коготь",
            "Несущий-Дождь",
            "Говорящий-с-Корнями",
            "Тихий-Камыш",
            "Блестящая-Чешуя",
            "Идущий-по-Болоту",
            "Глубокий-Ил",
            "Быстрый-Плавник",
            "Слушающий-Тростник",
            "Холодная-Вода",
            "Речной-Камень",
            "Тёмный-Затон",
            "Солнечный-Берег",
            "Чистый-Источник",
        ],
    },
}


def remap_esm_form_id(
    raw_fid: int,
    esm_masters: list[str],
    self_master_index: int,
) -> int:
    """Remap raw plugin FormID onto the 5-master canonical load-order prefix (`0x00..0x04`)."""
    if raw_fid == 0:
        return 0
    mod_idx = (raw_fid >> 24) & 0xFF
    local_id = raw_fid & 0x00FFFFFF
    if mod_idx >= len(esm_masters):
        return (self_master_index << 24) | local_id
    master_name = esm_masters[mod_idx].lower()
    mapped = _MASTER_INDEX.get(master_name)
    if mapped is None:
        return 0
    return (mapped << 24) | local_id


def _load_localized_strings(data_dir: Path, plugin_stem: str) -> dict[int, str]:
    """Load Russian `.strings`, falling back per-ID to English `.strings` if missing."""
    en_tbl, _ = load_skyrim_strings(data_dir, plugin_stem, "english")
    ru_tbl, _ = load_skyrim_strings(data_dir, plugin_stem, "russian")
    if not ru_tbl:
        return en_tbl
    merged = dict(en_tbl)
    merged.update(ru_tbl)
    return merged


def _read_full_text(
    subs: list[tuple[bytes, bytes]],
    localized: bool,
    str_table: dict[int, str],
) -> str:
    fb = next((d for t, d in subs if t == b"FULL"), b"")
    if not fb:
        return ""
    if localized and len(fb) == 4:
        sid = struct.unpack("<I", fb)[0]
        return (str_table.get(sid, "") or "").strip()
    raw = fb.rstrip(b"\x00")
    try:
        return raw.decode("utf-8").strip()
    except UnicodeDecodeError:
        return raw.decode("cp1251", errors="replace").strip()


def _load_snapshot_metadata(
    npcs_json_path: Path | None,
    snapshot_path: Path | None,
) -> dict[str, dict[str, Any]]:
    """Load role/terrain/faction/level hints by canonical `<plugin_lower>:<HEX6>`."""
    by_key: dict[str, dict[str, Any]] = {}

    def _merge(items: list[dict[str, Any]]) -> None:
        for item in items:
            fk = str(item.get("form_key") or "").strip()
            if ":" not in fk:
                continue
            pl, hx = fk.split(":", 1)
            norm_key = f"{pl.strip().lower()}:{hx.strip().upper().zfill(6)[-6:]}"
            entry = by_key.setdefault(norm_key, {})
            for k in ("role", "faction_id", "level"):
                if item.get(k) not in (None, ""):
                    entry[k] = item[k]
            ht = item.get("home_terrain") or item.get("home_terrain_id") or ""
            if ht:
                entry["home_terrain"] = str(ht)

    if npcs_json_path and npcs_json_path.is_file():
        payload = json.loads(npcs_json_path.read_text(encoding="utf-8"))
        _merge(payload.get("npcs", []))
    if snapshot_path and snapshot_path.is_file():
        payload = json.loads(snapshot_path.read_text(encoding="utf-8"))
        _merge(payload.get("npcs", []))
    return by_key


def _pick_unique_name(
    race_key: str,
    is_female: bool,
    is_child: bool,
    idx_seed: int,
    used_names: set[str],
) -> str:
    """Select a deterministic, globally unique, lore-friendly Russian full name."""
    pool = _NAME_POOLS.get(race_key) or _NAME_POOLS["Nord"]
    if is_child and ("child_female" if is_female else "child_male") in pool:
        firsts = pool["child_female" if is_female else "child_male"]
    else:
        firsts = pool["female" if is_female else "male"]
    surnames = pool["surnames"]
    total = len(firsts) * len(surnames)
    for attempt in range(total):
        pos = (idx_seed * 7 + attempt) % total
        f_idx = pos % len(firsts)
        s_idx = (pos // len(firsts) + attempt) % len(surnames)
        first = firsts[f_idx]
        sur_raw = surnames[s_idx]
        if isinstance(sur_raw, tuple):
            sur = sur_raw[1] if is_female else sur_raw[0]
        else:
            sur = str(sur_raw)
        candidate = f"{first} {sur}"
        if candidate not in used_names:
            used_names.add(candidate)
            return candidate
    # Guaranteed fallback if all combinations exhausted
    base_first = firsts[idx_seed % len(firsts)]
    for suffix_i in range(2, 200):
        candidate = f"{base_first} ({suffix_i})"
        if candidate not in used_names:
            used_names.add(candidate)
            return candidate
    raise RuntimeError(f"Exhausted unique name space for race={race_key}")


def _pick_unique_slug(name_ru: str, used_slugs: set[str]) -> str:
    """Create deterministic ASCII slug unique across residents (`<slug>_<HEX3>.prompt`)."""
    base = transliterate_to_latin_slug(name_ru, fallback="resident")
    cand = base
    n = 2
    while cand in used_slugs:
        cand = f"{base}_{n}"
        n += 1
    used_slugs.add(cand)
    return cand


def _resolve_chain(
    start_fid: int,
    npcs: dict[int, dict[str, Any]],
    lvln_fids: set[int],
    field: str,
) -> int:
    cur = start_fid
    for _ in range(10):
        rec = npcs.get(cur)
        if not rec:
            return 0
        val = int(rec.get(field) or 0)
        if val:
            return val
        nxt = int(rec.get("tplt") or 0)
        if not nxt or nxt in lvln_fids:
            break
        cur = nxt
    return 0


def _infer_hold_location(cell_name: str, cell_edid: str, wrld_name: str, lctn_name: str) -> str:
    for raw in (lctn_name, cell_name, wrld_name):
        cleaned = (raw or "").strip()
        if cleaned:
            return cleaned
    ed = (cell_edid or "").strip()
    return ed or "Скайрим"


def _infer_hold_faction_id(cell_edid: str, location_ru: str, stock_plugin: str) -> str:
    probe = f"{cell_edid} {location_ru}".lower()
    for realm_tok in (
        "sovngarde", "совнгард",
        "soulcairn", "dlc01soulcairn", "каирн душ",
        "azurastar", "da01azurasstar", "звезда азуры",
        "apocrypha", "апокриф",
        "skuldafn", "скульдафн",
        "japhetsfolly", "blackreach", "чёрный предел", "черный предел",
        "qasmoke", "holdingcell", "maiq",
    ):
        if realm_tok in probe:
            return ""
    for prefix, faction_id in (
        ("solitude", "Hold_Haafingar"),
        ("солитьюд", "Hold_Haafingar"),
        ("dragonbridge", "Hold_Haafingar"),
        ("драконий мост", "Hold_Haafingar"),
        ("thalmor", "Hold_Haafingar"),
        ("талморск", "Hold_Haafingar"),
        ("karthspire", "Hold_Reach"),
        ("windhelm", "Hold_Eastmarch"),
        ("виндхельм", "Hold_Eastmarch"),
        ("kynesgrove", "Hold_Eastmarch"),
        ("роща кин", "Hold_Eastmarch"),
        ("darkwater", "Hold_Eastmarch"),
        ("mixwater", "Hold_Eastmarch"),
        ("narzulbur", "Hold_Eastmarch"),
        ("riften", "Hold_Rift"),
        ("рифтен", "Hold_Rift"),
        ("ivarstead", "Hold_Rift"),
        ("айварстед", "Hold_Rift"),
        ("shorsstone", "Hold_Rift"),
        ("камень шора", "Hold_Rift"),
        ("heartwood", "Hold_Rift"),
        ("dawnguard", "Hold_Rift"),
        ("стражи рассвета", "Hold_Rift"),
        ("largashbur", "Hold_Rift"),
        ("markarth", "Hold_Reach"),
        ("маркарт", "Hold_Reach"),
        ("karthwasten", "Hold_Reach"),
        ("картвастен", "Hold_Reach"),
        ("oldhroldan", "Hold_Reach"),
        ("хролдан", "Hold_Reach"),
        ("lefthand", "Hold_Reach"),
        ("falkreath", "Hold_Falkreath"),
        ("фолкрит", "Hold_Falkreath"),
        ("helgen", "Hold_Falkreath"),
        ("хэлген", "Hold_Falkreath"),
        ("хейлген", "Hold_Falkreath"),
        ("halfmoon", "Hold_Falkreath"),
        ("полулунн", "Hold_Falkreath"),
        ("pinewatch", "Hold_Falkreath"),
        ("morthal", "Hold_Hjaalmarch"),
        ("морфал", "Hold_Hjaalmarch"),
        ("stonehills", "Hold_Hjaalmarch"),
        ("каменные холмы", "Hold_Hjaalmarch"),
        ("dawnstar", "Hold_Pale"),
        ("данстар", "Hold_Pale"),
        ("nightgate", "Hold_Pale"),
        ("loreius", "Hold_Pale"),
        ("winterhold", "Hold_Winterhold"),
        ("винтерхолд", "Hold_Winterhold"),
        ("whistlingmine", "Hold_Winterhold"),
        ("whiterun", "Hold_Whiterun"),
        ("вайтран", "Hold_Whiterun"),
        ("riverwood", "Hold_Whiterun"),
        ("ривервуд", "Hold_Whiterun"),
        ("rorikstead", "Hold_Whiterun"),
        ("рорикстед", "Hold_Whiterun"),
        ("pelagia", "Hold_Whiterun"),
        ("honningbrew", "Hold_Whiterun"),
        ("chillfurrow", "Hold_Whiterun"),
        ("battleborn", "Hold_Whiterun"),
        ("dlc2", "Hold_Solstheim"),
        ("ravenrock", "Hold_Solstheim"),
        ("solstheim", "Hold_Solstheim"),
        ("солстхейм", "Hold_Solstheim"),
        ("воронья скала", "Hold_Solstheim"),
    ):
        if prefix in probe:
            return faction_id
    if stock_plugin.lower() == "dragonborn.esm":
        return "Hold_Solstheim"
    return ""


_GENERIC_VTYP_MAP: dict[tuple[str, bool, bool], int] = {
    ("nord", False, False): 0x00013AE6,       # MaleNord
    ("nord", True, False): 0x00013AE7,        # FemaleNord
    ("dunmer", False, False): 0x00013AF2,     # MaleDarkElf
    ("dunmer", True, False): 0x00013AF3,      # FemaleDarkElf
    ("altmer", False, False): 0x00013AF0,     # MaleElfHaughty
    ("altmer", True, False): 0x00013AF1,      # FemaleElfHaughty
    ("bosmer", False, False): 0x00013AD2,     # MaleEvenToned
    ("bosmer", True, False): 0x00013ADD,      # FemaleEvenToned
    ("orsimer", False, False): 0x00013AEA,    # MaleOrc
    ("orsimer", True, False): 0x00013AEB,     # FemaleOrc
    ("khajiit", False, False): 0x00013AEC,    # MaleKhajiit
    ("khajiit", True, False): 0x00013AED,     # FemaleKhajiit
    ("argonian", False, False): 0x00013AEE,   # MaleArgonian
    ("argonian", True, False): 0x00013AEF,    # FemaleArgonian
}


def _fallback_generic_vtck(race_key: str, is_female: bool, is_child: bool) -> int:
    if is_child:
        return 0x00013AE9 if is_female else 0x00013AE8  # FemaleChild / MaleChild
    if race_key == "elder":
        return 0x00013AE2 if is_female else 0x00013AD7  # FemaleOldGrumpy / MaleOldGrumpy
    mapped = _GENERIC_VTYP_MAP.get((race_key, is_female, False))
    if mapped:
        return mapped
    return 0x00013ADD if is_female else 0x00013AD2      # FemaleEvenToned / MaleEvenToned


def extract_stock_residents(
    data_dir: Path,
    npcs_json_path: Path | None = None,
    snapshot_path: Path | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """
    Scan all 5 official ESMs in load order and extract living, initially-enabled,
    named unique humanoid residents plus any secondary stock ACHR duplicates to banish.
    """
    dpath = Path(data_dir)
    races: dict[int, str] = {}
    vtyps: dict[int, str] = {}
    npcs: dict[int, dict[str, Any]] = {}
    lvln_fids: set[int] = set()
    cells: dict[int, dict[str, Any]] = {}
    wrlds: dict[int, str] = {}
    lctns: dict[int, str] = {}
    achrs: dict[int, dict[str, Any]] = {}

    for self_i, master_name in enumerate(OFFICIAL_MASTERS):
        esm_path = dpath / master_name
        if not esm_path.is_file():
            raise FileNotFoundError(f"Official master not found: {esm_path}")
        blob = esm_path.read_bytes()
        if len(blob) < 24 or blob[:4] != b"TES4":
            raise ValueError(f"Invalid ESM header in {esm_path}")
        rs0, fl0, *_ = struct.unpack_from("<IIIIHH", blob, 4)
        tes4_subs = unpack_subrecords(blob[24 : 24 + rs0])
        esm_masters = [
            sd.rstrip(b"\x00").decode("latin1")
            for st, sd in tes4_subs
            if st == b"MAST"
        ]
        localized = bool(fl0 & 0x80)
        str_table = _load_localized_strings(dpath, Path(master_name).stem)

        def _subs_at(pos: int, rs: int, fl: int) -> list[tuple[bytes, bytes]]:
            body = blob[pos + 24 : pos + 24 + rs]
            if fl & 0x00040000:
                uncomp_sz = struct.unpack_from("<I", body, 0)[0]
                body = zlib.decompress(body[4:], bufsize=uncomp_sz)
            return unpack_subrecords(body)

        def _walk(pos: int, end: int, cur_wrld: int = 0, cur_cell: int = 0) -> None:
            while pos + 24 <= end:
                sig = blob[pos : pos + 4]
                if sig == b"GRUP":
                    gsize, lbl_raw, gtype = struct.unpack_from("<I4sI", blob, pos + 4)
                    if gsize < 24 or pos + gsize > end:
                        raise ValueError(f"Corrupt GRUP in {master_name} at {pos}")
                    lbl_int = struct.unpack("<I", lbl_raw)[0]
                    next_wrld = remap_esm_form_id(lbl_int, esm_masters, self_i) if gtype == 1 else cur_wrld
                    next_cell = remap_esm_form_id(lbl_int, esm_masters, self_i) if gtype == 6 else cur_cell
                    _walk(pos + 24, pos + gsize, next_wrld, next_cell)
                    pos += gsize
                else:
                    rs, fl, raw_fid, *_ = struct.unpack_from("<IIIIHH", blob, pos + 4)
                    if pos + 24 + rs > end:
                        raise ValueError(f"Corrupt record in {master_name} at {pos}")
                    rfid = remap_esm_form_id(raw_fid, esm_masters, self_i)
                    if rfid != 0:
                        if sig == b"LVLN":
                            lvln_fids.add(rfid)
                        elif sig == b"RACE":
                            subs = _subs_at(pos, rs, fl)
                            edid = next(
                                (d.rstrip(b"\x00").decode("latin1", "replace") for t, d in subs if t == b"EDID"),
                                "",
                            )
                            races[rfid] = edid
                        elif sig == b"VTYP":
                            subs = _subs_at(pos, rs, fl)
                            edid = next(
                                (d.rstrip(b"\x00").decode("latin1", "replace") for t, d in subs if t == b"EDID"),
                                "",
                            )
                            vtyps[rfid] = edid
                        elif sig == b"LCTN":
                            subs = _subs_at(pos, rs, fl)
                            lctns[rfid] = _read_full_text(subs, localized, str_table)
                        elif sig == b"WRLD":
                            subs = _subs_at(pos, rs, fl)
                            wfull = _read_full_text(subs, localized, str_table)
                            if wfull or rfid not in wrlds:
                                wrlds[rfid] = wfull
                        elif sig == b"CELL":
                            subs = _subs_at(pos, rs, fl)
                            edid = next(
                                (d.rstrip(b"\x00").decode("latin1", "replace") for t, d in subs if t == b"EDID"),
                                "",
                            )
                            cfull = _read_full_text(subs, localized, str_table)
                            xlcn_b = next((d for t, d in subs if t == b"XLCN"), b"")
                            lctn_fid = (
                                remap_esm_form_id(struct.unpack("<I", xlcn_b)[0], esm_masters, self_i)
                                if len(xlcn_b) == 4
                                else 0
                            )
                            cells[rfid] = {
                                "edid": edid,
                                "full": cfull,
                                "lctn": lctn_fid,
                            }
                        elif sig == b"NPC_":
                            subs = _subs_at(pos, rs, fl)
                            edid = next(
                                (d.rstrip(b"\x00").decode("latin1", "replace") for t, d in subs if t == b"EDID"),
                                "",
                            )
                            acbs = next((d for t, d in subs if t == b"ACBS"), b"")
                            aidt = next((d for t, d in subs if t == b"AIDT"), b"")
                            rnam = next((d for t, d in subs if t == b"RNAM"), b"")
                            tb = next((d for t, d in subs if t == b"TPLT"), b"")
                            vb = next((d for t, d in subs if t == b"VTCK"), b"")
                            db = next((d for t, d in subs if t == b"DOFT"), b"")
                            if len(acbs) == 24:
                                acbs_fields = struct.unpack("<IhhHHHHhHhh", acbs)
                                acbs_flags = int(acbs_fields[0])
                                acbs_level = int(acbs_fields[3])
                            else:
                                acbs_flags = struct.unpack_from("<I", acbs, 0)[0] if len(acbs) >= 4 else 0
                                acbs_level = 4
                            aggression = int(aidt[0]) if len(aidt) >= 1 else 0
                            npcs[rfid] = {
                                "fid": rfid,
                                "edid": edid,
                                "full": _read_full_text(subs, localized, str_table),
                                "acbs_flags": acbs_flags,
                                "acbs_level": acbs_level,
                                "aggression": aggression,
                                "race": (
                                    remap_esm_form_id(struct.unpack("<I", rnam)[0], esm_masters, self_i)
                                    if len(rnam) == 4
                                    else 0
                                ),
                                "tplt": (
                                    remap_esm_form_id(struct.unpack("<I", tb)[0], esm_masters, self_i)
                                    if len(tb) == 4
                                    else 0
                                ),
                                "vtck": (
                                    remap_esm_form_id(struct.unpack("<I", vb)[0], esm_masters, self_i)
                                    if len(vb) == 4
                                    else 0
                                ),
                                "doft": (
                                    remap_esm_form_id(struct.unpack("<I", db)[0], esm_masters, self_i)
                                    if len(db) == 4
                                    else 0
                                ),
                            }
                        elif sig == b"ACHR":
                            subs = _subs_at(pos, rs, fl)
                            nm = next((d for t, d in subs if t == b"NAME"), b"")
                            base = (
                                remap_esm_form_id(struct.unpack("<I", nm)[0], esm_masters, self_i)
                                if len(nm) == 4
                                else 0
                            )
                            achrs[rfid] = {
                                "fid": rfid,
                                "flags": fl,
                                "base": base,
                                "cell": cur_cell,
                                "wrld": cur_wrld,
                            }
                    pos += 24 + rs
            if pos != end:
                raise ValueError(f"Unaligned record walk in {master_name}: {pos} != {end}")

        _walk(24 + rs0, len(blob))

    # Group eligible enabled ACHR placements by base stock NPC FormID
    refs_by_base: dict[int, list[dict[str, Any]]] = {}
    for a in achrs.values():
        a_flags = int(a["flags"])
        if a_flags & (0x0020 | 0x0800 | 0x0200):  # Deleted | InitiallyDisabled | StartsDead
            continue
        afid = int(a["fid"])
        bfid = int(a["base"])
        if afid in _EXCLUDED_STOCK_ACHRS or bfid in _EXCLUDED_STOCK_NPCS or bfid == 0:
            continue
        npc = npcs.get(bfid)
        if not npc:
            continue
        n_flags = int(npc["acbs_flags"])
        if not (n_flags & 0x00000020):  # Unique required
            continue
        if n_flags & (0x00000004 | 0x00040000 | 0x20000000):  # Preset | Invulnerable | Ghost
            continue
        if int(npc["aggression"]) >= 2:
            continue
        race_edid = races.get(int(npc["race"]), "")
        if race_edid not in _HUMANOID_RACE_TO_KEY:
            continue
        full_name = npc["full"]
        if not full_name or len(full_name) > 64:
            continue
        ed_low = npc["edid"].lower()
        if any(tok in ed_low for tok in _BAD_EDID_TOKENS):
            continue
        c_info = cells.get(int(a["cell"]), {})
        cell_ed_low = str(c_info.get("edid") or "").lower()
        if any(tok in cell_ed_low for tok in _BAD_CELL_TOKENS):
            continue
        refs_by_base.setdefault(bfid, []).append(a)

    meta_hints = _load_snapshot_metadata(npcs_json_path, snapshot_path)

    # Sort canonically by originating official plugin + local FormID
    ordered_bases = sorted(refs_by_base.keys(), key=lambda fid: ((fid >> 24) & 0xFF, fid & 0x00FFFFFF))
    used_names: set[str] = set()
    used_slugs: set[str] = set()
    residents: list[dict[str, Any]] = []
    banish_stock_refs: list[dict[str, Any]] = []

    for idx, base_fid in enumerate(ordered_bases):
        candidates = sorted(
            refs_by_base[base_fid],
            key=lambda r: (0 if (int(r["flags"]) & 0x0400) else 1, int(r["fid"])),
        )
        primary = candidates[0]
        for extra in candidates[1:]:
            efid = int(extra["fid"])
            banish_stock_refs.append(
                {
                    "plugin": OFFICIAL_MASTERS[(efid >> 24) & 0xFF],
                    "form_id_hex": f"{efid & 0x00FFFFFF:06X}",
                    "form_key": f"{OFFICIAL_MASTERS[(efid >> 24) & 0xFF].lower()}:{efid & 0x00FFFFFF:06X}",
                }
            )

        npc = npcs[base_fid]
        race_fid = int(npc["race"])
        race_edid = races[race_fid]
        race_key, is_child = _HUMANOID_RACE_TO_KEY[race_edid]
        is_female = bool(int(npc["acbs_flags"]) & 0x00000001)

        vtck_rfid = _resolve_chain(base_fid, npcs, lvln_fids, "vtck")
        if vtck_rfid == 0:
            continue
        vtck_edid = vtyps.get(vtck_rfid, "")
        if "unique" in vtck_edid.lower() or not vtck_edid:
            vtck_rfid = _fallback_generic_vtck(race_key, is_female, is_child)
        doft_rfid = _resolve_chain(base_fid, npcs, lvln_fids, "doft")
        if doft_rfid == 0:
            doft_rfid = OTFT_CHILD_CLOTHES if is_child else OTFT_FARM_CLOTHES

        stock_npc_plugin = OFFICIAL_MASTERS[(base_fid >> 24) & 0xFF]
        stock_npc_local = base_fid & 0x00FFFFFF
        stock_npc_key = f"{stock_npc_plugin.lower()}:{stock_npc_local:06X}"

        p_achr_fid = int(primary["fid"])
        stock_achr_plugin = OFFICIAL_MASTERS[(p_achr_fid >> 24) & 0xFF]
        stock_achr_local = p_achr_fid & 0x00FFFFFF
        stock_achr_key = f"{stock_achr_plugin.lower()}:{stock_achr_local:06X}"

        res_num = len(residents) + 1
        new_npc_fid = FID_RESIDENT_NPC_BASE + res_num
        new_achr_fid = FID_RESIDENT_ACHR_BASE + res_num

        new_name_ru = _pick_unique_name(race_key, is_female, is_child, res_num + stock_npc_local, used_names)
        new_slug = _pick_unique_slug(new_name_ru, used_slugs)

        hint = meta_hints.get(stock_npc_key, {})
        raw_lvl = hint.get("level")
        if raw_lvl is None:
            raw_lvl = 1 if is_child else max(1, min(35, int(npc["acbs_level"] or 6)))
        else:
            raw_lvl = 1 if is_child else max(1, min(35, int(raw_lvl)))

        c_info = cells.get(int(primary["cell"]), {})
        cell_edid = str(c_info.get("edid") or "")
        cell_name = str(c_info.get("full") or "")
        lctn_name = lctns.get(int(c_info.get("lctn") or 0), "")
        wrld_name = wrlds.get(int(primary["wrld"]), "")
        location_ru = _infer_hold_location(cell_name, cell_edid, wrld_name, lctn_name)

        role = str(hint.get("role") or ("child" if is_child else "citizen"))
        home_terrain = str(hint.get("home_terrain") or cell_edid or "Tamriel")
        faction_id = str(
            hint.get("faction_id")
            or _infer_hold_faction_id(cell_edid, location_ru, stock_npc_plugin)
        )

        residents.append(
            {
                "resident_index": len(residents),
                "stock_npc_plugin": stock_npc_plugin,
                "stock_npc_local_hex": f"{stock_npc_local:06X}",
                "stock_npc_rfid": base_fid,
                "stock_npc_form_key": stock_npc_key,
                "stock_achr_plugin": stock_achr_plugin,
                "stock_achr_local_hex": f"{stock_achr_local:06X}",
                "stock_achr_rfid": p_achr_fid,
                "stock_achr_form_key": stock_achr_key,
                "new_npc_fid": new_npc_fid,
                "new_npc_local_hex": f"{new_npc_fid & 0x00FFFFFF:06X}",
                "new_npc_form_key": f"skylivesandbox.esp:{new_npc_fid & 0x00FFFFFF:06X}",
                "new_achr_fid": new_achr_fid,
                "new_achr_local_hex": f"{new_achr_fid & 0x00FFFFFF:06X}",
                "new_achr_form_key": f"skylivesandbox.esp:{new_achr_fid & 0x00FFFFFF:06X}",
                "new_name_ru": new_name_ru,
                "new_slug": new_slug,
                "race_key": race_key,
                "race_edid": race_edid,
                "race_rfid": race_fid,
                "vtck_rfid": vtck_rfid,
                "doft_rfid": doft_rfid,
                "is_female": is_female,
                "is_child": is_child,
                "level": int(raw_lvl),
                "role": role,
                "home_terrain": home_terrain,
                "faction_id": faction_id,
                "location_ru": location_ru,
                "cell_edid": cell_edid,
            }
        )

    if (dpath / "BPUFXelzazFollower.esp").is_file() or (dpath / "bpufxelzazfollower.esp").is_file():
        banish_stock_refs.append(
            {
                "plugin": "BPUFXelzazFollower.esp",
                "form_id_hex": "0198B7",
                "form_key": "bpufxelzazfollower.esp:0198B7",
            }
        )

    return residents, banish_stock_refs


__all__ = [
    "CLAS_CHILD",
    "CLAS_CITIZEN",
    "FID_RESIDENT_ACHR_BASE",
    "FID_RESIDENT_NPC_BASE",
    "KYWD_ACTOR_TYPE_NPC",
    "OFFICIAL_MASTERS",
    "OTFT_CHILD_CLOTHES",
    "OTFT_FARM_CLOTHES",
    "extract_stock_residents",
    "remap_esm_form_id",
]
