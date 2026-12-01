#!/usr/bin/env python3
"""Unit tests for v3 object-ID grounding, past/dead redirection, and pre-TTS sanitization in proxy.py."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[3]
PROXY_DIR = ROOT_DIR / "Data" / "SKSE" / "Plugins" / "SkyrimNet" / "tools" / "entity-guardrail-proxy"
if str(PROXY_DIR) not in sys.path:
    sys.path.insert(0, str(PROXY_DIR))

import proxy  # noqa: E402
from graph_store import EntityGraphStore, EntityNode  # noqa: E402
from scoring import QueryContext  # noqa: E402


def _make_world_fixture(base_dir: Path) -> tuple[proxy.WorldObjectsCache, Path, Path]:
    world_dir = base_dir / "SkyLive" / "world"
    data_dir = base_dir / "SkyLive" / "data"
    world_dir.mkdir(parents=True, exist_ok=True)
    data_dir.mkdir(parents=True, exist_ok=True)

    npcs = {
        "npc:skyrim.esm:0x013274": {
            "id": "npc:skyrim.esm:0x013274",
            "name": "Фолк Огнебород",
            "name_en": "Falk Firebeard",
            "status": "past",
            "replaced_by_id": "npc:skylivesandbox.esp:0x001012",
            "location_id": "loc:skyrim.esm:0x016A04",
        },
        "npc:skylivesandbox.esp:0x001012": {
            "id": "npc:skylivesandbox.esp:0x001012",
            "name": "Ингвар Белый Порог",
            "name_en": "Ingvar White-Threshold",
            "status": "active",
            "occupation": "управитель",
            "location_id": "loc:skyrim.esm:0x016A04",
        },
        "npc:skyrim.esm:0x013BBD": {
            "id": "npc:skyrim.esm:0x013BBD",
            "name": "Сигвард",
            "name_en": "Sigvard",
            "status": "active",
            "occupation": "стражник",
            "location_id": "loc:skyrim.esm:0x018A56",
        },
        "npc:3dnpc.esp:0x0012F5": {
            "id": "npc:3dnpc.esp:0x0012F5",
            "name": "Сигвард",
            "name_en": "Sigvard",
            "status": "active",
            "occupation": "кузнец",
            "location_id": "loc:skyrim.esm:0x018A54",
        },
        "npc:skyrim.esm:0x0132AA": {
            "id": "npc:skyrim.esm:0x0132AA",
            "name": "Сибилла Стентор",
            "name_en": "Sybille Stentor",
            "status": "past",
            "replaced_by_id": "npc:skylivesandbox.esp:0x001043",
        },
        "npc:skylivesandbox.esp:0x001043": {
            "id": "npc:skylivesandbox.esp:0x001043",
            "name": "Лизетт Бомон",
            "name_en": "Lisette Beaumont",
            "status": "active",
            "occupation": "придворный маг",
            "location_id": "loc:skyrim.esm:0x016A04",
        },
    }
    locs = {
        "loc:skyrim.esm:0x016A04": {
            "id": "loc:skyrim.esm:0x016A04",
            "name": "Синий дворец",
            "name_en": "Blue Palace",
        },
        "loc:skyrim.esm:0x018A56": {
            "id": "loc:skyrim.esm:0x018A56",
            "name": "Вайтран",
            "name_en": "Whiterun",
        },
        "loc:skyrim.esm:0x018A54": {
            "id": "loc:skyrim.esm:0x018A54",
            "name": "Маркарт",
            "name_en": "Markarth",
        },
    }
    (world_dir / "npcs.json").write_text(json.dumps(npcs, ensure_ascii=False), encoding="utf-8")
    (world_dir / "locs.json").write_text(json.dumps(locs, ensure_ascii=False), encoding="utf-8")
    (world_dir / "factions.json").write_text("{}", encoding="utf-8")
    (world_dir / "quests.json").write_text("{}", encoding="utf-8")
    (world_dir / "items.json").write_text("{}", encoding="utf-8")
    (world_dir / "dynamic.json").write_text(
        json.dumps(
            {
                "dyn:quest:wt_91": {
                    "id": "dyn:quest:wt_91",
                    "name": "Охота на великана",
                    "cases": {c: "Охота на великана" for c in ("nom", "gen", "dat", "acc", "ins", "pre")},
                    "status": "Open",
                }
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )
    return proxy.WorldObjectsCache(world_dir=str(world_dir), reload_interval_s=0.05), world_dir, data_dir


def _make_store() -> EntityGraphStore:
    store = EntityGraphStore(":memory:")
    for nid, name, loc, occ in (
        ("skyrim.esm:013BB8", "Алвор", "Whiterun", "blacksmith"),
        ("skylivesandbox.esp:001012", "Ингвар Белый Порог", "Solitude", "steward"),
        ("skyrim.esm:013BBD", "Сигвард", "Whiterun", "guard"),
        ("3dnpc.esp:0012F5", "Сигвард", "Markarth", "blacksmith"),
        ("skylivesandbox.esp:001043", "Лизетт Бомон", "Solitude", "court_mage"),
    ):
        store.upsert_node(
            EntityNode(
                node_id=nid,
                name=name,
                gender="M",
                location=loc,
                factions=[f"role:{occ}"],
                is_alive=True,
                is_unique=True,
            )
        )
    return store


class ProxyObjectIdsTestSuite(unittest.TestCase):
    def test_01_sanitize_spoken_object_ids_preserves_audio_tags_narration_and_action(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wc, _wdir, _ddir = _make_world_fixture(Path(td))
            raw = (
                '[whispering] Обратись к <ref id="npc:skylivesandbox.esp:0x001012">Ингвару Белому Порогу</ref> '
                'в <ref id="loc:skyrim.esm:0x016A04">Синем дворце</ref>.\n'
                '*Показывает <npc id="npc:3dnpc.esp:0x0012F5" name="Сигвард" rel="союзник"/> '
                'и контракт <quest id="dyn:quest:wt_91" title="Охота на великана" status="Open"/>.*\n'
                '[emotion-happy] Иди к Ингвар Белый Порог (npc:skylivesandbox.esp:0x001012) или к npc:skyrim.esm:0x013BBD.\n'
                'Заодно загляни в <ref id="loc:skyrim.esm:0x018A56">loc:skyrim.esm:0x018A56</ref>.\n'
                'ACTION: DQ_OfferDynamicQuest PARAMS: {"title":"Поручение","target_id":"npc:3dnpc.esp:0x0012F5","target_name":"Сигвард"}'
            )
            cleaned, events = proxy.sanitize_spoken_object_ids(raw, world_cache=wc)
            self.assertGreaterEqual(len(events), 4)

            lines = cleaned.splitlines()
            self.assertEqual(
                lines[0],
                "[whispering] Обратись к Ингвару Белому Порогу в Синем дворце.",
            )
            self.assertEqual(
                lines[1],
                "*Показывает Сигвард и контракт Охота на великана.*",
            )
            self.assertEqual(
                lines[2],
                "[emotion-happy] Иди к Ингвар Белый Порог или к Сигвард.",
            )
            self.assertEqual(
                lines[3],
                "Заодно загляни в Вайтран.",
            )
            self.assertEqual(
                lines[4],
                'ACTION: DQ_OfferDynamicQuest PARAMS: {"title":"Поручение","target_id":"npc:3dnpc.esp:0x0012F5","target_name":"Сигвард"}',
            )

    def test_02_repair_action_redirects_past_target_id_and_updates_dynamic_json(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wc, world_dir, data_dir = _make_world_fixture(Path(td))
            store = _make_store()
            ctx = QueryContext(speaker_id="skyrim.esm:013BB8", location="Solitude")

            raw = (
                "Ступай в Синий дворец и доложи Фолк Огнебород обо всём.\n"
                'ACTION: DQ_OfferDynamicQuest PARAMS: {"title": "Бумаги для двора", '
                '"target_id": "npc:skyrim.esm:0x013274", "target_name": "Фолк Огнебород", '
                '"loc_id": "loc:skyrim.esm:0x016A04", '
                '"objective": "Передать отчёт Фолк Огнебород в Синем дворце", '
                '"reward_gold": 120, '
                '"reward_items": [{"id": "dyn:item:sealed_ledger_1", "name": "Скреплённая книга учёта"}]}'
            )
            res = proxy.validate_and_repair_response(raw, store, ctx, world_cache=wc)
            self.assertTrue(res.repaired)
            self.assertIn("Ингвар Белый Порог", res.text)
            self.assertNotIn("Фолк Огнебород", res.text.splitlines()[0])

            action_line = [ln for ln in res.text.splitlines() if ln.startswith("ACTION:")][0]
            params = json.loads(action_line.split("PARAMS:", 1)[1].strip())
            self.assertEqual(params["target_id"], "npc:skylivesandbox.esp:0x001012")
            self.assertEqual(params["target_name"], "Ингвар Белый Порог")
            self.assertEqual(params["loc_id"], "loc:skyrim.esm:0x016A04")
            self.assertIn("Ингвар Белый Порог", params["objective"])

            dyn_shard = json.loads((world_dir / "dynamic.json").read_text(encoding="utf-8"))
            q_entries = [v for k, v in dyn_shard.items() if k.startswith("dyn:quest:dq_")]
            self.assertEqual(len(q_entries), 1)
            q_obj = q_entries[0]
            self.assertEqual(q_obj["name"], "Бумаги для двора")
            self.assertEqual(q_obj["giver_id"], "npc:skyrim.esm:013BB8".replace("013BB8", "0x013BB8"))
            self.assertEqual(q_obj["target_npc_id"], "npc:skylivesandbox.esp:0x001012")
            self.assertEqual(q_obj["target_loc_id"], "loc:skyrim.esm:0x016A04")
            self.assertEqual(q_obj["item_ids"], ["dyn:item:sealed_ledger_1"])
            self.assertIn("dyn:item:sealed_ledger_1", dyn_shard)
            self.assertEqual(dyn_shard["dyn:item:sealed_ledger_1"]["name"], "Скреплённая книга учёта")

            dyn_reg = json.loads((data_dir / "dynamic_entities.json").read_text(encoding="utf-8"))
            self.assertEqual(len(dyn_reg["quests"]), 1)
            self.assertEqual(dyn_reg["quests"][0]["target_npc"], "npc:skylivesandbox.esp:0x001012")
            self.assertEqual(len(dyn_reg["items"]), 1)

    def test_03_homonym_target_id_stays_pinned_to_exact_id(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            wc, world_dir, _data_dir = _make_world_fixture(Path(td))
            store = _make_store()
            ctx = QueryContext(speaker_id="skyrim.esm:013BB8", location="Markarth")

            raw = (
                "Поговори с <ref id=\"npc:3dnpc.esp:0x0012F5\">Сигвардом</ref> в Маркарте.\n"
                'ACTION: DQ_OfferDynamicQuest PARAMS: {"title": "Слитки для кузни", '
                '"target_id": "npc:3dnpc.esp:0x0012F5", "target_name": "Сигвард", '
                '"loc_id": "loc:skyrim.esm:0x018A54", "reward_gold": 90}'
            )
            res = proxy.validate_and_repair_response(raw, store, ctx, world_cache=wc)
            action_line = [ln for ln in res.text.splitlines() if ln.startswith("ACTION:")][0]
            params = json.loads(action_line.split("PARAMS:", 1)[1].strip())
            self.assertEqual(params["target_id"], "npc:3dnpc.esp:0x0012F5")
            self.assertEqual(params["target_name"], "Сигвард")
            self.assertNotIn("<ref", res.text)
            self.assertIn("Поговори с Сигвардом в Маркарте.", res.text)

            dyn_shard = json.loads((world_dir / "dynamic.json").read_text(encoding="utf-8"))
            q_entries = [v for k, v in dyn_shard.items() if k.startswith("dyn:quest:dq_")]
            self.assertEqual(len(q_entries), 1)
            self.assertEqual(q_entries[0]["target_npc_id"], "npc:3dnpc.esp:0x0012F5")


if __name__ == "__main__":
    unittest.main(verbosity=2)
