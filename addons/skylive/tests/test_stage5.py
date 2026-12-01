#!/usr/bin/env python3
"""Stage 5 verification suites (S5-1 .. S5-6) for SkyrimNet & guardrail runtime integration."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parents[3]
TOOLS_DIR = ROOT_DIR / "src" / "skylive" / "tools"
DATA_DIR = ROOT_DIR / "Data"
SKYRIMNET_DATA_DIR = DATA_DIR / "SKSE" / "Plugins" / "SkyrimNet" / "data"
GUARDRAIL_DIR = DATA_DIR / "SKSE" / "Plugins" / "SkyrimNet" / "tools" / "entity-guardrail-proxy"
STAGE2_DIR = ROOT_DIR / "src" / "skylive" / "output" / "stage2"
STAGE5_DIR = ROOT_DIR / "src" / "skylive" / "output" / "stage5"
SNAPSHOT_PATH = ROOT_DIR / "src" / "skylive" / "output" / "worldgen_snapshot.json"
WORLD_GRAPH_PATH = ROOT_DIR / "src" / "skylive" / "data" / "world_graph.json"

for p in (str(TOOLS_DIR), str(GUARDRAIL_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import skyrimnet_memory_reset  # noqa: E402
import skylive_bio_common  # noqa: E402
import skylive_skyrimnet_bridge  # noqa: E402
from graph_store import EntityGraphStore  # noqa: E402
from scoring import QueryContext, rank_candidates  # noqa: E402
from sync_entity_graph import clone_sqlite_db  # noqa: E402


def _stage_temp_env(tmp_root: Path) -> dict[str, Path]:
    """Create isolated Stage 5 test sandbox backed by Stage 2 graph/manifest clones."""
    stage_dir = tmp_root / "stage5"
    bundle_dir = stage_dir / "skylive_skyrimnet_bundle"
    (bundle_dir / "prompts" / "characters").mkdir(parents=True, exist_ok=True)
    (bundle_dir / "prompts" / "submodules" / "character_bio").mkdir(parents=True, exist_ok=True)
    (stage_dir / "skypatcher").mkdir(parents=True, exist_ok=True)

    src_manifest = json.loads((STAGE2_DIR / "migrant_manifest.json").read_text(encoding="utf-8"))
    # Copy first few migrant prompt cards plus slot 0 card specifically
    s2_chars = STAGE2_DIR / "skylive_skyrimnet_bundle" / "prompts" / "characters"
    for entry in src_manifest.get("slots", [])[:5]:
        pfile = entry.get("prompt_file")
        if pfile and (s2_chars / pfile).is_file():
            shutil.copy2(s2_chars / pfile, bundle_dir / "prompts" / "characters" / pfile)

    (stage_dir / "migrant_manifest.json").write_text(
        json.dumps(src_manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    graph_db = stage_dir / "entity_graph_skylive.db"
    clone_sqlite_db(STAGE2_DIR / "entity_graph_skylive.db", graph_db)

    sn_db = stage_dir / "skyrimnet_staged.db"
    newest = skyrimnet_memory_reset.find_newest_skyrimnet_db(SKYRIMNET_DATA_DIR)
    if newest is not None:
        clone_sqlite_db(newest, sn_db)
    else:
        skyrimnet_memory_reset.create_minimal_skyrimnet_db(sn_db)

    return {
        "stage_dir": stage_dir,
        "bundle_dir": bundle_dir,
        "graph_db": graph_db,
        "sn_db": sn_db,
        "event_log": stage_dir / "runtime" / "runtime_events.jsonl",
        "live_state": stage_dir / "runtime" / "live_world_state.json",
    }


def _find_sample_death_and_feud_actors(graph_db: Path) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
    """Find living baseline NPCs (victim, avenger, killer) from synced graph DB."""
    con = sqlite3.connect(f"file:{graph_db}?mode=ro", uri=True)
    try:
        rows = con.execute(
            "SELECT node_id, name, location FROM nodes "
            "WHERE is_alive = 1 AND location = 'Вайтран' AND node_id LIKE 'skyrim.esm:%' LIMIT 6"
        ).fetchall()
        if len(rows) < 3:
            rows = con.execute(
                "SELECT node_id, name, location FROM nodes WHERE is_alive = 1 AND node_id LIKE 'skyrim.esm:%' LIMIT 6"
            ).fetchall()
        victim = {"form_key": rows[0][0], "name_ru": rows[0][1], "location": rows[0][2]}
        avenger = {"form_key": rows[1][0], "name_ru": rows[1][1], "location": rows[1][2]}
        killer = {"form_key": rows[2][0], "name_ru": rows[2][1], "location": rows[2][2]}
        return victim, avenger, killer
    finally:
        con.close()


def _check_inja_if_balance(text: str) -> None:
    depth = 0
    for tag in re.findall(r"\{%\s*(if\b|elif\b|else\b|endif\b)", text):
        if tag == "if":
            depth += 1
        elif tag == "endif":
            depth -= 1
            if depth < 0:
                raise AssertionError("Unmatched {% endif %} detected in prompt template")
        elif tag in ("elif", "else") and depth <= 0:
            raise AssertionError(f"{{% {tag} %}} outside open {{% if %}} block")
    if depth != 0:
        raise AssertionError(f"Unclosed {{% if %}} blocks remaining: depth={depth}")


class SkyLiveStage5TestSuite(unittest.TestCase):
    def test_s5_1_bridge_event_ingestion_and_idempotency(self) -> None:
        """S5-1: Verify incremental JSONL tailing, partial-line safety, idempotency & log rotation reset."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_temp_env(Path(td))
            env["event_log"].parent.mkdir(parents=True, exist_ok=True)
            victim, avenger, killer = _find_sample_death_and_feud_actors(env["graph_db"])

            ev1 = {
                "seq": 1,
                "event": "world_boot",
                "mode": "new_game",
                "tick": 345600,
                "date_ru": "17 Последнего зерна, 4Э 211, 08:00",
                "living_named": 1339,
                "pre_deceased_count": 277,
            }
            ev2 = {
                "seq": 2,
                "event": "npc_death",
                "tick": 345620,
                "date_ru": "17 Последнего зерна, 4Э 211, 13:00",
                "victim_uid": 10,
                "victim_form_key": victim["form_key"],
                "victim_name_ru": victim["name_ru"],
                "victim_role": "citizen",
                "is_migrant": False,
                "migrant_slot_id": -1,
                "killer_form_key": killer["form_key"],
                "killer_name_ru": killer["name_ru"],
                "killer_desc_ru": killer["name_ru"],
                "terrain_id": "WhiterunLocation",
                "terrain_ru": "Вайтран",
                "blood_feud_holders": [
                    {"uid": 11, "form_key": avenger["form_key"], "name_ru": avenger["name_ru"]}
                ],
            }
            ev3 = {
                "seq": 3,
                "event": "contract_completed",
                "tick": 345640,
                "date_ru": "17 Последнего зерна, 4Э 211, 18:00",
                "task_id": 777,
                "kind": "ClearCamp",
                "title_ru": "Зачистка лагеря: Тихие Луны",
                "reward_gold": 180,
                "issuer_terrain_id": "WhiterunLocation",
                "issuer_terrain_ru": "Вайтран",
                "target_terrain_id": "HaltedStreamCampLocation",
                "target_terrain_ru": "Лагерь Тихих Лун",
                "completer_desc_ru": "Довакин",
            }
            ev4 = {
                "seq": 4,
                "event": "chronicle_entry",
                "chronicle_id": 99999,
                "tick": 345645,
                "date_ru": "17 Последнего зерна, 4Э 211, 19:15",
                "kind": "ContractCompleted",
                "importance": 2,
                "terrain_id": "WhiterunLocation",
                "terrain_ru": "Вайтран",
                "summary_ru": "В Вайтране обсуждают очистку лагеря Тихие Луны",
                "involved_form_keys": [avenger["form_key"]],
            }

            # Write 2 complete lines + 1 incomplete trailing line (no newline yet)
            raw_ev3 = json.dumps(ev3, ensure_ascii=False)
            partial = raw_ev3[: len(raw_ev3) // 2]
            tail = raw_ev3[len(raw_ev3) // 2 :]
            env["event_log"].write_text(
                json.dumps(ev1, ensure_ascii=False) + "\n" + json.dumps(ev2, ensure_ascii=False) + "\n" + partial,
                encoding="utf-8",
            )

            common_kwargs: dict[str, Any] = dict(
                event_log_path=env["event_log"],
                live_state_path=env["live_state"],
                snapshot_path=SNAPSHOT_PATH,
                world_graph_path=WORLD_GRAPH_PATH,
                stage_dir=env["stage_dir"],
                graph_db_path=env["graph_db"],
                fallback_graph_db_path=STAGE2_DIR / "entity_graph_skylive.db",
                skyrimnet_db_path=env["sn_db"],
                allow_live_data=False,
            )

            r1 = skylive_skyrimnet_bridge.run_bridge_once(**common_kwargs)
            self.assertEqual(r1["events_processed"], 2)
            self.assertEqual(r1["last_seq"], 2)

            # Complete ev3 + append ev4 -> should process exactly those 2 new events
            with env["event_log"].open("a", encoding="utf-8") as f:
                f.write(tail + "\n" + json.dumps(ev4, ensure_ascii=False) + "\n")
            r2 = skylive_skyrimnet_bridge.run_bridge_once(**common_kwargs)
            self.assertEqual(r2["events_processed"], 2)
            self.assertEqual(r2["last_seq"], 4)

            # Re-run unchanged -> strict zero duplicates
            r3 = skylive_skyrimnet_bridge.run_bridge_once(**common_kwargs)
            self.assertEqual(r3["events_processed"], 0)
            self.assertEqual(r3["last_seq"], 4)

            # Log rotation / truncation -> cursor resets cleanly
            ev_rot = dict(ev1, seq=1, tick=345700)
            env["event_log"].write_text(json.dumps(ev_rot, ensure_ascii=False) + "\n", encoding="utf-8")
            r4 = skylive_skyrimnet_bridge.run_bridge_once(**common_kwargs)
            self.assertEqual(r4["events_processed"], 1)
            self.assertEqual(r4["last_seq"], 1)

    def test_s5_2_live_entity_graph_and_real_guardrail_store(self) -> None:
        """S5-2: Verify incremental graph DB updates load cleanly into real EntityGraphStore & scoring."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_temp_env(Path(td))
            env["event_log"].parent.mkdir(parents=True, exist_ok=True)
            victim, avenger, killer = _find_sample_death_and_feud_actors(env["graph_db"])

            manifest = json.loads((env["stage_dir"] / "migrant_manifest.json").read_text(encoding="utf-8"))
            slot0 = manifest["slots"][0]
            old_migrant_name = slot0["name_ru"]
            new_migrant_name = "Свейн Морской Волк"

            events = [
                {
                    "seq": 1,
                    "event": "npc_death",
                    "tick": 345650,
                    "date_ru": "18 Последнего зерна, 4Э 211, 10:00",
                    "victim_uid": 100,
                    "victim_form_key": victim["form_key"],
                    "victim_name_ru": victim["name_ru"],
                    "victim_role": "citizen",
                    "is_migrant": False,
                    "migrant_slot_id": -1,
                    "killer_form_key": killer["form_key"],
                    "killer_name_ru": killer["name_ru"],
                    "killer_desc_ru": killer["name_ru"],
                    "terrain_id": "WhiterunLocation",
                    "terrain_ru": "Вайтран",
                    "blood_feud_holders": [
                        {"uid": 101, "form_key": avenger["form_key"], "name_ru": avenger["name_ru"]}
                    ],
                },
                {
                    "seq": 2,
                    "event": "migrant_reincarnation",
                    "tick": 348000,
                    "date_ru": "1 Огня очага, 4Э 211, 08:00",
                    "slot_id": 0,
                    "generation": int(slot0["generation"]) + 1,
                    "form_key": "SkyLiveSandbox.esp:000801",
                    "ref_form_key": "SkyLiveSandbox.esp:000A01",
                    "new_uid": 9901,
                    "new_name_ru": new_migrant_name,
                    "race": "Nord",
                    "gender": "M",
                    "role": "mercenary",
                    "level": 2,
                    "gold": 48,
                    "faction_id": "Hold_Whiterun",
                    "origin_province_ru": "Хай Рок",
                    "arrival_reason_ru": "в поисках контрактов",
                    "home_terrain_id": "WhiterunLocation",
                    "home_terrain_ru": "Вайтран",
                    "prev_uid": slot0["uid"],
                    "prev_generation": slot0["generation"],
                    "prev_name_ru": old_migrant_name,
                },
            ]
            env["event_log"].write_text(
                "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8"
            )

            res = skylive_skyrimnet_bridge.run_bridge_once(
                event_log_path=env["event_log"],
                live_state_path=env["live_state"],
                snapshot_path=SNAPSHOT_PATH,
                world_graph_path=WORLD_GRAPH_PATH,
                stage_dir=env["stage_dir"],
                graph_db_path=env["graph_db"],
                fallback_graph_db_path=STAGE2_DIR / "entity_graph_skylive.db",
                skyrimnet_db_path=env["sn_db"],
                allow_live_data=False,
            )
            self.assertEqual(res["graph_stats"]["nodes_marked_dead"], 1)
            self.assertEqual(res["graph_stats"]["migrants_reincarnated"], 1)
            self.assertGreater(res["graph_stats"]["edges_upserted"], 0)

            store = EntityGraphStore.load_sqlite(str(env["graph_db"]))
            # Dead victim check
            v_node = store.nodes.get(victim["form_key"])
            self.assertIsNotNone(v_node)
            self.assertFalse(v_node.is_alive)

            # Reincarnated migrant slot 0 check
            slot_node = store.nodes.get("skylive_sandbox.esp:000801")
            self.assertIsNotNone(slot_node)
            self.assertEqual(slot_node.name, new_migrant_name)
            self.assertTrue(slot_node.is_alive)
            self.assertTrue(any(n.node_id == "skylive_sandbox.esp:000801" for n in store.resolve_name(new_migrant_name)))
            self.assertFalse(any(n.node_id == "skylive_sandbox.esp:000801" for n in store.resolve_name(old_migrant_name)))
            prev_gens = slot_node.metadata.get("previous_generations") or []
            self.assertTrue(any(g.get("name_ru") == old_migrant_name for g in prev_gens))

            # BloodFeud edge & real rank_candidates check
            edges_av_kil = store.get_edges_between(avenger["form_key"], killer["form_key"])
            self.assertTrue(any(e.edge_type == "relationship" and e.role == "blood_feud" for e in edges_av_kil))

            ctx = QueryContext(speaker_id=avenger["form_key"], location="Вайтран", limit=15)
            ranked = rank_candidates(store, ctx)
            ranked_ids = [c.node.node_id for c in ranked]
            self.assertNotIn(victim["form_key"], ranked_ids)
            self.assertIn(killer["form_key"], ranked_ids)

    def test_s5_3_skyrimnet_memory_reset_on_reincarnation(self) -> None:
        """S5-3: Verify real SkyrimNet SQLite memory purge on migrant reincarnation & Data/ write guard."""
        # Safety guard against Data/ writes
        with self.assertRaises(PermissionError):
            skyrimnet_memory_reset.purge_reincarnated_slots(
                SKYRIMNET_DATA_DIR / "SkyrimNet-1793787615130-850680.db",
                [{"slot_id": 0, "form_key": "skylive_sandbox.esp:000801"}],
                allow_live_data=False,
            )

        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "SkyrimNet_test.db"
            newest = skyrimnet_memory_reset.find_newest_skyrimnet_db(SKYRIMNET_DATA_DIR)
            if newest is not None:
                clone_sqlite_db(newest, db_path)
            else:
                skyrimnet_memory_reset.create_minimal_skyrimnet_db(db_path)

            con = sqlite3.connect(str(db_path))
            base_memories_before = con.execute("SELECT COUNT(*) FROM memories").fetchone()[0]
            vanilla_uuid = 562180463854877767
            mig_uuid_1 = 911111111111111101
            mig_uuid_2 = 911111111111111102
            alias_uuid = 911111111111111199

            con.execute(
                "INSERT INTO uuid_mappings(uuid, form_id, actor_name, bio_template_name, mod_file, local_form_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (mig_uuid_1, 0x0A000801, "Старый Мигрант", "staryy_migrant_801", "SkyLiveSandbox.esp", 0x000801),
            )
            con.execute(
                "INSERT INTO uuid_mappings(uuid, form_id, actor_name, bio_template_name, mod_file, local_form_id) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (mig_uuid_2, 0x0A000A01, "Старый Мигрант", "staryy_migrant_801", "SkyLiveSandbox.esp", 0x000A01),
            )
            con.execute(
                "INSERT INTO identity_aliases(old_uuid, new_uuid, mod_file, local_form_id, old_name, new_name) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (alias_uuid, mig_uuid_1, "SkyLiveSandbox.esp", 0x000801, "Странник", "Старый Мигрант"),
            )
            cur = con.execute(
                "INSERT INTO memories(actor_uuid, content, location) VALUES (?, ?, ?)",
                (mig_uuid_1, "Старое воспоминание мигранта", "Вайтран"),
            )
            mem1_id = cur.lastrowid
            con.execute(
                "INSERT INTO memories(actor_uuid, content, location) VALUES (?, ?, ?)",
                (alias_uuid, "Алиас-воспоминание мигранта", "Ривервуд"),
            )
            con.execute(
                "INSERT INTO memory_embeddings(memory_id, embedding, dimension) VALUES (?, ?, ?)",
                (mem1_id, b"\x01\x02\x03\x04", 1),
            )
            con.execute(
                "INSERT INTO diary_entries(actor_uuid, content, location) VALUES (?, ?, ?)",
                (mig_uuid_2, "Запись в дневнике старого жильца", "Вайтран"),
            )
            con.execute(
                "INSERT OR IGNORE INTO npc_groups(id, group_name, description) VALUES (99, 'TestGrp', 'Test')"
            )
            con.execute("INSERT INTO npc_group_members(group_id, actor_uuid) VALUES (99, ?)", (mig_uuid_1,))
            con.execute(
                "INSERT INTO omnisight_screenshots("
                "subject_type, subject_identifier, subject_name, capture_time_local, capture_timestamp_local"
                ") VALUES ('actor', ?, ?, '2026-11-23T00:00:00Z', 1795000000.0)",
                (str(mig_uuid_1), "Старый Мигрант"),
            )
            con.execute(
                "INSERT INTO events(event_type, event_data, originating_actor_UUID, target_actor_UUID, actor_UUIDs, memory_generated_for_actors) "
                "VALUES ('dialogue', '{}', ?, 0, ?, ?)",
                (mig_uuid_1, f"[{mig_uuid_1},{vanilla_uuid}]", f"[{mig_uuid_1}]"),
            )
            shared_cur = con.execute(
                "INSERT INTO events(event_type, event_data, originating_actor_UUID, target_actor_UUID, actor_UUIDs, memory_generated_for_actors) "
                "VALUES ('dialogue_background', '{}', ?, 0, ?, ?)",
                (vanilla_uuid, f"[{vanilla_uuid},{mig_uuid_1},{alias_uuid}]", f"[{vanilla_uuid},{mig_uuid_1}]"),
            )
            shared_id = shared_cur.lastrowid
            con.commit()
            con.close()

            rep = skyrimnet_memory_reset.purge_reincarnated_slots(
                db_path,
                [
                    {
                        "slot_id": 0,
                        "form_key": "skylive_sandbox.esp:000801",
                        "ref_form_key": "SkyLiveSandbox.esp:000A01",
                        "prev_name_ru": "Старый Мигрант",
                        "new_name_ru": "Рагнар Новый",
                        "new_bio_template_name": "ragnar_novyy_801",
                    }
                ],
                allow_live_data=False,
            )

            self.assertEqual(rep["memories_deleted"], 2)
            self.assertEqual(rep["embeddings_deleted"], 1)
            self.assertEqual(rep["diaries_deleted"], 1)
            self.assertEqual(rep["group_members_deleted"], 1)
            self.assertEqual(rep["screenshots_deleted"], 1)
            self.assertEqual(rep["aliases_deleted"], 1)
            self.assertEqual(rep["events_deleted"], 1)
            self.assertEqual(rep["events_scrubbed"], 1)
            self.assertGreaterEqual(rep["uuid_mappings_updated"], 2)

            con2 = sqlite3.connect(str(db_path))
            self.assertEqual(con2.execute("SELECT COUNT(*) FROM memories").fetchone()[0], base_memories_before)
            shared_row = con2.execute(
                "SELECT actor_UUIDs, memory_generated_for_actors FROM events WHERE id = ?", (shared_id,)
            ).fetchone()
            self.assertIsNotNone(shared_row)
            self.assertEqual(json.loads(shared_row[0]), [vanilla_uuid])
            self.assertEqual(json.loads(shared_row[1]), [vanilla_uuid])
            um = con2.execute(
                "SELECT actor_name, bio_template_name FROM uuid_mappings WHERE uuid = ?", (mig_uuid_1,)
            ).fetchone()
            self.assertEqual(um, ("Рагнар Новый", "ragnar_novyy_801"))
            con2.close()

    def test_s5_4_live_migrant_card_swap_and_skypatcher_ini(self) -> None:
        """S5-4: Verify live migrant reincarnation swaps .prompt card & refreshes SkyPatcher INI."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_temp_env(Path(td))
            env["event_log"].parent.mkdir(parents=True, exist_ok=True)
            manifest_before = json.loads((env["stage_dir"] / "migrant_manifest.json").read_text(encoding="utf-8"))
            slot0_before = manifest_before["slots"][0]
            old_pfile = env["bundle_dir"] / "prompts" / "characters" / slot0_before["prompt_file"]
            self.assertTrue(old_pfile.is_file())

            ev = {
                "seq": 1,
                "event": "migrant_reincarnation",
                "tick": 360000,
                "date_ru": "1 Огня очага, 4Э 211, 08:00",
                "slot_id": 0,
                "generation": int(slot0_before["generation"]) + 1,
                "form_key": "SkyLiveSandbox.esp:000801",
                "ref_form_key": "SkyLiveSandbox.esp:000A01",
                "new_uid": 10050,
                "new_name_ru": "Альрик Североморец",
                "race": "Nord",
                "gender": "M",
                "role": "adventurer",
                "level": 3,
                "gold": 55,
                "faction_id": "Hold_Eastmarch",
                "origin_province_ru": "Сиродил",
                "arrival_reason_ru": "жажда открытий",
                "home_terrain_id": "WindhelmLocation",
                "home_terrain_ru": "Виндхельм",
                "prev_uid": slot0_before["uid"],
                "prev_generation": slot0_before["generation"],
                "prev_name_ru": slot0_before["name_ru"],
            }
            env["event_log"].write_text(json.dumps(ev, ensure_ascii=False) + "\n", encoding="utf-8")

            res = skylive_skyrimnet_bridge.run_bridge_once(
                event_log_path=env["event_log"],
                live_state_path=env["live_state"],
                snapshot_path=SNAPSHOT_PATH,
                world_graph_path=WORLD_GRAPH_PATH,
                stage_dir=env["stage_dir"],
                graph_db_path=env["graph_db"],
                fallback_graph_db_path=STAGE2_DIR / "entity_graph_skylive.db",
                skyrimnet_db_path=env["sn_db"],
                allow_live_data=False,
            )
            self.assertEqual(res["card_stats"]["cards_swapped"], 1)
            self.assertFalse(old_pfile.exists())

            manifest_after = json.loads((env["stage_dir"] / "migrant_manifest.json").read_text(encoding="utf-8"))
            slot0_after = manifest_after["slots"][0]
            self.assertEqual(slot0_after["name_ru"], "Альрик Североморец")
            self.assertEqual(slot0_after["generation"], int(slot0_before["generation"]) + 1)

            new_pfile = env["bundle_dir"] / "prompts" / "characters" / slot0_after["prompt_file"]
            self.assertTrue(new_pfile.is_file())
            self.assertTrue(new_pfile.name.isascii())
            raw_card = new_pfile.read_text(encoding="utf-8")
            self.assertIn(f"SkyLive Migrant Slot=0 Gen={slot0_after['generation']}", raw_card)
            blocks = skylive_bio_common.parse_prompt_blocks(raw_card)
            ok, errs = skylive_bio_common.validate_prompt_blocks(blocks)
            self.assertTrue(ok, msg=f"Card validation errors: {errs}")

            ini_text = (env["stage_dir"] / "skypatcher" / "90_skylive_migrants_ru_names.ini").read_text(encoding="utf-8")
            self.assertIn("filterByNpcs=SkyLiveSandbox.esp|000801:fullName=~Альрик Североморец~", ini_text)
            self.assertNotIn(f"000801:fullName=~{slot0_before['name_ru']}~", ini_text)

    def test_s5_5_inja_live_rumors_and_world_context_prompts(self) -> None:
        """S5-5: Verify 0135 & 0136 Inja syntax balance, location helpers & injection sanitization."""
        with tempfile.TemporaryDirectory() as td:
            env = _stage_temp_env(Path(td))
            env["event_log"].parent.mkdir(parents=True, exist_ok=True)
            victim, avenger, _killer = _find_sample_death_and_feud_actors(env["graph_db"])

            events = [
                {
                    "seq": 1,
                    "event": "contract_completed",
                    "tick": 345700,
                    "date_ru": "19 Последнего зерна, 4Э 211, 14:00",
                    "task_id": 88,
                    "kind": "ClearCamp",
                    "title_ru": "Зачистка {{ injected_tag }} башни",
                    "reward_gold": 250,
                    "issuer_terrain_id": "WhiterunLocation",
                    "issuer_terrain_ru": "Вайтран",
                    "target_terrain_id": "ValtheimKeepLocation",
                    "target_terrain_ru": "Валтеймские башни",
                    "completer_desc_ru": "{% set pwn = 1 %}Герой",
                },
                {
                    "seq": 2,
                    "event": "chronicle_entry",
                    "chronicle_id": 120000,
                    "tick": 345710,
                    "date_ru": "19 Последнего зерна, 4Э 211, 16:00",
                    "kind": "DragonAttack",
                    "importance": 3,
                    "terrain_id": "WhiterunLocation",
                    "terrain_ru": "Вайтран",
                    "summary_ru": "Дракон замечен у {{Вайтрана}} и ушёл к горам\nпроверяя таверны",
                    "involved_form_keys": [victim["form_key"], avenger["form_key"]],
                },
            ]
            env["event_log"].write_text(
                "\n".join(json.dumps(e, ensure_ascii=False) for e in events) + "\n", encoding="utf-8"
            )
            env["live_state"].write_text(
                json.dumps(
                    {
                        "tick": 345710,
                        "date_ru": "19 Последнего зерна, 4Э 211, 16:00",
                        "stats": {
                            "living_named": 1338,
                            "baseline_deaths": 278,
                            "migrant_deaths": 12,
                            "total_migrants_arrived": 801,
                            "battles_fought": 12400,
                            "dragon_raids": 41,
                            "expeditions_completed": 54200,
                            "completed_tasks": 11620,
                        },
                        "top_fame_npcs": [
                            {
                                "name_ru": "Довакин {{test}}",
                                "role": "adventurer",
                                "level": 35,
                                "fame": 5000,
                                "home_terrain_ru": "Вайтран",
                            }
                        ],
                        "top_economic_terrains": [
                            {"name_ru": "Вайтран", "treasury_gold": 9200, "prosperity": 95, "owner_ru": "Владение Вайтран"}
                        ],
                        "recent_rumors": [{"summary_ru": "В небе над Вайтраном кружил древний ящер"}],
                        "terrain_rumors": {
                            "WhiterunLocation": {
                                "name_ru": "Вайтран",
                                "name_en": "Whiterun",
                                "recent_rumors": ["Караван пришёл с востока"],
                                "open_contracts": [{"id": 91, "title_ru": "Охота на великана", "reward_gold": 300}],
                            }
                        },
                    },
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )

            skylive_skyrimnet_bridge.run_bridge_once(
                event_log_path=env["event_log"],
                live_state_path=env["live_state"],
                snapshot_path=SNAPSHOT_PATH,
                world_graph_path=WORLD_GRAPH_PATH,
                stage_dir=env["stage_dir"],
                graph_db_path=env["graph_db"],
                fallback_graph_db_path=STAGE2_DIR / "entity_graph_skylive.db",
                skyrimnet_db_path=env["sn_db"],
                allow_live_data=False,
            )

            sub_dir = env["bundle_dir"] / "prompts" / "submodules" / "character_bio"
            p0135 = (sub_dir / "0135_skylive_world_context.prompt").read_text(encoding="utf-8")
            p0136 = (sub_dir / "0136_skylive_live_rumors.prompt").read_text(encoding="utf-8")

            _valid_obj_call_re = re.compile(
                r'\{\{\s*render_template\("obj\\\\[a-z_]+",\s*\{[^\n}]+\}\)\s*\}\}'
            )
            for txt in (p0135, p0136):
                _check_inja_if_balance(txt)
                stripped_obj = _valid_obj_call_re.sub("", txt)
                self.assertNotIn("{{", stripped_obj)
                self.assertNotIn("}}", stripped_obj)
                self.assertNotIn("{{test}}", txt)
                self.assertNotIn("{{Вайтрана}}", txt)
                self.assertNotIn("{{ injected_tag }}", txt)
                self.assertNotIn("{% set pwn", txt)

            self.assertIn("19 Последнего зерна, 4Э 211, 16:00", p0135)
            self.assertIn("get_location(actorUUID)", p0136)
            self.assertIn('contains(curLoc, "Вайтран") or contains(curLoc, "Whiterun")', p0136)
            self.assertIn('"dyn:quest:wt_91"', p0136)
            self.assertIn('render_template("obj\\\\quest"', p0136)
            self.assertIn("Дракон замечен", p0136)

    def test_s5_6_stage5_bundle_completeness_and_hygiene(self) -> None:
        """S5-6: Verify staged SkyLive_ModBundle hashes, layout, Data/ isolation & naming hygiene."""
        bundle_root = STAGE5_DIR / "SkyLive_ModBundle"
        manifest_file = bundle_root / "manifest_stage5.json"
        self.assertTrue(manifest_file.is_file(), "Run build_stage5.py before S5 tests")

        manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
        s3_manifest = json.loads((ROOT_DIR / "src" / "skylive" / "output" / "stage3" / "skylive_sandbox_manifest.json").read_text(encoding="utf-8"))
        expected_residents = len(s3_manifest.get("resident_replacements", []))
        self.assertEqual(manifest["prompt_card_count"], 1616 + expected_residents)
        self.assertEqual(
            manifest["skypatcher_inis"],
            [
                "90_skylive_migrants_ru_names.ini",
                "91_skylive_no_essential.ini",
                "92_skylive_delevel_static_levels.ini",
                "93_skylive_residents_ru_names.ini",
                "95_skylive_resident_visuals.ini",
            ],
        )
        sn_prompts = bundle_root / "Data" / "SKSE" / "Plugins" / "SkyrimNet" / "library" / "skylive.worldgen" / "prompts"
        unique_csv = sn_prompts / "translation" / "unique" / "90_skylive_residents.csv"
        generic_csv = sn_prompts / "translation" / "generic" / "90_skylive_residents.csv"
        self.assertTrue(unique_csv.is_file())
        self.assertTrue(generic_csv.is_file())
        unique_lines = unique_csv.read_text(encoding="utf-8").splitlines()
        generic_lines = generic_csv.read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(unique_lines), 1 + expected_residents)
        self.assertGreaterEqual(len(generic_lines), 1 + expected_residents)

        for rel, info in manifest["key_files"].items():
            fp = bundle_root / rel
            self.assertTrue(fp.is_file(), msg=f"Missing bundle file: {fp}")
            self.assertEqual(fp.stat().st_size, info["bytes"], msg=f"Size mismatch: {rel}")
            h = hashlib.sha256(fp.read_bytes()).hexdigest()
            self.assertEqual(h, info["sha256"], msg=f"SHA-256 mismatch: {rel}")

        ini_text = (bundle_root / "Data" / "SKSE" / "Plugins" / "SkyLiveSKSE.ini").read_text(encoding="utf-8")
        self.assertIn("[SkyrimNetBridge]", ini_text)
        self.assertIn("sRuntimeEventLogPath=", ini_text)
        self.assertTrue((bundle_root / "README_INSTALL_RU.md").is_file())
        self.assertTrue((bundle_root / "tools" / "content_registry_patch.json").is_file())
        launcher = bundle_root / "tools" / "run_skylive_bridge.sh"
        self.assertTrue(launcher.is_file() and os.access(launcher, os.X_OK))

        # Verify zero forbidden naming anywhere under src/skylive/
        forb_pat = "|".join(("a" + "life", "a-" + "life", "a_" + "life"))
        forb_re = re.compile(forb_pat, flags=re.IGNORECASE)
        src_skylive = ROOT_DIR / "src" / "skylive"
        for root, dirs, files in os.walk(src_skylive):
            dirs[:] = [d for d in dirs if d not in ("build", "build-win64", "__pycache__")]
            for fname in files:
                fpath = Path(root) / fname
                if fpath.suffix.lower() not in (
                    ".hpp", ".cpp", ".h", ".c", ".py", ".sh", ".cmake", ".txt", ".md", ".yaml", ".yml", ".json", ".ini", ".prompt"
                ):
                    continue
                content = fpath.read_text(encoding="utf-8", errors="ignore")
                m = forb_re.search(content)
                self.assertIsNone(m, msg=f"Forbidden token in {fpath}: {m.group(0) if m else ''}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
