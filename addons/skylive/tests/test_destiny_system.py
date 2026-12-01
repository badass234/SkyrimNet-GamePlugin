#!/usr/bin/env python3
"""Comprehensive offline-mocked verification tests for SkyLive Hidden Destiny & Patron Goddess Voice."""

from __future__ import annotations

import http.server
import json
import os
import re
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[3]
TOOLS_DIR = ROOT_DIR / "src" / "skylive" / "tools"
STAGE2_DIR = ROOT_DIR / "src" / "skylive" / "output" / "stage2"
DATA_DIR = ROOT_DIR / "Data"
SKYRIMNET_DATA_DIR = DATA_DIR / "SKSE" / "Plugins" / "SkyrimNet" / "data"
SNAPSHOT_PATH = ROOT_DIR / "src" / "skylive" / "output" / "worldgen_snapshot.json"
WORLD_GRAPH_PATH = ROOT_DIR / "src" / "skylive" / "data" / "world_graph.json"
SANDBOX_MANIFEST_PATH = ROOT_DIR / "src" / "skylive" / "output" / "stage3" / "skylive_sandbox_manifest.json"

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import skylive_bio_common  # noqa: E402
import skylive_destiny_gen  # noqa: E402
import skylive_skyrimnet_bridge  # noqa: E402
import skyrimnet_memory_reset  # noqa: E402
from sync_entity_graph import clone_sqlite_db  # noqa: E402


def _check_inja_syntax_safety(txt: str) -> None:
    """Validate balanced Inja blocks, actorUUID usage, and absence of section markers or Python tuple `in`."""
    depth = 0
    for tag in re.findall(r"\{%\s*(if\b|elif\b|else\b|endif\b)", txt):
        if tag == "if":
            depth += 1
        elif tag == "endif":
            depth -= 1
            if depth < 0:
                raise AssertionError("Unmatched {% endif %} in prompt template")
        elif tag in ("elif", "else") and depth <= 0:
            raise AssertionError(f"{{% {tag} %}} outside open {{% if %}}")
    if depth != 0:
        raise AssertionError(f"Unclosed {{% if %}} blocks remaining: depth={depth}")
    if re.search(r"\bnpc\.UUID\b", txt):
        raise AssertionError("character_bio submodule must use actorUUID, never npc.UUID")
    if re.search(r"\[[ \t]*(?:system|end system|user|end user|cache|end cache)[ \t]*\]", txt, re.IGNORECASE):
        raise AssertionError("character_bio submodule must NEVER contain [ system ]/[ cache ]/[ user ] markers")
    if re.search(r"\brender_mode\s+in\s*\(", txt):
        raise AssertionError("Invalid Inja tuple membership `render_mode in (...)`")


def _stage_env(tmp_root: Path) -> dict[str, Path]:
    stage_dir = tmp_root / "stage5"
    bundle_dir = stage_dir / "skylive_skyrimnet_bundle"
    (bundle_dir / "prompts" / "characters").mkdir(parents=True, exist_ok=True)
    (bundle_dir / "prompts" / "submodules" / "character_bio").mkdir(parents=True, exist_ok=True)
    (stage_dir / "skypatcher").mkdir(parents=True, exist_ok=True)
    (stage_dir / "runtime").mkdir(parents=True, exist_ok=True)

    src_manifest = json.loads((STAGE2_DIR / "migrant_manifest.json").read_text(encoding="utf-8"))
    (stage_dir / "migrant_manifest.json").write_text(
        json.dumps(src_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    graph_db = stage_dir / "entity_graph_skylive.db"
    clone_sqlite_db(STAGE2_DIR / "entity_graph_skylive.db", graph_db)

    sn_db = stage_dir / "skyrimnet_staged.db"
    skyrimnet_memory_reset.create_minimal_skyrimnet_db(sn_db)

    return {
        "stage_dir": stage_dir,
        "bundle_dir": bundle_dir,
        "graph_db": graph_db,
        "sn_db": sn_db,
        "event_log": stage_dir / "runtime" / "runtime_events.jsonl",
        "live_state": stage_dir / "runtime" / "live_world_state.json",
        "conv_log": stage_dir / "conversation_log.log",
        "hints_json": stage_dir / "runtime" / "patron_runtime_hints.json",
        "destiny_dir": stage_dir / "runtime" / "destiny",
    }


def _sample_init_event(
    save_id: str = "save_test_001",
    *,
    deity_key: str = "azura",
    patron_origin: str = "chosen",
    faith_state: str = "faithful",
    is_rare: bool = False,
) -> dict[str, Any]:
    d_info = skylive_destiny_gen.resolve_deity_info(deity_key)
    return {
        "seq": 1,
        "event": "player_destiny_init",
        "destiny_save_id": save_id,
        "player_name": "Артёмка",
        "player_race_edid": "Khajiit",
        "player_race_ru": "каджит",
        "player_gender": "male",
        "start_cell_edid": "SolitudeWinkingSkeever",
        "start_location_edid": "SolitudeLocation",
        "start_location_ru": "Солитьюд",
        "equipped_items": ["FineClothes", "IronDagger"],
        "patron_deity_key": d_info["deity_key"],
        "patron_entity_name": d_info["entity_name"],
        "patron_display_name_ru": d_info["display_name_ru"],
        "patron_origin": patron_origin,
        "faith_state": faith_state,
        "favor_pct": 35.0 if faith_state == "faithful" else 0.0,
        "is_rare_wintersun_deity": is_rare,
        "tick": 345610,
        "date_ru": "17 Последнего зерна, 4Э 211, 09:00",
    }


class SkyLiveDestinyTestSuite(unittest.TestCase):
    def test_01_deity_registry_config_and_world_style_extraction(self) -> None:
        """Verify 31 base + 21 rare deities, Jephre->yffre alias, OpenRouter config & style rules."""
        self.assertEqual(len(skylive_destiny_gen.BASE_DEITY_KEYS), 31)
        self.assertEqual(len(skylive_destiny_gen.RARE_WINTERSUN_DEITY_KEYS), 21)
        self.assertEqual(skylive_destiny_gen.canonical_deity_key("Jephre"), "yffre")
        self.assertEqual(skylive_destiny_gen.canonical_deity_key("Tall Papa"), "tall_papa")
        self.assertEqual(skylive_destiny_gen.canonical_deity_key("St. Alessia"), "st_alessia")
        self.assertEqual(skylive_destiny_gen.canonical_deity_key("the Animal Gods"), "totems")
        self.assertEqual(skylive_destiny_gen.canonical_deity_key("the Magna-Ge'"), "the_magna_ge")
        self.assertEqual(skylive_destiny_gen.canonical_deity_key("the HoonDing"), "hoon_ding")
        self.assertEqual(skylive_destiny_gen.canonical_deity_key("Z'en"), "zen")
        self.assertEqual(skylive_destiny_gen.canonical_deity_key("Auri-El"), "auriel")
        self.assertEqual(skylive_destiny_gen.canonical_deity_key("HermaMora"), "hermaeus_mora")

        cfg = skylive_destiny_gen.resolve_llm_config()
        if skylive_destiny_gen.DEFAULT_OPENROUTER_YAML.is_file():
            self.assertTrue(cfg["model"])
            self.assertNotIn("://127.0.0.1", cfg["api_url"])
        else:
            self.assertEqual(cfg["model"], "mistralai/mistral-medium-3-5")
        self.assertEqual(cfg["api_url"], "https://openrouter.ai/api/v1/chat/completions")

        cfg_ovr = skylive_destiny_gen.resolve_llm_config(model_override="custom/test-model")
        self.assertEqual(cfg_ovr["model"], "custom/test-model")

        rules = skylive_destiny_gen.extract_world_style_rules(deity_key="nocturnal")
        self.assertIn("21+", rules["combined_system_rules_ru"])
        self.assertIn("женщины", rules["combined_system_rules_ru"])
        self.assertNotIn("{{", rules["combined_system_rules_ru"])
        self.assertNotIn("{%", rules["combined_system_rules_ru"])
        self.assertIn("Ноктюрнал", rules["deity"]["lore_ru"])

    def test_02_four_stage_llm_cascade_and_strict_graph_validation(self) -> None:
        """Verify 4-stage cascade replaces hallucinated/child/dead NPCs & fake locations with real SkyLive data."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_env(Path(td))
            grounding = skylive_destiny_gen.load_world_grounding(
                world_graph_path=WORLD_GRAPH_PATH,
                snapshot_path=SNAPSHOT_PATH,
                graph_db_path=env["graph_db"],
                sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
            )
            valid_npc = grounding["talkable_npcs"][0]
            valid_loc = next(iter(grounding["terrains_by_id"].values()))

            # Find a real child node & mark one real adult NPC dead to test rejection
            con = sqlite3.connect(str(env["graph_db"]))
            child_row = con.execute(
                "SELECT node_id, name FROM nodes WHERE factions_json LIKE '%role:child%' LIMIT 1"
            ).fetchone()
            dead_adult = grounding["talkable_npcs"][1]
            con.execute("UPDATE nodes SET is_alive = 0 WHERE node_id = ?", (dead_adult["graph_node_id"],))
            con.commit()
            con.close()

            calls: list[str] = []

            def fake_llm(stage_name: str, system_prompt: str, user_prompt: str, model: str = "") -> dict[str, Any]:
                calls.append(stage_name)
                if stage_name == "stage1_concept":
                    return {
                        "core_concept_ru": "Опальный счетовод торговой пристани, скрывавший поддельные судовые накладные.",
                        "social_stratum_ru": "портовый счетовод",
                        "amnesia_trigger_short_ru": "яд паслёна и удар веслом в доках Солитьюда",
                        "patron_bond_theme_ru": "теневая расплата Ноктюрнал за украденную расписку",
                        "anti_cliche_hook_ru": "Бытовая афера с портовой таможней.",
                    }
                if stage_name == "stage2_dossier":
                    return {
                        "childhood_origin_ru": "Вырос среди каботажных барж, с детства таскал уголь и сверял портовые списки.",
                        "turning_point_ru": "Подменил опись груза эбонита и выдал напарника страже.",
                        "dark_secrets_ru": "Убил доносчика на пирсе и присвоил чужую закладную.",
                        "contradictory_traits_ru": ["Скуп до дрожи, но не бьёт бродячих кошек."],
                        "bodily_reflexes_ru": "Невольно проверяет внутренний шов куртки у левого ребра.",
                        "external_bearing_ru": "Холодный бегающий взгляд, сутулая стойка портового писца, шрам на скуле.",
                        "old_debts_enemies_ru": "Долг в 400 септимов синдикату скупщиков.",
                        "amnesia_cause_ru": "СЕКРЕТ_АМНЕЗИИ: подельник подмешал дурманный настой в вино.",
                        "patron_hidden_motive_ru": "СЕКРЕТ_МОТИВА: богиня хочет вытащить закладную из тайника.",
                        "amnesia_facts_ru": "Ты очнулся в Солитьюде без памяти; при тебе только одежда и кинжал.",
                    }
                if stage_name == "stage3_chapters":
                    chapters = []
                    for i in range(1, 8):
                        # Mix valid + hallucinated + child + dead anchors; validator must repair invalid ones
                        locs_in = (
                            [{"terrain_id": valid_loc["terrain_id"], "location_edid": valid_loc["location_edid"], "name_ru": valid_loc["name_ru"]}]
                            if i == 1
                            else [{"terrain_id": "FakeHallucinatedDungeon99", "location_edid": "FakeCell99", "name_ru": "Выдуманный замок"}]
                        )
                        npcs_in = []
                        if i == 1:
                            npcs_in = [{"form_key": valid_npc["form_key"], "name_ru": valid_npc["name_ru"]}]
                        elif i == 2 and child_row:
                            npcs_in = [{"form_key": child_row[0], "name_ru": child_row[1]}]
                        elif i == 3:
                            npcs_in = [{"form_key": dead_adult["form_key"], "name_ru": dead_adult["name_ru"]}]
                        else:
                            npcs_in = [{"form_key": "skyrim.esm:FFFFFF", "name_ru": "Выдуманный Плешивый Легионер"}]
                        chapters.append(
                            {
                                "chapter_index": i,
                                "title_ru": f"Глава {i} тест",
                                "secret_truth_ru": f"СЕКРЕТ_ГЛАВЫ_{i}: тайный сговор на пирсе.",
                                "recalled_summary_ru": f"ВСПОМНИЛОСЬ_ГЛАВА_{i}: обрывок портовой ночи.",
                                "patron_hint_faithful_ru": f"Почувствуй сырой запах соли и верёвок у нужного порога (глава {i}).",
                                "patron_hint_unaligned_ru": f"Неприсягнувший намёк главы {i}.",
                                "patron_taunt_abandoned_ru": f"Холодный отказ главы {i}.",
                                "patron_taunt_apostate_ru": f"Кара отступнику в главе {i}: ни слова помощи!",
                                "anchor_locations": locs_in,
                                "anchor_npcs": npcs_in,
                                "unlock_rule": {"kind": "location_visit" if i % 2 == 1 else "npc_dialogue"},
                            }
                        )
                    return {"chapters": chapters}
                if stage_name == "stage4_echoes":
                    return {"echo_fragments": {valid_npc["form_key"]: "Он косится на твой кинжал, вспоминая ночную сделку в порту."}}
                return {}

            init_ev = _sample_init_event(deity_key="nocturnal", patron_origin="random", faith_state="unaligned")
            dossier = skylive_destiny_gen.generate_destiny_dossier(
                init_ev,
                world_graph_path=WORLD_GRAPH_PATH,
                snapshot_path=SNAPSHOT_PATH,
                graph_db_path=env["graph_db"],
                sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
                llm_fn=fake_llm,
            )
            self.assertEqual(calls, ["stage1_concept", "stage2_dossier", "stage3_chapters", "stage4_echoes"])
            self.assertEqual(dossier["generation_mode"], "llm_cascade")
            self.assertEqual(len(dossier["chapters"]), 7)
            self.assertGreaterEqual(len(dossier["anchor_npcs"]), 3)
            self.assertLessEqual(len(dossier["anchor_npcs"]), 5)

            # Verify zero hallucinated, child, or dead NPCs survived validation
            ground_after = skylive_destiny_gen.load_world_grounding(
                world_graph_path=WORLD_GRAPH_PATH,
                snapshot_path=SNAPSHOT_PATH,
                graph_db_path=env["graph_db"],
                sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
            )
            for anc in dossier["anchor_npcs"]:
                self.assertIn(anc["form_key"].lower(), ground_after["npc_by_fk"])
                self.assertNotEqual(anc["form_key"], dead_adult["form_key"])
                if child_row:
                    self.assertNotEqual(anc["name_ru"], child_row[1])
            for ch in dossier["chapters"]:
                for aloc in ch["anchor_locations"]:
                    self.assertIn(aloc["terrain_id"], ground_after["terrains_by_id"])

    def test_03_spoiler_isolation_in_0137_and_target_mode(self) -> None:
        """Verify 0137 never leaks future secrets, patron motive, or inner memories in target mode."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_env(Path(td))
            init_ev = _sample_init_event(deity_key="azura", patron_origin="chosen", faith_state="faithful")
            dossier = skylive_destiny_gen.generate_destiny_dossier(
                init_ev,
                world_graph_path=WORLD_GRAPH_PATH,
                snapshot_path=SNAPSHOT_PATH,
                graph_db_path=env["graph_db"],
                sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
                offline=True,
            )
            # Inject Inja injection probes + unmistakable secret markers
            dossier["stage2_dossier"]["amnesia_cause_ru"] = "УНИКАЛЬНЫЙ_СЕКРЕТ_АМНЕЗИИ {{ bad_tag }}"
            dossier["stage2_dossier"]["patron_hidden_motive_ru"] = "УНИКАЛЬНЫЙ_МОТИВ_БОГИНИ {% set evil=1 %}"
            dossier["stage2_dossier"]["dark_secrets_ru"] = "УНИКАЛЬНАЯ_ТЁМНАЯ_ТАЙНА"
            dossier["stage2_dossier"]["old_debts_enemies_ru"] = "УНИКАЛЬНЫЙ_ДОЛГ_ВРАГАМ"
            dossier["stage2_dossier"]["bodily_reflexes_ru"] = "РЕФЛЕКС_АМНЕЗИИ {{x}}"
            dossier["stage2_dossier"]["external_bearing_ru"] = "ВНЕШНЯЯ_ВЫПРАВКА_ТОЛЬКО"
            for ch in dossier["chapters"]:
                idx = ch["chapter_index"]
                ch["secret_truth_ru"] = f"СЕКРЕТНАЯ_ПРАВДА_ГЛАВЫ_{idx}"
                ch["recalled_summary_ru"] = f"ВОСПОМИНАНИЕ_ГЛАВЫ_{idx}"

            # Locked state (0 chapters unlocked)
            p0137_locked = skylive_destiny_gen.render_player_destiny_submodule(dossier)
            _check_inja_syntax_safety(p0137_locked)
            self.assertNotIn("{{", p0137_locked)
            self.assertNotIn("УНИКАЛЬНЫЙ_СЕКРЕТ_АМНЕЗИИ", p0137_locked)
            self.assertNotIn("УНИКАЛЬНЫЙ_МОТИВ_БОГИНИ", p0137_locked)
            self.assertNotIn("УНИКАЛЬНАЯ_ТЁМНАЯ_ТАЙНА", p0137_locked)
            self.assertNotIn("УНИКАЛЬНЫЙ_ДОЛГ_ВРАГАМ", p0137_locked)
            for idx in range(1, 8):
                self.assertNotIn(f"СЕКРЕТНАЯ_ПРАВДА_ГЛАВЫ_{idx}", p0137_locked)
                self.assertNotIn(f"ВОСПОМИНАНИЕ_ГЛАВЫ_{idx}", p0137_locked)
            self.assertIn("РЕФЛЕКС_АМНЕЗИИ", p0137_locked)
            self.assertIn("ВНЕШНЯЯ_ВЫПРАВКА_ТОЛЬКО", p0137_locked)

            # Unlock chapter 1 only: only recalled_summary of chapter 1 appears; secret_truth & chapters 2..7 stay hidden!
            dossier["progression"]["unlocked_chapters"] = [1]
            dossier["progression"]["current_chapter_index"] = 2
            p0137_ch1 = skylive_destiny_gen.render_player_destiny_submodule(dossier)
            _check_inja_syntax_safety(p0137_ch1)
            self.assertIn("ВОСПОМИНАНИЕ_ГЛАВЫ_1", p0137_ch1)
            self.assertNotIn("СЕКРЕТНАЯ_ПРАВДА_ГЛАВЫ_1", p0137_ch1)
            for idx in range(2, 8):
                self.assertNotIn(f"ВОСПОМИНАНИЕ_ГЛАВЫ_{idx}", p0137_ch1)
                self.assertNotIn(f"СЕКРЕТНАЯ_ПРАВДА_ГЛАВЫ_{idx}", p0137_ch1)

            # Target / dialogue_target branch must NOT contain full-mode secrets or recalled memories
            target_branch = p0137_ch1.split('render_mode == "target"', 1)[1]
            self.assertIn("ВНЕШНЯЯ_ВЫПРАВКА_ТОЛЬКО", target_branch)
            self.assertNotIn("ВОСПОМИНАНИЕ_ГЛАВЫ_1", target_branch)
            self.assertNotIn("РЕФЛЕКС_АМНЕЗИИ", target_branch)

    def test_04_patron_faith_states_and_strict_apostate_refusal_in_0138(self) -> None:
        """Verify 0138 behavioral directives for faithful, apostate refusal, and ever_betrayed memory."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_env(Path(td))
            init_ev = _sample_init_event(deity_key="mara", patron_origin="chosen", faith_state="faithful")
            dossier = skylive_destiny_gen.generate_destiny_dossier(
                init_ev,
                world_graph_path=WORLD_GRAPH_PATH,
                snapshot_path=SNAPSHOT_PATH,
                graph_db_path=env["graph_db"],
                sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
                offline=True,
            )
            dossier["chapters"][0]["patron_hint_faithful_ru"] = "СЕКРЕТНЫЙ_НАМЁК_ПУТИ_ГЛАВА_1"
            dossier["chapters"][0]["patron_taunt_apostate_ru"] = "УГРОЗА_ОТСТУПНИКУ_МАРА"

            # Faithful
            p0138_f = skylive_destiny_gen.render_patron_voice_submodule(dossier)
            _check_inja_syntax_safety(p0138_f)
            self.assertIn('decnpc(actorUUID).isVirtual', p0138_f)
            self.assertIn("СЕКРЕТНЫЙ_НАМЁК_ПУТИ_ГЛАВА_1", p0138_f)
            self.assertNotIn("ЗАПРЕТ НА ПОМОЩЬ", p0138_f)

            # Switch to Apostate serving Molag Bal
            skylive_destiny_gen.apply_patron_state_update(
                dossier,
                {
                    "event": "patron_state_update",
                    "destiny_save_id": dossier["destiny_save_id"],
                    "faith_state": "apostate",
                    "rival_deity_key": "molag_bal",
                    "rival_display_name_ru": "Молаг Бал",
                    "ever_betrayed": True,
                    "favor_pct": 0.0,
                },
            )
            p0138_a = skylive_destiny_gen.render_patron_voice_submodule(dossier)
            _check_inja_syntax_safety(p0138_a)
            self.assertIn("РЕЖИМ ОТСТУПНИКА", p0138_a)
            self.assertIn("СТРОЖАЙШИЙ ЗАПРЕТ НА ПОМОЩЬ", p0138_a)
            self.assertIn("Молаг Бал", p0138_a)
            self.assertIn("УГРОЗА_ОТСТУПНИКУ_МАРА", p0138_a)
            self.assertNotIn("СЕКРЕТНЫЙ_НАМЁК_ПУТИ_ГЛАВА_1", p0138_a)

            # Return to faithful -> coldly remembers betrayal
            skylive_destiny_gen.apply_patron_state_update(
                dossier,
                {
                    "event": "patron_state_update",
                    "destiny_save_id": dossier["destiny_save_id"],
                    "faith_state": "faithful",
                    "rival_deity_key": "",
                    "rival_display_name_ru": "",
                    "ever_betrayed": True,
                    "favor_pct": 40.0,
                },
            )
            p0138_ret = skylive_destiny_gen.render_patron_voice_submodule(dossier)
            _check_inja_syntax_safety(p0138_ret)
            self.assertIn("ПАМЯТЬ О ПРЕЖНЕЙ ИЗМЕНЕ", p0138_ret)
            self.assertIn("СЕКРЕТНЫЙ_НАМЁК_ПУТИ_ГЛАВА_1", p0138_ret)

    def test_05_anchor_npc_death_reweave_and_progression(self) -> None:
        """Verify progression unlocks via probes/logs/DB and anchor NPC death re-weaves cleanly."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_env(Path(td))
            init_ev = _sample_init_event(save_id="save_reweave", deity_key="azura")
            dossier = skylive_destiny_gen.generate_destiny_dossier(
                init_ev,
                world_graph_path=WORLD_GRAPH_PATH,
                snapshot_path=SNAPSHOT_PATH,
                graph_db_path=env["graph_db"],
                sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
                offline=True,
            )

            # Verify 0139 contains all anchor NPCs and passes Inja safety
            p0139_before = skylive_destiny_gen.render_world_echoes_submodule(dossier)
            _check_inja_syntax_safety(p0139_before)
            self.assertIn("not is_player(actorUUID) and not decnpc(actorUUID).isVirtual", p0139_before)

            # Unlock chapter 1 via location probe
            ch1_loc = dossier["chapters"][0]["anchor_locations"][0]
            unlocked1 = skylive_destiny_gen.evaluate_destiny_progression(
                dossier,
                location_probes=[
                    {
                        "event": "player_location_probe",
                        "destiny_save_id": "save_reweave",
                        "cell_edid": ch1_loc["location_edid"],
                        "location_edid": ch1_loc["location_edid"],
                        "location_ru": ch1_loc["name_ru"],
                        "terrain_id": ch1_loc["terrain_id"],
                        "is_interior": False,
                        "is_dungeon": False,
                        "player_level": 2,
                        "tick": 345700,
                    }
                ],
            )
            self.assertEqual(unlocked1, [1])
            self.assertEqual(dossier["progression"]["current_chapter_index"], 2)

            # Kill chapter 2's anchor NPC and trigger dynamic re-weave
            ch2_npc = dossier["chapters"][1]["anchor_npcs"][0]
            rw = skylive_destiny_gen.reweave_dossier_on_anchor_deaths(
                dossier,
                [
                    {
                        "event": "npc_death",
                        "victim_form_key": ch2_npc["form_key"],
                        "victim_name_ru": ch2_npc["name_ru"],
                        "terrain_ru": ch2_npc["location_ru"],
                        "tick": 345800,
                    }
                ],
                world_graph_path=WORLD_GRAPH_PATH,
                snapshot_path=SNAPSHOT_PATH,
                graph_db_path=env["graph_db"],
                sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
                offline=True,
            )
            self.assertEqual(rw["reweaves"], 1)
            new_ch2_npc = dossier["chapters"][1]["anchor_npcs"][0]
            self.assertNotEqual(new_ch2_npc["form_key"], ch2_npc["form_key"])
            self.assertIn(new_ch2_npc["form_key"], dossier["echo_fragments"])
            self.assertNotIn(ch2_npc["form_key"], dossier["echo_fragments"])

            p0139_after = skylive_destiny_gen.render_world_echoes_submodule(dossier)
            _check_inja_syntax_safety(p0139_after)
            self.assertIn(f'_nName == "{new_ch2_npc["name_ru"]}"', p0139_after)
            self.assertNotIn(f'_nName == "{ch2_npc["name_ru"]}"', p0139_after)

            # Now unlock re-woven chapter 2 via conversation_log.log mentioning replacement NPC!
            env["conv_log"].write_text(
                f"[2026-11-26 02:00:00.000] [NPC] [{new_ch2_npc['name_ru']}] to [Артёмка]: Слышал, в городе неспокойно.\n",
                encoding="utf-8",
            )
            unlocked2 = skylive_destiny_gen.evaluate_destiny_progression(
                dossier,
                conversation_log_path=env["conv_log"],
            )
            self.assertEqual(unlocked2, [2])
            self.assertEqual(dossier["progression"]["current_chapter_index"], 3)

            # Unlock chapter 3 via read-only SkyrimNet-*.db dialogue event!
            ch3_npc = dossier["chapters"][2]["anchor_npcs"][0]
            con = sqlite3.connect(str(env["sn_db"]))
            con.execute(
                "INSERT INTO uuid_mappings(uuid, form_id, actor_name, bio_template_name, mod_file, local_form_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (777000111222333, 0x0A001001, ch3_npc["name_ru"], "test_anchor_3", "SkyLiveSandbox.esp", 0x001001),
            )
            con.execute(
                "INSERT INTO events(event_type, event_data, originating_actor_UUID, target_actor_UUID, actor_UUIDs) "
                "VALUES ('dialogue', ?, ?, 0, ?)",
                (
                    json.dumps({"dialogue": "Знакомая походка...", "speaker": ch3_npc["name_ru"], "listener": "Артёмка"}, ensure_ascii=False),
                    777000111222333,
                    "[777000111222333]",
                ),
            )
            con.commit()
            con.close()
            unlocked3 = skylive_destiny_gen.evaluate_destiny_progression(
                dossier,
                skyrimnet_db_path=env["sn_db"],
            )
            self.assertEqual(unlocked3, [3])
            self.assertEqual(dossier["progression"]["current_chapter_index"], 4)

    def test_06_rare_wintersun_goddess_card_and_nonblocking_bridge_execution(self) -> None:
        """Verify rare goddess card generation, entity_graph registration, proxy reload, and non-blocking thread."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_env(Path(td))
            reload_hits: list[str] = []

            class _Handler(http.server.BaseHTTPRequestHandler):
                def do_POST(self) -> None:  # noqa: N802
                    reload_hits.append(self.path)
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b'{"status":"ok"}')

                def log_message(self, format: str, *args: Any) -> None:
                    return

            srv = http.server.HTTPServer(("127.0.0.1", 0), _Handler)
            srv_thread = threading.Thread(target=srv.serve_forever, daemon=True)
            srv_thread.start()
            reload_url = f"http://127.0.0.1:{srv.server_port}/graph/reload"

            try:
                init_ev = _sample_init_event(
                    save_id="save_rare_async",
                    deity_key="syrabane",
                    patron_origin="chosen",
                    faith_state="faithful",
                    is_rare=True,
                )
                env["event_log"].write_text(json.dumps(init_ev, ensure_ascii=False) + "\n", encoding="utf-8")

                # Slow mocked LLM (0.18s * 4 = 0.72s total) to verify bridge returns immediately!
                llm_done_event = threading.Event()

                def slow_llm(stage_name: str, system_prompt: str, user_prompt: str, model: str = "") -> dict[str, Any]:
                    time.sleep(0.18)
                    if stage_name == "stage4_echoes":
                        llm_done_event.set()
                    raise skylive_destiny_gen.DestinyLLMError("Simulated fallback after delay")

                res1 = skylive_skyrimnet_bridge.run_bridge_once(
                    event_log_path=env["event_log"],
                    live_state_path=env["live_state"],
                    snapshot_path=SNAPSHOT_PATH,
                    world_graph_path=WORLD_GRAPH_PATH,
                    stage_dir=env["stage_dir"],
                    graph_db_path=env["graph_db"],
                    fallback_graph_db_path=STAGE2_DIR / "entity_graph_skylive.db",
                    skyrimnet_db_path=env["sn_db"],
                    sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
                    allow_live_data=False,
                    proxy_reload_url=reload_url,
                    destiny_llm_fn=slow_llm,
                    destiny_async=True,
                )
                self.assertFalse(llm_done_event.is_set(), "Bridge blocked waiting for slow LLM stages")
                self.assertTrue(res1["destiny"]["job_queued"])

                # Placeholder hints must exist immediately with dossier_ready=False
                hints_early = json.loads(env["hints_json"].read_text(encoding="utf-8"))
                self.assertFalse(hints_early["dossier_ready"])
                self.assertEqual(hints_early["patron_deity_key"], "syrabane")

                # Send patron_state_update -> apostate WHILE background thread is still working!
                upd_ev = {
                    "seq": 2,
                    "event": "patron_state_update",
                    "destiny_save_id": "save_rare_async",
                    "patron_deity_key": "syrabane",
                    "patron_entity_name": "Syrabane",
                    "patron_display_name_ru": "Сирабейн",
                    "faith_state": "apostate",
                    "rival_deity_key": "azura",
                    "rival_display_name_ru": "Азура",
                    "ever_betrayed": True,
                    "favor_pct": 0.0,
                    "tick": 345625,
                    "date_ru": "17 Последнего зерна, 4Э 211, 10:00",
                }
                with env["event_log"].open("a", encoding="utf-8") as f:
                    f.write(json.dumps(upd_ev, ensure_ascii=False) + "\n")

                res2 = skylive_skyrimnet_bridge.run_bridge_once(
                    event_log_path=env["event_log"],
                    live_state_path=env["live_state"],
                    snapshot_path=SNAPSHOT_PATH,
                    world_graph_path=WORLD_GRAPH_PATH,
                    stage_dir=env["stage_dir"],
                    graph_db_path=env["graph_db"],
                    fallback_graph_db_path=STAGE2_DIR / "entity_graph_skylive.db",
                    skyrimnet_db_path=env["sn_db"],
                    sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
                    allow_live_data=False,
                    proxy_reload_url=reload_url,
                    destiny_llm_fn=slow_llm,
                    destiny_async=True,
                )
                self.assertTrue(res2["destiny"]["job_queued"])

                finished = skylive_skyrimnet_bridge.wait_for_destiny_jobs(timeout=10.0)
                self.assertTrue(finished, "Background destiny worker did not finish in time")

                # Verify final dossier, hints, 0137..0139, rare goddess card, graph node, and proxy reload
                dossier_path = env["destiny_dir"] / "player_destiny_save_rare_async.json"
                self.assertTrue(dossier_path.is_file())
                final_dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
                self.assertEqual(final_dossier["patron"]["faith_state"], "apostate")

                hints_final = json.loads(env["hints_json"].read_text(encoding="utf-8"))
                self.assertTrue(hints_final["dossier_ready"])
                self.assertEqual(hints_final["patron_deity_key"], "syrabane")
                self.assertEqual(hints_final["patron_voice_id"], "femalecondescending")
                self.assertEqual(hints_final["current_chapter_index"], 1)
                self.assertGreater(len(hints_final["anchor_location_edids"]), 0)

                rare_card = env["bundle_dir"] / "prompts" / "characters" / "syrabane_virtual.prompt"
                self.assertTrue(rare_card.is_file())
                blocks = skylive_bio_common.parse_prompt_blocks(rare_card.read_text(encoding="utf-8"))
                ok, errs = skylive_bio_common.validate_prompt_blocks(blocks)
                self.assertTrue(ok, msg=f"Rare card errors: {errs}")
                self.assertIn("женщины", blocks["background"])

                con = sqlite3.connect(f"file:{env['graph_db']}?mode=ro", uri=True)
                vnode = con.execute("SELECT name, gender FROM nodes WHERE node_id = 'virtual:syrabane'").fetchone()
                con.close()
                self.assertEqual(vnode, ("Сирабейн", "F"))
                self.assertIn("/graph/reload", reload_hits)

                sub_dir = env["bundle_dir"] / "prompts" / "submodules" / "character_bio"
                for fname in (
                    "0137_skylive_player_destiny.prompt",
                    "0138_skylive_patron_voice.prompt",
                    "0139_skylive_destiny_world_echoes.prompt",
                ):
                    fpath = sub_dir / fname
                    self.assertTrue(fpath.is_file())
                    _check_inja_syntax_safety(fpath.read_text(encoding="utf-8"))

                # Ensure concurrent apostate update applied to final 0138
                p0138_txt = (sub_dir / "0138_skylive_patron_voice.prompt").read_text(encoding="utf-8")
                self.assertIn("СТРОЖАЙШИЙ ЗАПРЕТ НА ПОМОЩЬ", p0138_txt)
            finally:
                srv.shutdown()
                srv.server_close()

    def test_07_overlay_saves_isolation_and_zero_forbidden_names(self) -> None:
        """Verify overlay/saves write blocks even with allow_live_data=True, and zero forbidden identifiers."""
        overlay_p = DATA_DIR / "SKSE" / "Plugins" / "SkyrimNet" / "overlay" / "prompts" / "test.prompt"
        saves_p = DATA_DIR / "SKSE" / "Plugins" / "SkyrimNet" / "saves" / "test.json"
        with self.assertRaises(PermissionError):
            skylive_destiny_gen.assert_safe_destiny_target(overlay_p, allow_live_data=True)
        with self.assertRaises(PermissionError):
            skylive_destiny_gen.assert_safe_destiny_target(saves_p, allow_live_data=True)
        with self.assertRaises(PermissionError):
            skylive_destiny_gen.assert_safe_destiny_target(
                DATA_DIR / "SKSE" / "Plugins" / "SkyLive" / "runtime" / "patron_runtime_hints.json",
                allow_live_data=False,
            )

        forb_pat = "|".join(("a" + "life", "a-" + "life", "a_" + "life"))
        forb_re = re.compile(rf"\b(?:{forb_pat})\b", flags=re.IGNORECASE)
        for target in (
            TOOLS_DIR / "skylive_destiny_gen.py",
            TOOLS_DIR / "skylive_skyrimnet_bridge.py",
            Path(__file__),
        ):
            txt = target.read_text(encoding="utf-8")
            m = forb_re.search(txt)
            self.assertIsNone(m, msg=f"Forbidden token in {target}: {m.group(0) if m else ''}")

    def test_08_bridge_async_reweave_and_whisper_progression(self) -> None:
        """Verify end-to-end bridge async npc_death reweave, patron_whisper_fired, and new_game reset."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_env(Path(td))
            init_ev = _sample_init_event(save_id="save_async_rw", deity_key="yffre", patron_origin="chosen", faith_state="faithful")
            env["event_log"].write_text(json.dumps(init_ev, ensure_ascii=False) + "\n", encoding="utf-8")

            skylive_skyrimnet_bridge.run_bridge_once(
                event_log_path=env["event_log"],
                live_state_path=env["live_state"],
                snapshot_path=SNAPSHOT_PATH,
                world_graph_path=WORLD_GRAPH_PATH,
                stage_dir=env["stage_dir"],
                graph_db_path=env["graph_db"],
                fallback_graph_db_path=STAGE2_DIR / "entity_graph_skylive.db",
                skyrimnet_db_path=env["sn_db"],
                sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
                allow_live_data=False,
                offline_destiny=True,
                destiny_async=False,
            )

            dossier_path = env["destiny_dir"] / "player_destiny_save_async_rw.json"
            dossier = json.loads(dossier_path.read_text(encoding="utf-8"))
            ch2_npc = dossier["chapters"][1]["anchor_npcs"][0]

            # Emit patron_whisper_fired for chapter 1 anchor + npc_death killing chapter 2 anchor NPC!
            ch1_loc = dossier["chapters"][0]["anchor_locations"][0]
            whisper_ev = {
                "seq": 2,
                "event": "patron_whisper_fired",
                "destiny_save_id": "save_async_rw",
                "patron_deity_key": "yffre",
                "trigger_kind": "anchor",
                "faith_state": "faithful",
                "location_ru": ch1_loc["name_ru"],
                "tick": 345700,
            }
            death_ev = {
                "seq": 3,
                "event": "npc_death",
                "tick": 345750,
                "date_ru": "18 Последнего зерна, 4Э 211, 12:00",
                "victim_uid": 123,
                "victim_form_key": ch2_npc["form_key"],
                "victim_name_ru": ch2_npc["name_ru"],
                "victim_role": ch2_npc["role"],
                "is_migrant": True,
                "migrant_slot_id": -1,
                "killer_form_key": "",
                "killer_name_ru": "",
                "killer_desc_ru": "нападение волков",
                "terrain_id": ch2_npc["home_terrain_id"],
                "terrain_ru": ch2_npc["location_ru"],
                "blood_feud_holders": [],
            }
            with env["event_log"].open("a", encoding="utf-8") as f:
                f.write(json.dumps(whisper_ev, ensure_ascii=False) + "\n")
                f.write(json.dumps(death_ev, ensure_ascii=False) + "\n")

            reweave_done_event = threading.Event()

            def slow_reweave_llm(stage_name: str, system_prompt: str, user_prompt: str, model: str = "") -> dict[str, Any]:
                time.sleep(0.45)
                reweave_done_event.set()
                return {
                    "echo_fragment_ru": "После гибели прежнего связного этот житель шепчет о чужом долге.",
                    "chapter_updates": {
                        "2": {
                            "patron_hint_faithful_ru": "Нить сменила руки — ищи замену в том же тракте.",
                            "secret_truth_ru": "Переплетённая тайна главы 2 после смерти прежнего свидетеля.",
                        }
                    },
                }

            res = skylive_skyrimnet_bridge.run_bridge_once(
                event_log_path=env["event_log"],
                live_state_path=env["live_state"],
                snapshot_path=SNAPSHOT_PATH,
                world_graph_path=WORLD_GRAPH_PATH,
                stage_dir=env["stage_dir"],
                graph_db_path=env["graph_db"],
                fallback_graph_db_path=STAGE2_DIR / "entity_graph_skylive.db",
                skyrimnet_db_path=env["sn_db"],
                sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
                allow_live_data=False,
                destiny_llm_fn=slow_reweave_llm,
                destiny_async=True,
            )
            self.assertFalse(reweave_done_event.is_set(), "Bridge stalled waiting on async reweave")
            self.assertTrue(res["destiny"]["job_queued"])

            self.assertTrue(skylive_skyrimnet_bridge.wait_for_destiny_jobs(timeout=10.0))
            self.assertTrue(reweave_done_event.is_set())
            updated = json.loads(dossier_path.read_text(encoding="utf-8"))
            self.assertEqual(updated["patron"]["whispers_count"], 1)
            self.assertIn(1, updated["progression"]["unlocked_chapters"])
            self.assertEqual(len(updated["reweave_history"]), 1)
            self.assertNotEqual(updated["chapters"][1]["anchor_npcs"][0]["form_key"], ch2_npc["form_key"])

    def test_09_save_switch_on_load_and_new_game_reset(self) -> None:
        """Verify new_game clears stale destiny prompts/hints and on_load switches saves without player_destiny_init."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_env(Path(td))
            common_kw: dict[str, Any] = dict(
                event_log_path=env["event_log"],
                live_state_path=env["live_state"],
                snapshot_path=SNAPSHOT_PATH,
                world_graph_path=WORLD_GRAPH_PATH,
                stage_dir=env["stage_dir"],
                graph_db_path=env["graph_db"],
                fallback_graph_db_path=STAGE2_DIR / "entity_graph_skylive.db",
                skyrimnet_db_path=env["sn_db"],
                sandbox_manifest_path=SANDBOX_MANIFEST_PATH,
                allow_live_data=False,
                offline_destiny=True,
                destiny_async=False,
            )

            # Initialize save_A (Azura) then save_B (Mara) across separate bridge ticks
            init_a = _sample_init_event(save_id="save_A", deity_key="azura", patron_origin="chosen", faith_state="faithful")
            env["event_log"].write_text(json.dumps(init_a, ensure_ascii=False) + "\n", encoding="utf-8")
            skylive_skyrimnet_bridge.run_bridge_once(**common_kw)

            init_b = dict(_sample_init_event(save_id="save_B", deity_key="mara", patron_origin="chosen", faith_state="faithful"), seq=2)
            with env["event_log"].open("a", encoding="utf-8") as f:
                f.write(json.dumps(init_b, ensure_ascii=False) + "\n")
            skylive_skyrimnet_bridge.run_bridge_once(**common_kw)

            sub_dir = env["bundle_dir"] / "prompts" / "submodules" / "character_bio"
            hints_b = json.loads(env["hints_json"].read_text(encoding="utf-8"))
            self.assertEqual(hints_b["destiny_save_id"], "save_B")
            self.assertEqual(hints_b["patron_deity_key"], "mara")
            self.assertIn("Мара", (sub_dir / "0138_skylive_patron_voice.prompt").read_text(encoding="utf-8"))

            # Case 1: world_boot(new_game) without player_destiny_init must clear stale 0137..0139 & hints
            wb_new = {"seq": 3, "event": "world_boot", "mode": "new_game", "tick": 345600, "date_ru": "17 Последнего зерна, 4Э 211, 08:00"}
            with env["event_log"].open("a", encoding="utf-8") as f:
                f.write(json.dumps(wb_new, ensure_ascii=False) + "\n")
            res_ng = skylive_skyrimnet_bridge.run_bridge_once(**common_kw)
            self.assertEqual(res_ng["destiny"]["active_save_id"], "")
            hints_ng = json.loads(env["hints_json"].read_text(encoding="utf-8"))
            self.assertFalse(hints_ng["dossier_ready"])
            self.assertEqual(hints_ng["destiny_save_id"], "")
            for fname in ("0137_skylive_player_destiny.prompt", "0138_skylive_patron_voice.prompt", "0139_skylive_destiny_world_echoes.prompt"):
                txt = (sub_dir / fname).read_text(encoding="utf-8")
                _check_inja_syntax_safety(txt)
                self.assertNotIn("Мара", txt)
                self.assertNotIn("Скрытая судьба", txt)

            # Case 2: on_load restores PTRN for save_A (world_boot load + patron_state_update, NO player_destiny_init)
            wb_load_a = {"seq": 4, "event": "world_boot", "mode": "load", "tick": 346000, "date_ru": "18 Последнего зерна, 4Э 211, 09:00"}
            upd_a = {
                "seq": 5,
                "event": "patron_state_update",
                "destiny_save_id": "save_A",
                "patron_deity_key": "azura",
                "patron_entity_name": "Azura",
                "patron_display_name_ru": "Азура",
                "faith_state": "faithful",
                "rival_deity_key": "",
                "rival_display_name_ru": "",
                "ever_betrayed": False,
                "favor_pct": 50.0,
                "tick": 346001,
                "date_ru": "18 Последнего зерна, 4Э 211, 09:00",
            }
            with env["event_log"].open("a", encoding="utf-8") as f:
                f.write(json.dumps(wb_load_a, ensure_ascii=False) + "\n")
                f.write(json.dumps(upd_a, ensure_ascii=False) + "\n")
            res_a = skylive_skyrimnet_bridge.run_bridge_once(**common_kw)
            self.assertEqual(res_a["destiny"]["active_save_id"], "save_A")
            self.assertTrue(res_a["destiny"]["dossier_ready"])
            hints_a = json.loads(env["hints_json"].read_text(encoding="utf-8"))
            self.assertTrue(hints_a["dossier_ready"])
            self.assertEqual(hints_a["destiny_save_id"], "save_A")
            self.assertEqual(hints_a["patron_deity_key"], "azura")
            self.assertIn("Азура", (sub_dir / "0138_skylive_patron_voice.prompt").read_text(encoding="utf-8"))

            # Case 3: direct save switch save_A -> save_B via player_location_probe without player_destiny_init
            wb_load_b = {"seq": 6, "event": "world_boot", "mode": "load", "tick": 347000, "date_ru": "19 Последнего зерна, 4Э 211, 10:00"}
            probe_b = {
                "seq": 7,
                "event": "player_location_probe",
                "destiny_save_id": "save_B",
                "cell_edid": "WhiterunBanneredMare",
                "location_edid": "WhiterunLocation",
                "location_ru": "Вайтран",
                "terrain_id": "WhiterunLocation",
                "is_interior": True,
                "is_dungeon": False,
                "player_level": 4,
                "tick": 347001,
            }
            with env["event_log"].open("a", encoding="utf-8") as f:
                f.write(json.dumps(wb_load_b, ensure_ascii=False) + "\n")
                f.write(json.dumps(probe_b, ensure_ascii=False) + "\n")
            res_b = skylive_skyrimnet_bridge.run_bridge_once(**common_kw)
            self.assertEqual(res_b["destiny"]["active_save_id"], "save_B")
            hints_b2 = json.loads(env["hints_json"].read_text(encoding="utf-8"))
            self.assertTrue(hints_b2["dossier_ready"])
            self.assertEqual(hints_b2["destiny_save_id"], "save_B")
            self.assertEqual(hints_b2["patron_deity_key"], "mara")
            self.assertIn("Мара", (sub_dir / "0138_skylive_patron_voice.prompt").read_text(encoding="utf-8"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
