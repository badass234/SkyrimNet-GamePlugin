#!/usr/bin/env python3
"""Generate clean 21+ Russian SkyrimNet bio cards, CSV translations, and graph entries for new residents."""

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

TOOLS_DIR = Path(__file__).resolve().parent
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

from skylive_bio_common import (  # noqa: E402
    PROMPT_BLOCKS,
    RACE_RU,
    RACE_RU_F,
    ROLE_RU,
    compose_speech_style,
    normalize_name_key,
    obj_ref,
    render_prompt_card,
    validate_prompt_blocks,
)
from skyrimnet_memory_reset import ensure_safe_target_db  # noqa: E402

_PLACE_PREFIX_RU: tuple[tuple[str, str], ...] = (
    ("whiterun", "Вайтран"),
    ("solitude", "Солитьюд"),
    ("windhelm", "Виндхельм"),
    ("riften", "Рифтен"),
    ("markarth", "Маркарт"),
    ("falkreath", "Фолкрит"),
    ("morthal", "Морфал"),
    ("dawnstar", "Данстар"),
    ("winterhold", "Винтерхолд"),
    ("riverwood", "Ривервуд"),
    ("rorikstead", "Рорикстед"),
    ("ivarstead", "Айварстед"),
    ("dragonbridge", "Драконий Мост"),
    ("karthwasten", "Картвастен"),
    ("shorsstone", "Камень Шора"),
    ("darkwater", "Чёрный Брод"),
    ("kynesgrove", "Роща Кин"),
    ("oldhroldan", "Старый Хролдан"),
    ("mixwatermill", "Лесопилка «Смешанные Воды»"),
    ("angasmill", "Лесопилка Анги"),
    ("heartwoodmill", "Лесопилка Сердцелес"),
    ("largashbur", "Ларгашбур"),
    ("dushnikh", "Душник-Йал"),
    ("morkhazgur", "Мор Казгур"),
    ("narzulbur", "Нарзулбур"),
    ("ravenrock", "Воронья Скала"),
    ("dlc2rr", "Воронья Скала"),
    ("skaal", "Деревня Скаалов"),
    ("telmithryn", "Тель Митрин"),
    ("dlc1hunter", "Форт Стражи Рассвета"),
    ("dlc1vampire", "Замок Волкихар"),
    ("dlc2", "Солстхейм"),
)

_CHILD_TEMPERAMENTS: tuple[str, ...] = (
    "Любознательный и подвижный характер: охотно расспрашивает взрослых о ремёслах и дорогах.",
    "Спокойный и наблюдательный нрав, любит слушать истории у очага и помогать по мелким поручениям.",
    "Бойкий, открытый и дружелюбный характер, быстро находит общий язык со сверстниками и путниками.",
    "Старательный и вежливый нрав: уже учится простым хозяйственным делам и ценит доброе слово.",
)

_ADULT_TEMPERAMENTS: tuple[str, ...] = (
    "Уравновешенный, практичный и доброжелательный человек, привыкший к размеренному труду и честным отношениям.",
    "Наблюдательный и рассудительный характер: ценит порядок, спокойную беседу и надёжных соседей.",
    "Энергичный и открытый нрав, охотно делится городскими новостями и с уважением относится к делу.",
    "Сдержанный, трудолюбивый и честный человек, который дорожит своим ремеслом и спокойствием родного края.",
    "Приветливый и обстоятельный характер: знает цену времени, тёплому очагу и доброму соседству.",
)

_ROLE_ACTIVITIES: dict[str, tuple[str, str]] = {
    "merchant": ("ведёт торговые дела, проверяет припасы и общается с покупателями", "ведение учёта товаров, оценка качества изделий и переговоры"),
    "blacksmith": ("работает у наковальни и горна, куёт и чинит повседневную утварь и снаряжение", "кузнечное дело, закалка стали и работа с металлом"),
    "innkeeper": ("содержит гостеприимный очаг, следит за порядком и привечает путников", "ведение хозяйства, кулинария и умение поддержать любую беседу"),
    "carriage_driver": ("следит за повозкой, упряжью и состоянием трактов между владениями", "знание дорог Скайрима, обращение с лошадьми и выносливость"),
    "guard": ("несёт мирный дозор по улицам и следит за порядком в окрестностях", "наблюдательность, строевая выправка и охрана покоя горожан"),
    "guard_captain": ("координирует дозоры и отвечает за порядок во владении", "организация службы, знание округа и взвешенные решения"),
    "jarl_ruler": ("занимается делами владения, принимает посетителей и заботится о благополучии жителей", "управление поселением, дипломатия и знание местных нужд"),
    "steward": ("ведёт хозяйственные книги, распределяет запасы, принимает просителей, оформляет торговые грамоты и бумаги двора", "учёт казны, хозяйственное планирование, оформление грамот и порядок"),
    "housecarl": ("состоит на личной службе, отвечает за безопасность дома и поручения", "боевая подготовка, бдительность и верность долгу"),
    "priest": ("ухаживает за святилищем, наставляет прихожан и помогает нуждающимся", "знание обрядов Девяти, целительство и спокойное слово"),
    "mage": ("занимается изучением таинств, алхимических смесей и чар", "школа магии, работа с травами и чтение древних трактатов"),
    "court_mage": ("проводит исследования, хранит библиотеку и консультирует двор по вопросам магии", "теория и практика магии, зачарование и алхимия"),
    "bard": ("слагает песни, играет на лютне и радует жителей живыми историями", "музыка, декламация и память на старинные баллады"),
    "farmer": ("ухаживает за землёй, огородом и домашним скотом с рассвета до заката", "земледелие, заготовка припасов и уход за хозяйством"),
    "miner": ("трудится на жилах и в каменоломнях, добывая руду для кузниц", "работа с киркой, оценка породы и выносливость под землёй"),
    "hunter": ("промышляет в лесах и предгорьях, добывая дичь и пушнину для общины", "выслеживание зверя, меткая стрельба и знание троп"),
    "mercenary": ("берётся за сопровождение обозов и охрану на неспокойных дорогах", "фехтование, тактика охраны и осмотрительность в пути"),
    "adventurer": ("странствует по краю, изучает старинные дороги и делится вестями с таверн", "ориентирование на местности, походные навыки и самообладание"),
    "child": ("учится новому, помогает старшим по двору и играет на улицах поселения", "подвижность, живой ум и быстрая наблюдательность"),
    "citizen": ("живёт обычной размеренной жизнью горожанина, поддерживая порядок в своём доме", "домашнее хозяйство, ремесленные навыки и знание жизни поселения"),
}


def _clean_place_ru(res: dict[str, Any], terrains_by_id: dict[str, dict[str, Any]], faction_names_ru: dict[str, str]) -> tuple[str, str]:
    ht = str(res.get("home_terrain") or "")
    t_info = terrains_by_id.get(ht, {})
    place_ru = str(t_info.get("name_ru") or "").strip()
    if not place_ru:
        probe = f"{ht} {res.get('cell_edid', '')}".lower()
        for prefix, label in _PLACE_PREFIX_RU:
            if prefix in probe:
                place_ru = label
                break
    fid = str(res.get("faction_id") or "Hold_Whiterun")
    faction_ru = str(faction_names_ru.get(fid) or "Вольные жители Скайрима").strip()
    if not place_ru:
        place_ru = faction_ru or "Скайрим"
    return place_ru, faction_ru


def _child_label(race_key: str, is_female: bool) -> str:
    base = {
        "Nord": ("мальчик-норд", "девочка-нордка"),
        "Imperial": ("мальчик-имперец", "девочка-имперка"),
        "Breton": ("мальчик-бретонец", "девочка-бретонка"),
        "Redguard": ("мальчик-редгард", "девочка-редгардка"),
    }.get(race_key, ("ребёнок", "девочка"))
    return base[1] if is_female else base[0]


def _build_resident_blocks(
    res: dict[str, Any],
    *,
    place_ru: str,
    faction_ru: str,
    neighbors: list[dict[str, Any]],
) -> dict[str, str]:
    name = str(res["new_name_ru"])
    is_f = bool(res["is_female"])
    is_child = bool(res["is_child"])
    race_key = str(res.get("race") or "Nord")
    role = str(res.get("role") or ("child" if is_child else "citizen"))
    level = int(res.get("level") or 1)
    idx = int(res.get("resident_index") or 0)

    race_lbl = _child_label(race_key, is_f) if is_child else (RACE_RU_F if is_f else RACE_RU).get(race_key, "житель")
    role_lbl = ROLE_RU.get(role, "житель")
    act_desc, skill_desc = _ROLE_ACTIVITIES.get(role, _ROLE_ACTIVITIES["citizen"])

    neighbor_names = [str(n["new_name_ru"]) for n in neighbors[:3] if n.get("new_name_ru")]
    rel_lines: list[str] = []
    for n in neighbors[:4]:
        n_role = ROLE_RU.get(str(n.get("role") or "citizen"), "житель")
        rel_lines.append(f"- {n['new_name_ru']} ({n_role}, «{place_ru}»): добрые соседи и знакомые по повседневным делам")
    if not rel_lines:
        rel_lines.append(f"- Жители места «{place_ru}» и община «{faction_ru}»: добрососедские и деловые связи")

    pron_subj = "она" if is_f else "он"
    verb_lived = "провела" if is_f else "провёл"
    verb_grew = "выросла" if is_f else "вырос"
    verb_known = "известна" if is_f else "известен"
    verb_accustomed = "привыкла" if is_f else "привык"

    if is_child:
        temperament = _CHILD_TEMPERAMENTS[idx % len(_CHILD_TEMPERAMENTS)]
        appearance = (
            f"{name} выглядит на свои юные годы — аккуратная повседневная детская одежда по погоде Скайрима, "
            f"живой внимательный взгляд и ясное открытое лицо."
        )
        aspirations = (
            f"- Помогать старшим в месте «{place_ru}» и научиться полезному ремеслу\n"
            f"- Познакомиться поближе с местными ребятами и жителями\n"
            f"- Услышать добрые сказки и истории о далёких провинциях"
        )
        speech_style = (
            f"Говорит живо, искренне и с детским любопытством; обращается к старшим вежливо, "
            f"но может и брякнуть лишнее, не подумав. Делится простыми наблюдениями из жизни в «{place_ru}». "
            f"Пример реплики: «А правда, что за воротами видали дракона? Мне не разрешают туда ходить»."
        )
        background = (
            f"{name} — новый юный житель поселения «{place_ru}» ({faction_ru}), {verb_grew} в мирной обстановке "
            f"под присмотром старших соседей. С малых лет {pron_subj} привык{'ла' if is_f else ''} к северному небу, "
            f"помогает по несложным поручениям и открывает для себя повседневную жизнь города."
        )
    else:
        temperament = _ADULT_TEMPERAMENTS[idx % len(_ADULT_TEMPERAMENTS)]
        appearance = (
            f"{name} — {race_lbl} в добротной, подходящей для северного климата одежде и простом практичном снаряжении. "
            f"Во внешности чувствуется спокойная уверенность человека, занятого своим делом."
        )
        aspirations = (
            f"- Укреплять своё дело в месте «{place_ru}» и сохранять лад с соседями\n"
            f"- Обеспечивать достойный быт, избегая бессмысленных распрей\n"
            f"- Найти верных товарищей среди жителей общины «{faction_ru}»"
        )
        speech_style = compose_speech_style(
            role=role,
            race=race_key,
            home=place_ru,
            level=level,
        )
        nb_note = (
            f" В повседневных делах нередко пересекается с соседями — такими как {', '.join(neighbor_names)}."
            if neighbor_names
            else ""
        )
        background = (
            f"{name} обосновал{'ась' if is_f else 'ся'} в месте «{place_ru}» ({faction_ru}), где {verb_lived} не один год "
            f"в заботах и труде. Как {role_lbl}, {pron_subj} хорошо знает здешние улочки, лавки и обычаи, предпочитая "
            f"живое общение и честный труд любым интригам.{nb_note}"
        )
        stock_fk = str(((res.get("stock_npc") or {}).get("form_key")) or "").strip().lower()
        if str(res.get("cell_edid") or "") == "SolitudeBluePalace" and stock_fk in (
            "skyrim.esm:013274",
            "skyrim.esm:01326a",
            "skyrim.esm:0132aa",
        ):
            blue_palace_gen = obj_ref("loc:skyrim.esm:0x016A04", case="gen")
            blue_palace_pre = obj_ref("loc:skyrim.esm:0x016A04", case="pre")
            solitude_gen = obj_ref("loc:skyrim.esm:0x018A5A", case="gen")
            jarl_nom = obj_ref("npc:skylivesandbox.esp:0x00100D")
            jarl_ins = obj_ref("npc:skylivesandbox.esp:0x00100D", case="ins")
            steward_gen = obj_ref("npc:skylivesandbox.esp:0x001012", case="gen")
            steward_ins = obj_ref("npc:skylivesandbox.esp:0x001012", case="ins")
            mage_ins = obj_ref("npc:skylivesandbox.esp:0x001043", case="ins")
            falk_past_gen = obj_ref("npc:skyrim.esm:0x013274", case="gen", tense="past")
            if stock_fk == "skyrim.esm:013274":
                background += (
                    f" Служит управителем (стюардом) {blue_palace_gen} при правителе {jarl_nom}, сменив на этом "
                    f"посту прежнего стюарда {falk_past_gen} много лет назад; именно к нему обращаются просители, "
                    f"купцы и караванщики за торговыми грамотами, печатями и официальными бумагами {solitude_gen}."
                )
            elif stock_fk == "skyrim.esm:01326a":
                background += (
                    f" Правит в {blue_palace_pre} {solitude_gen} при поддержке управителя {steward_gen} (давно сменившего "
                    f"{falk_past_gen}) и придворного мага {mage_ins}."
                )
            elif stock_fk == "skyrim.esm:0132aa":
                background += (
                    f" Состоит при дворе {blue_palace_gen} вместе с правителем {jarl_ins} и управителем "
                    f"{steward_ins}, который давно сменил прежнего стюарда {falk_past_gen} и ведает "
                    f"казной, бумагами и торговыми разрешениями."
                )

    summary = (
        f"{name} — {race_lbl} ({role_lbl}, ур. {level}), постоянный житель места «{place_ru}» "
        f"({faction_ru}). Ежедневно {act_desc}."
    )
    interject_summary = (
        f"{name} охотно включается в разговор о жизни в «{place_ru}», ремёслах, погоде, "
        f"новостях общины «{faction_ru}» и повседневных заботах жителей."
    )
    occupation = (
        f"Основное занятие — {role_lbl} в локации «{place_ru}» ({faction_ru}). "
        f"В течение дня {act_desc}; {verb_known} в округе как надёжный человек, {verb_accustomed} к свободному живому укладу."
    )
    skills = (
        f"- Практическое умение в роли «{role_lbl}» (уровень подготовки: {level}): {skill_desc}\n"
        f"- Хорошее знание распорядка, улочек и жителей места «{place_ru}»\n"
        f"- Житейская смекалка и умение поддержать содержательный разговор"
    )

    return {
        "summary": summary,
        "interject_summary": interject_summary,
        "background": background,
        "personality": temperament,
        "appearance": appearance,
        "aspirations": aspirations,
        "relationships": "\n".join(rel_lines),
        "occupation": occupation,
        "skills": skills,
        "speech_style": speech_style,
    }


def _upsert_residents_in_graph(
    graph_db_path: Path,
    residents_enriched: list[dict[str, Any]],
    *,
    allow_live_data: bool = False,
) -> dict[str, int]:
    """Upsert new resident nodes and bidirectional neighbor edges into `entity_graph_skylive.db`."""
    ensure_safe_target_db(graph_db_path, allow_live_data=allow_live_data)
    if not graph_db_path.is_file():
        return {"nodes_upserted": 0, "edges_upserted": 0}

    con = sqlite3.connect(str(graph_db_path), timeout=30.0)
    try:
        cols = {row[1] for row in con.execute("PRAGMA table_info(nodes)").fetchall()}
        if "node_id" not in cols:
            return {"nodes_upserted": 0, "edges_upserted": 0}

        upsert_rows: list[tuple[Any, ...]] = []
        by_group: dict[str, list[dict[str, Any]]] = {}
        for res in residents_enriched:
            node_id = str(res["new_achr"]["form_key"]).lower()
            name = str(res["new_name_ru"])
            norm = normalize_name_key(name)
            edid = str(res["editor_id"])
            gender = "F" if res["is_female"] else "M"
            place_ru = str(res["_place_ru"])
            factions = [str(res["faction_id"]), f"role:{res['role']}", "SkyLive_ResidentFaction"]
            first_tok = name.split()[0] if " " in name else ""
            aliases = [first_tok] if len(first_tok) >= 3 else []
            meta = {
                "skylive_resident": True,
                "resident_index": int(res["resident_index"]),
                "new_npc_form_key": res["new_npc"]["form_key"],
                "new_achr_form_key": node_id,
                "stock_npc_form_key": res["stock_npc"]["form_key"],
                "stock_achr_form_key": res["stock_achr"]["form_key"],
                "race": res["race"],
                "is_child": bool(res["is_child"]),
                "role": res["role"],
                "level": int(res["level"]),
                "home_terrain": res["home_terrain"],
                "location_ru": place_ru,
                "faction_id": res["faction_id"],
            }
            upsert_rows.append(
                (
                    node_id,
                    name,
                    norm,
                    edid,
                    gender,
                    1,
                    1,
                    place_ru,
                    json.dumps(factions, ensure_ascii=False),
                    json.dumps(aliases, ensure_ascii=False),
                    json.dumps(meta, ensure_ascii=False),
                )
            )
            grp_key = str(res.get("cell_edid") or res.get("home_terrain") or place_ru)
            by_group.setdefault(grp_key, []).append(res)

        con.executemany(
            """
            INSERT INTO nodes(
                node_id, name, normalized_name, editor_id, gender,
                is_unique, is_alive, location, factions_json, aliases_json, metadata_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(node_id) DO UPDATE SET
                name = excluded.name,
                normalized_name = excluded.normalized_name,
                editor_id = excluded.editor_id,
                gender = excluded.gender,
                is_unique = excluded.is_unique,
                is_alive = excluded.is_alive,
                location = excluded.location,
                factions_json = excluded.factions_json,
                aliases_json = excluded.aliases_json,
                metadata_json = excluded.metadata_json
            """,
            upsert_rows,
        )

        con.execute("DELETE FROM edges WHERE source = 'skylive_res_loc'")
        edges_rows: dict[str, tuple[Any, ...]] = {}
        for grp_key, group in sorted(by_group.items()):
            if len(group) < 2:
                continue
            gsize = len(group)
            capped = group[:16]
            anchor = capped[0]
            anc_id = str(anchor["new_achr"]["form_key"]).lower()
            loc_ru = str(anchor["_place_ru"])
            for peer in capped[1:]:
                peer_id = str(peer["new_achr"]["form_key"]).lower()
                pair = sorted([anc_id, peer_id])
                for suffix, s_id, d_id in (("f", anc_id, peer_id), ("r", peer_id, anc_id)):
                    eid = f"skylive_res_loc:{grp_key}:{pair[0]}:{pair[1]}:{suffix}"
                    if eid not in edges_rows:
                        edges_rows[eid] = (
                            eid,
                            s_id,
                            d_id,
                            "same_location",
                            "",
                            "co_resident",
                            0,
                            loc_ru,
                            gsize,
                            0.0,
                            "skylive_res_loc",
                            json.dumps({"group": grp_key}, ensure_ascii=False),
                        )

        if edges_rows:
            con.executemany(
                """
                INSERT INTO edges(
                    edge_id, src, dst, edge_type, quest_id, role,
                    direct_participant, location, group_size, timestamp, source, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(edge_id) DO UPDATE SET
                    location = excluded.location,
                    group_size = excluded.group_size,
                    metadata_json = excluded.metadata_json
                """,
                list(edges_rows.values()),
            )

        con.commit()
        con.execute("PRAGMA wal_checkpoint(TRUNCATE);")
        con.execute("PRAGMA journal_mode=DELETE;")
        con.commit()
        return {"nodes_upserted": len(upsert_rows), "edges_upserted": len(edges_rows)}
    finally:
        con.close()


def generate_resident_cards(
    *,
    sandbox_manifest_path: Path,
    bundle_dir: Path,
    snapshot_path: Path | None = None,
    migrant_manifest_path: Path | None = None,
    graph_db_path: Path | None = None,
    allow_live_data: bool = False,
) -> dict[str, Any]:
    """
    Generate `.prompt` character cards, SkyrimNet unique/generic translation CSVs,
    and graph nodes for all replaced residents in `skylive_sandbox_manifest.json`.
    """
    manifest = json.loads(sandbox_manifest_path.read_text(encoding="utf-8"))
    residents: list[dict[str, Any]] = list(manifest.get("resident_replacements") or [])

    terrains_by_id: dict[str, dict[str, Any]] = {}
    faction_names_ru: dict[str, str] = {}
    if snapshot_path and snapshot_path.is_file():
        snap = json.loads(snapshot_path.read_text(encoding="utf-8"))
        terrains_by_id = {t["id"]: t for t in snap.get("smart_terrains", []) if t.get("id")}
        faction_names_ru = dict(snap.get("faction_names_ru") or {})

    # Group residents by settlement/cell to build reciprocal new-resident neighborhoods
    by_settlement: dict[str, list[dict[str, Any]]] = {}
    enriched: list[dict[str, Any]] = []
    for res in residents:
        place_ru, faction_ru = _clean_place_ru(res, terrains_by_id, faction_names_ru)
        copy_r = dict(res)
        copy_r["_place_ru"] = place_ru
        copy_r["_faction_ru"] = faction_ru
        enriched.append(copy_r)
        grp_key = str(res.get("cell_edid") or res.get("home_terrain") or place_ru)
        by_settlement.setdefault(grp_key, []).append(copy_r)

    chars_dir = bundle_dir / "prompts" / "characters"
    unique_csv_dir = bundle_dir / "prompts" / "translation" / "unique"
    generic_csv_dir = bundle_dir / "prompts" / "translation" / "generic"
    chars_dir.mkdir(parents=True, exist_ok=True)
    unique_csv_dir.mkdir(parents=True, exist_ok=True)
    generic_csv_dir.mkdir(parents=True, exist_ok=True)

    unique_rows: list[list[str]] = []
    generic_rows: list[list[str]] = []
    cards_written = 0

    for res in enriched:
        grp_key = str(res.get("cell_edid") or res.get("home_terrain") or res["_place_ru"])
        neighbors = [n for n in by_settlement.get(grp_key, []) if n["resident_index"] != res["resident_index"]]
        blocks = _build_resident_blocks(
            res,
            place_ru=res["_place_ru"],
            faction_ru=res["_faction_ru"],
            neighbors=neighbors,
        )
        ok, errs = validate_prompt_blocks(blocks)
        if not ok:
            raise ValueError(f"Invalid prompt card for resident {res['resident_index']}: {errs}")

        new_npc_hex6 = str(res["new_npc"]["form_id_hex"]).upper().zfill(6)[-6:]
        new_achr_hex6 = str(res["new_achr"]["form_id_hex"]).upper().zfill(6)[-6:]
        suffix3 = new_achr_hex6[-3:]
        slug = str(res["new_slug"]).strip()
        filename = f"{slug}_{suffix3}.prompt"
        header = (
            f"SkyLive Resident Idx={res['resident_index']} Form=skylivesandbox.esp:{new_achr_hex6} "
            f"Base=skylivesandbox.esp:{new_npc_hex6}"
        )
        rendered = render_prompt_card(
            blocks,
            header_comment=header,
            lore_owner=f"npc:skylivesandbox.esp:0x{new_npc_hex6}",
        )
        (chars_dir / filename).write_text(rendered, encoding="utf-8", newline="\n")
        cards_written += 1

        unique_rows.append(["SkyLiveSandbox.esp", new_achr_hex6, slug])
        generic_rows.append(["SkyLiveSandbox.esp", new_npc_hex6, slug])

    # Include active migrants in generic translation CSV (`0008XX -> <slug>_<8XX>.prompt`)
    migrant_csv_count = 0
    if migrant_manifest_path and migrant_manifest_path.is_file():
        mm = json.loads(migrant_manifest_path.read_text(encoding="utf-8"))
        for slot in mm.get("slots", []):
            pfile = str(slot.get("prompt_file") or "").strip()
            fk = str(slot.get("form_key") or "").strip()
            if not pfile or ":" not in fk or "_" not in pfile:
                continue
            npc_hex6 = fk.split(":", 1)[1].strip().upper().zfill(6)[-6:]
            mslug = pfile[:-7].rsplit("_", 1)[0] if pfile.endswith(".prompt") else pfile.rsplit("_", 1)[0]
            if mslug:
                generic_rows.append(["SkyLiveSandbox.esp", npc_hex6, mslug])
                migrant_csv_count += 1

    unique_csv_path = unique_csv_dir / "90_skylive_residents.csv"
    with unique_csv_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, quoting=csv.QUOTE_ALL, lineterminator="\n")
        w.writerow(["pluginName", "refId", "sanitizedEnglishKey"])
        w.writerows(unique_rows)

    generic_csv_path = generic_csv_dir / "90_skylive_residents.csv"
    with generic_csv_path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh, lineterminator="\n")
        w.writerow(["pluginName", "formId", "sanitizedEnglishKey"])
        w.writerows(generic_rows)

    graph_stats = {"nodes_upserted": 0, "edges_upserted": 0}
    if graph_db_path is not None:
        graph_stats = _upsert_residents_in_graph(
            graph_db_path, enriched, allow_live_data=allow_live_data
        )

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "cards_written": cards_written,
        "unique_csv": str(unique_csv_path),
        "unique_csv_rows": len(unique_rows),
        "generic_csv": str(generic_csv_path),
        "generic_csv_rows": len(generic_rows),
        "migrant_csv_rows": migrant_csv_count,
        "graph_nodes_upserted": graph_stats["nodes_upserted"],
        "graph_edges_upserted": graph_stats["edges_upserted"],
    }


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Generate SkyLive resident .prompt cards and SkyrimNet CSVs")
    p.add_argument("--manifest", default="src/skylive/output/stage3/skylive_sandbox_manifest.json")
    p.add_argument("--bundle-dir", default="src/skylive/output/stage5/skylive_skyrimnet_bundle")
    p.add_argument("--snapshot", default="src/skylive/output/worldgen_snapshot.json")
    p.add_argument("--migrant-manifest", default="src/skylive/output/stage2/migrant_manifest.json")
    p.add_argument("--graph-db", default="")
    p.add_argument("--allow-live-data", action="store_true")
    return p.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    rep = generate_resident_cards(
        sandbox_manifest_path=Path(args.manifest),
        bundle_dir=Path(args.bundle_dir),
        snapshot_path=Path(args.snapshot) if args.snapshot else None,
        migrant_manifest_path=Path(args.migrant_manifest) if args.migrant_manifest else None,
        graph_db_path=Path(args.graph_db) if args.graph_db else None,
        allow_live_data=bool(args.allow_live_data),
    )
    print(
        f"Resident cards generated: cards={rep['cards_written']} | "
        f"unique_csv={rep['unique_csv_rows']} | generic_csv={rep['generic_csv_rows']} | "
        f"graph_nodes={rep['graph_nodes_upserted']} edges={rep['graph_edges_upserted']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
