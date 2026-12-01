#!/usr/bin/env python3
"""Stage 2 verification suites (S2-1 .. S2-6) for SkyLive."""

from __future__ import annotations

import asyncio
import copy
import json
import re
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[3]
TOOLS_DIR = ROOT_DIR / "src" / "skylive" / "tools"
PROXY_DIR = ROOT_DIR / "Data" / "SKSE" / "Plugins" / "SkyrimNet" / "tools" / "entity-guardrail-proxy"
OVERLAY_CHAR_DIR = ROOT_DIR / "Data" / "SKSE" / "Plugins" / "SkyrimNet" / "overlay" / "prompts" / "characters"
SNAPSHOT_PATH = ROOT_DIR / "src" / "skylive" / "output" / "worldgen_snapshot.json"
STAGE2_DIR = ROOT_DIR / "src" / "skylive" / "output" / "stage2"
SOURCE_DB = PROXY_DIR / "entity_graph.db"

for p in (TOOLS_DIR, PROXY_DIR):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import generate_bios  # noqa: E402
import graph_store  # noqa: E402
import migrant_card_generator  # noqa: E402
import scoring  # noqa: E402
import sync_entity_graph  # noqa: E402
from skylive_bio_common import (  # noqa: E402
    OVERLAY_PRESERVABLE_BLOCKS,
    PROMPT_BLOCKS,
    canonical_form_key,
    has_cyrillic,
    parse_prompt_blocks,
)


class SkyLiveStage2TestSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.snapshot = json.loads(SNAPSHOT_PATH.read_text(encoding="utf-8"))
        cls.bio_manifest = json.loads((STAGE2_DIR / "bio_manifest.json").read_text(encoding="utf-8"))
        cls.migrant_manifest = json.loads((STAGE2_DIR / "migrant_manifest.json").read_text(encoding="utf-8"))
        cls.bundle_dir = STAGE2_DIR / "skylive_skyrimnet_bundle"
        cls.char_dir = cls.bundle_dir / "prompts" / "characters"

    def test_s2_1_baseline_prompts_and_overlay_preservation(self) -> None:
        """S2-1: Validate 1340 baseline .prompt cards, overlay blocks, world context, and bundle manifest."""
        entries = self.bio_manifest["entries"]
        self.assertEqual(len(entries), 1340)
        self.assertEqual(self.bio_manifest["total_cards"], 1340)

        for entry in entries:
            fname = entry["prompt_file"]
            self.assertTrue(fname.isascii(), f"Non-ASCII filename: {fname}")
            pfile = self.char_dir / fname
            self.assertTrue(pfile.is_file(), f"Missing prompt card: {pfile}")
            raw = pfile.read_text(encoding="utf-8")
            self.assertNotIn("привёл неё", raw)
            self.assertNotIn("типичный(ая)", raw)
            self.assertNotIn("[PLACEHOLDER", raw)
            self.assertNotIn("TODO", raw)
            self.assertNotIn("TBD", raw)

            blocks = parse_prompt_blocks(raw)
            self.assertEqual(set(blocks.keys()), set(PROMPT_BLOCKS), f"Missing blocks in {fname}")
            for bname in PROMPT_BLOCKS:
                self.assertTrue(blocks[bname].strip(), f"Empty block {bname} in {fname}")
            for req_cyr in ("summary", "background", "occupation"):
                self.assertTrue(has_cyrillic(blocks[req_cyr]), f"Non-Cyrillic {req_cyr} in {fname}")

        # Exact filenames preserved
        self.assertTrue((self.char_dir / "bjorlam_698.prompt").is_file())
        self.assertTrue((self.char_dir / "aela_the_huntress_697.prompt").is_file())

        # Curated Russian overlay blocks preserved verbatim (Aela's overlay card is pruned in 4E 211
        # because she is banished; fall back to any overlay card that is still live and generated).
        world_dir = ROOT_DIR / "Data" / "SKSE" / "Plugins" / "SkyLive" / "world"
        world_objs: dict[str, dict] = {}
        for shard_name in ("npcs.json", "locs.json", "factions.json", "quests.json", "items.json", "dynamic.json"):
            spath = world_dir / shard_name
            if spath.is_file():
                world_objs.update(json.loads(spath.read_text(encoding="utf-8")))

        obj_ref_re = re.compile(r'\{\{\s*render_template\("obj\\\\ref",\s*(\{[^\n}]+\})\s*\)\s*\}\}')

        def _render_v3_obj_refs(text: str) -> str:
            def _sub(m: re.Match[str]) -> str:
                args = json.loads(m.group(1))
                rec = world_objs.get(args.get("id", "")) or {}
                lang = args.get("lang") or "ru"
                case = args.get("case") or "nom"
                part_first = args.get("part") == "first"
                if lang == "en":
                    if part_first and isinstance(rec.get("first_cases_en"), dict) and case in rec["first_cases_en"]:
                        return str(rec["first_cases_en"][case])
                    if isinstance(rec.get("cases_en"), dict) and case in rec["cases_en"]:
                        return str(rec["cases_en"][case])
                    return str(rec.get("name_en") or rec.get("name") or args.get("id", ""))
                if part_first and isinstance(rec.get("first_cases"), dict) and case in rec["first_cases"]:
                    return str(rec["first_cases"][case])
                if isinstance(rec.get("cases"), dict) and case in rec["cases"]:
                    return str(rec["cases"][case])
                return str(rec.get("name") or args.get("id", ""))

            return obj_ref_re.sub(_sub, text)

        ov_name = "aela_the_huntress_697.prompt"
        if not (OVERLAY_CHAR_DIR / ov_name).is_file():
            live = [p.name for p in sorted(OVERLAY_CHAR_DIR.glob("*.prompt")) if (self.char_dir / p.name).is_file()]
            self.assertTrue(live, "No overlay card shared with generated stage2 cards")
            ov_name = live[0]
        ov_aela = parse_prompt_blocks((OVERLAY_CHAR_DIR / ov_name).read_text(encoding="utf-8"))
        gen_aela = parse_prompt_blocks((self.char_dir / ov_name).read_text(encoding="utf-8"))
        for bname in OVERLAY_PRESERVABLE_BLOCKS:
            if has_cyrillic(ov_aela.get(bname, "")) and bname in gen_aela:
                self.assertEqual(_render_v3_obj_refs(gen_aela[bname]), _render_v3_obj_refs(ov_aela[bname]))

        # World context submodule reflects 10-year dragon raids & Russian role labels
        world_ctx = (self.bundle_dir / "prompts" / "submodules" / "character_bio" / "0135_skylive_world_context.prompt").read_text(encoding="utf-8")
        self.assertIn("40 драконьих налётов", world_ctx)
        self.assertNotIn("(adventurer,", world_ctx)
        self.assertNotIn("(mercenary,", world_ctx)

        # Bundle manifest valid
        bman = json.loads((self.bundle_dir / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(bman["id"], "skylive.worldgen")
        self.assertEqual(bman["type"], "bundle")

    def test_s2_2_migrant_cards_and_skypatcher_ini(self) -> None:
        """S2-2: Validate active migrant cards, Slot/Gen headers, and SkyPatcher INI rules."""
        active_slots = [s for s in self.migrant_manifest["slots"] if s["alive"]]
        self.assertGreaterEqual(len(active_slots), 200)
        self.assertEqual(len(active_slots), self.migrant_manifest["active_living_migrants"])

        header_re = re.compile(
            r"^\{#- SkyLive Migrant Slot=\d+ Gen=\d+ Form=skylive_sandbox\.esp:[0-9a-f]{6} -#\}"
        )
        for slot in active_slots:
            fname = slot["prompt_file"]
            self.assertTrue(fname.isascii(), f"Non-ASCII migrant card filename: {fname}")
            raw = (self.char_dir / fname).read_text(encoding="utf-8")
            self.assertRegex(raw.splitlines()[0], header_re)
            blocks = parse_prompt_blocks(raw)
            self.assertEqual(set(blocks.keys()), set(PROMPT_BLOCKS))
            for bname in ("summary", "background", "occupation"):
                self.assertTrue(has_cyrillic(blocks[bname]))

        ini_text = (STAGE2_DIR / "skypatcher" / "90_skylive_migrants_ru_names.ini").read_text(encoding="utf-8")
        ini_rules = [ln.strip() for ln in ini_text.splitlines() if ln.strip().startswith("filterByNpcs=")]
        self.assertEqual(len(ini_rules), len(active_slots))
        rule_re = re.compile(r"^filterByNpcs=SkyLiveSandbox\.esp\|[0-9A-F]{6}:fullName=~[^~\r\n]+~$")
        for rule in ini_rules:
            self.assertRegex(rule, rule_re)

    def test_s2_3_dry_run_llm_async_and_sqlite_cache_reuse(self) -> None:
        """S2-3: Validate --dry-run-llm async pipeline and SHA-256 SQLite cache hit reuse."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            cache_db = tmp_dir / "bio_cache.sqlite"
            args1 = generate_bios.parse_args(
                [
                    "--snapshot",
                    str(SNAPSHOT_PATH),
                    "--skyrimnet-root",
                    str(ROOT_DIR / "Data" / "SKSE" / "Plugins" / "SkyrimNet"),
                    "--out-dir",
                    str(tmp_dir),
                    "--mode",
                    "deterministic",
                    "--dry-run-llm",
                    "--cache-db",
                    str(cache_db),
                    "--limit",
                    "15",
                ]
            )
            man1 = asyncio.run(generate_bios.run_generation_async(args1))
            self.assertEqual(man1["total_cards"], 15)
            self.assertTrue(all(e["generation_mode"] == "dry_run_llm" for e in man1["entries"]))

            con = sqlite3.connect(str(cache_db))
            try:
                cnt = int(con.execute("SELECT COUNT(*) FROM bio_cache").fetchone()[0])
            finally:
                con.close()
            self.assertEqual(cnt, 15)

            man2 = asyncio.run(generate_bios.run_generation_async(args1))
            self.assertEqual(man2["total_cards"], 15)
            self.assertTrue(all(e["generation_mode"] == "dry_run_llm_cached" for e in man2["entries"]))

    def test_s2_4_synthetic_migrant_slot_reincarnation_wave(self) -> None:
        """S2-4: Simulate monthly slot deaths & new occupants; verify reset queue, prompt swap, and INI."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            snap1_path = tmp_dir / "snap_wave1.json"
            snap1_path.write_text(SNAPSHOT_PATH.read_text(encoding="utf-8"), encoding="utf-8")

            migrant_card_generator.generate_migrants(
                snapshot_path=snap1_path,
                out_dir=tmp_dir,
                prev_manifest_path=None,
            )
            man1 = json.loads((tmp_dir / "migrant_manifest.json").read_text(encoding="utf-8"))
            targets = [s for s in man1["slots"] if s["alive"]][:2]
            self.assertEqual(len(targets), 2)

            old_files = [s["prompt_file"] for s in targets]
            for f in old_files:
                self.assertTrue((tmp_dir / "skylive_skyrimnet_bundle" / "prompts" / "characters" / f).is_file())

            # Mutate Wave 2: kill old occupants and insert next generation on same slots
            snap2 = copy.deepcopy(self.snapshot)
            max_uid = max(int(n["uid"]) for n in snap2["npcs"])
            new_names = ["Тестослав Проверкин", "Рада Переселенкова"]
            target_fks = {t["form_key"].lower(): t for t in targets}

            for n in snap2["npcs"]:
                if n.get("is_migrant") and n.get("form_key", "").lower() in target_fks and int(n["uid"]) == target_fks[n["form_key"].lower()]["uid"]:
                    n["alive"] = False
                    n["death_info"] = {
                        "death_date_ru": "18 Последнего зерна, 4Э 211",
                        "killer_desc_ru": "Разбойники на тракте",
                        "killer_uid": 0,
                    }

            for idx, (old_slot, new_name) in enumerate(zip(targets, new_names), start=1):
                new_uid = max_uid + idx
                snap2["npcs"].append(
                    {
                        "uid": new_uid,
                        "form_key": old_slot["form_key"],
                        "editor_id": old_slot["editor_id"],
                        "name_ru": new_name,
                        "name_en": "",
                        "race": old_slot["race"] or "Nord",
                        "gender": "F" if idx == 2 else "M",
                        "alive": True,
                        "is_migrant": True,
                        "migrant_slot_id": old_slot["slot_id"],
                        "migrant_generation": old_slot["generation"] + 1,
                        "origin_province_ru": "Сиродил",
                        "arrival_reason_ru": "наёмник в поисках заработка",
                        "level": 2,
                        "xp": 0,
                        "gear_tier": 1,
                        "gold": 40,
                        "debt_gold": 0,
                        "creditor_uid": 0,
                        "fame": 0,
                        "kills": 0,
                        "completed_contracts": 0,
                        "expeditions_completed": 0,
                        "role": "mercenary",
                        "faction_id": "Hold_Whiterun",
                        "home_terrain": "WhiterunLocation",
                        "current_terrain": "WhiterunLocation",
                        "relationships": [],
                        "life_events": [
                            {
                                "date_ru": "18 Последнего зерна, 4Э 211",
                                "text_ru": "Прибыл(а) в Вайтран на смену павшему предшественнику",
                            }
                        ],
                    }
                )

            snap2_path = tmp_dir / "snap_wave2.json"
            snap2_path.write_text(json.dumps(snap2, ensure_ascii=False), encoding="utf-8")
            migrant_card_generator.generate_migrants(
                snapshot_path=snap2_path,
                out_dir=tmp_dir,
                prev_manifest_path=tmp_dir / "migrant_manifest.json",
            )

            reset_q = json.loads((tmp_dir / "memory_reset_queue.json").read_text(encoding="utf-8"))
            self.assertEqual(reset_q["count"], 2)
            self.assertEqual({e["new_name_ru"] for e in reset_q["events"]}, set(new_names))

            char_out = tmp_dir / "skylive_skyrimnet_bundle" / "prompts" / "characters"
            for old_f in old_files:
                self.assertFalse((char_out / old_f).exists(), f"Old prompt card not removed: {old_f}")

            man2 = json.loads((tmp_dir / "migrant_manifest.json").read_text(encoding="utf-8"))
            by_fk2 = {s["form_key"].lower(): s for s in man2["slots"]}
            for old_slot, new_name in zip(targets, new_names):
                s2 = by_fk2[old_slot["form_key"].lower()]
                self.assertEqual(s2["generation"], old_slot["generation"] + 1)
                self.assertEqual(s2["name_ru"], new_name)
                new_card = (char_out / s2["prompt_file"]).read_text(encoding="utf-8")
                self.assertIn(f"Gen={old_slot['generation'] + 1}", new_card.splitlines()[0])

            ini_wave2 = (tmp_dir / "skypatcher" / "90_skylive_migrants_ru_names.ini").read_text(encoding="utf-8")
            for new_name in new_names:
                self.assertIn(f"fullName=~{new_name}~", ini_wave2)

    def test_s2_5_entity_graph_guard_format_and_idempotency(self) -> None:
        """S2-5: Verify Data/ write guard, node formats/archived generations, and in-place idempotency."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp_dir = Path(tmp)
            # Guard against live Data/ target
            with self.assertRaises(PermissionError):
                sync_entity_graph.sync_entity_graph(
                    snapshot_path=SNAPSHOT_PATH,
                    source_db=SOURCE_DB,
                    target_db=PROXY_DIR / "entity_graph_test_should_fail.db",
                    out_dir=tmp_dir,
                    allow_live_data=False,
                )

            staged_db = STAGE2_DIR / "entity_graph_skylive.db"
            con = sqlite3.connect(str(staged_db))
            try:
                mig_ids = [
                    row[0]
                    for row in con.execute(
                        "SELECT node_id FROM nodes WHERE LOWER(node_id) LIKE 'skylive_sandbox.esp:%'"
                    ).fetchall()
                ]
                self.assertGreaterEqual(len(mig_ids), 250)
                mig_id_re = re.compile(r"^skylive_sandbox\.esp:[0-9A-F]{6}$")
                for nid in mig_ids:
                    self.assertRegex(nid, mig_id_re)

                archived_hits = 0
                for (mjson,) in con.execute(
                    "SELECT metadata_json FROM nodes WHERE LOWER(node_id) LIKE 'skylive_sandbox.esp:%'"
                ).fetchall():
                    meta = json.loads(mjson or "{}")
                    if meta.get("previous_generations"):
                        archived_hits += 1
                self.assertGreater(archived_hits, 50)

                dead_base = [n for n in self.snapshot["npcs"] if not n["is_migrant"] and not n["alive"]][:10]
                for dn in dead_base:
                    row = con.execute(
                        "SELECT is_alive FROM nodes WHERE LOWER(node_id) = ?",
                        (dn["form_key"].lower(),),
                    ).fetchone()
                    self.assertIsNotNone(row)
                    self.assertEqual(int(row[0]), 0)
            finally:
                con.close()

            # Idempotent in-place re-sync on copied DB
            copy_db = tmp_dir / "entity_graph_copy.db"
            shutil.copy2(staged_db, copy_db)
            rep1 = sync_entity_graph.sync_entity_graph(
                snapshot_path=SNAPSHOT_PATH,
                source_db=SOURCE_DB,
                target_db=copy_db,
                out_dir=tmp_dir,
                in_place=True,
            )
            rep2 = sync_entity_graph.sync_entity_graph(
                snapshot_path=SNAPSHOT_PATH,
                source_db=SOURCE_DB,
                target_db=copy_db,
                out_dir=tmp_dir,
                in_place=True,
            )
            self.assertEqual(rep1["nodes_total"], rep2["nodes_total"])
            self.assertEqual(rep1["edges_total"], rep2["edges_total"])
            self.assertEqual(rep1["skylive_edges_written"], rep2["skylive_edges_written"])

    def test_s2_6_entity_graph_proxy_store_and_scoring_integration(self) -> None:
        """S2-6: Load synced DB via real EntityGraphStore and test resolve_name & rank_candidates."""
        store = graph_store.EntityGraphStore.load_sqlite(str(STAGE2_DIR / "entity_graph_skylive.db"))

        aela_nodes = store.resolve_name("Эйла Охотница")
        self.assertTrue(aela_nodes)
        aela = aela_nodes[0]
        self.assertEqual(aela.node_id, "skyrim.esm:01A696")

        cands = scoring.rank_candidates(
            store,
            scoring.QueryContext(speaker_id=aela.node_id, location=aela.location, limit=10),
        )
        self.assertTrue(cands)
        for cand in cands:
            self.assertTrue(cand.node.is_alive)
            self.assertTrue(cand.node.is_unique)

        # Resolve active living migrant by Russian name & verify rank_candidates
        active_mig = next(s for s in self.migrant_manifest["slots"] if s["alive"])
        mig_nodes = [
            n
            for n in store.resolve_name(active_mig["name_ru"])
            if n.node_id.upper() == canonical_form_key(active_mig["form_key"]).upper()
        ]
        self.assertTrue(mig_nodes, f"Failed to resolve migrant node {active_mig['name_ru']}")
        mig_node = mig_nodes[0]
        self.assertTrue(mig_node.is_alive)
        mig_cands = scoring.rank_candidates(
            store,
            scoring.QueryContext(speaker_id=mig_node.node_id, location=mig_node.location, limit=5),
        )
        for cand in mig_cands:
            self.assertTrue(cand.node.is_alive)
            self.assertTrue(cand.node.is_unique)

        # Verify dead baseline SkyLive NPCs are excluded from scoring
        dead_base = next(n for n in self.snapshot["npcs"] if not n["is_migrant"] and not n["alive"])
        dead_node = store.nodes.get(canonical_form_key(dead_base["form_key"])) or next(
            (v for k, v in store.nodes.items() if k.lower() == dead_base["form_key"].lower()),
            None,
        )
        self.assertIsNotNone(dead_node)
        assert dead_node is not None
        self.assertFalse(dead_node.is_alive)

        dead_cands = scoring.rank_candidates(
            store,
            scoring.QueryContext(
                speaker_id=aela.node_id,
                location=dead_node.location,
                nearby_names=(dead_node.name,),
                limit=10,
            ),
        )
        self.assertNotIn(dead_node.node_id, {c.node.node_id for c in dead_cands})


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SkyLiveStage2TestSuite)
    runner = unittest.TextTestRunner(verbosity=2)
    result = runner.run(suite)
    raise SystemExit(0 if result.wasSuccessful() else 1)
