#!/usr/bin/env python3
"""Stage 3 verification suites (S3-1 .. S3-6) for SkyLiveSandbox.esp & SkyPatcher patches."""

from __future__ import annotations

import json
import re
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parents[3]
TOOLS_DIR = ROOT_DIR / "src" / "skylive" / "tools"
DATA_DIR = ROOT_DIR / "Data"
STAGE3_DIR = ROOT_DIR / "src" / "skylive" / "output" / "stage3"
ESP_PATH = STAGE3_DIR / "SkyLiveSandbox.esp"
MANIFEST_PATH = STAGE3_DIR / "skylive_sandbox_manifest.json"
NPCS_JSON = ROOT_DIR / "src" / "skylive" / "data" / "npcs.json"
SNAPSHOT_JSON = ROOT_DIR / "src" / "skylive" / "output" / "worldgen_snapshot.json"

if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import build_sandbox_esp  # noqa: E402
import generate_stage3_patches  # noqa: E402
from tes5_writer import scan_plugin_records, validate_plugin_binary  # noqa: E402


class SkyLiveStage3TestSuite(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.val = validate_plugin_binary(ESP_PATH)
        cls.by_type = cls.val["records_by_type"]
        cls.manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        sky_npcs_and_packs = scan_plugin_records(DATA_DIR / "Skyrim.esm", {"NPC_", "PACK"})
        cls.skyrim_npc_fids = {r["fid"] for r in sky_npcs_and_packs["NPC_"]}
        cls.skyrim_pack_fids = {r["fid"] for r in sky_npcs_and_packs["PACK"]}

    def test_s3_1_binary_structure_and_hedr(self) -> None:
        """S3-1: Verify TES4 Form Version 44, 5 official masters, exact HEDR count, zero duplicates."""
        self.assertEqual(self.val["tes4_version"], 44)
        self.assertEqual(self.val["tes4_flags"], 0)
        self.assertEqual(
            self.val["masters"],
            ["Skyrim.esm", "Update.esm", "Dawnguard.esm", "HearthFires.esm", "Dragonborn.esm"],
        )
        self.assertEqual(
            self.val["hedr_num_records"],
            self.val["records_count"] + self.val["grups_count"],
        )
        resident_cnt = len(self.manifest.get("resident_replacements", []))
        self.assertGreaterEqual(resident_cnt, 700)
        expected_counts = {
            "GLOB": 4,
            "KYWD": 3,
            "FACT": 6,
            "NPC_": 300 + resident_cnt,
            "CELL": 1,
            "REFR": 2,
            "ACHR": 300 + resident_cnt,
            "QUST": 12,
            "PACK": 7,
            "FLST": 6,
        }
        actual_counts = {k: len(v) for k, v in self.by_type.items()}
        self.assertEqual(actual_counts, expected_counts)

    def test_s3_2_migrant_pool_parity_with_cpp(self) -> None:
        """S3-2: Verify 300 migrant NPC_ + unscripted resident NPC_ records contract."""
        all_npcs = sorted(self.by_type["NPC_"], key=lambda r: r["fid"])
        migrant_npcs = [r for r in all_npcs if r["fid"] < 0x05001000]
        resident_npcs = [r for r in all_npcs if r["fid"] >= 0x05001000]
        self.assertEqual(len(migrant_npcs), 300)
        self.assertEqual(len(resident_npcs), len(self.manifest["resident_replacements"]))

        inv_races = {fid: name for name, fid in build_sandbox_esp.RACES.items()}
        race_counts: dict[str, int] = {}
        gender_counts = {"M": 0, "F": 0}
        expected_race_cycle = build_sandbox_esp.build_race_cycle()

        for i, rec in enumerate(migrant_npcs):
            self.assertEqual(rec["fid"], 0x05000801 + i)
            self.assertEqual(rec["edid"], f"SkyLive_Migrant_{i + 1:04d}")

            subs = rec["subs"]
            acbs = next(sd for st, sd in subs if st == b"ACBS")
            aflags, _mag, _sta, lvl, cmin, cmax, spd, _disp, tflags, _ho, _bo = struct.unpack(
                "<IHHhHHHhHhh", acbs
            )
            exp_gender = "M" if (i % 2 == 0) else "F"
            gender_counts[exp_gender] += 1
            self.assertEqual(bool(aflags & 0x00000001), exp_gender == "F")
            self.assertTrue(bool(aflags & 0x00000010), "Expected AutoCalcStats")
            self.assertTrue(bool(aflags & 0x00000020), "Expected Unique")
            self.assertFalse(bool(aflags & 0x00000002), "Essential must be 0")
            self.assertFalse(bool(aflags & 0x00000800), "Protected must be 0")
            self.assertFalse(bool(aflags & 0x00000080), "PCLevelMult must be 0")
            self.assertFalse(bool(aflags & 0x00000008), "Respawn must be 0")
            self.assertEqual(spd, 100)
            self.assertEqual(tflags, 0x0001)
            self.assertGreaterEqual(lvl, 1)
            self.assertLessEqual(lvl, 3)
            self.assertEqual((cmin, cmax), (1, 3))

            rfid = struct.unpack("<I", next(sd for st, sd in subs if st == b"RNAM"))[0]
            race_name = inv_races[rfid]
            self.assertEqual(race_name, expected_race_cycle[i % 100])
            race_counts[race_name] = race_counts.get(race_name, 0) + 1

            tplt_fid = struct.unpack("<I", next(sd for st, sd in subs if st == b"TPLT"))[0]
            self.assertIn(tplt_fid, self.skyrim_npc_fids)

            full_raw = next(sd for st, sd in subs if st == b"FULL")
            self.assertTrue(full_raw.endswith(b"\x00"))
            full_str = full_raw[:-1].decode("utf-8", errors="strict").strip()
            self.assertTrue(full_str)

        self.assertEqual(gender_counts, {"M": 150, "F": 150})
        for race_name, share in build_sandbox_esp.RACE_SHARES:
            self.assertEqual(race_counts[race_name], share * 3)

        # Verify unscripted resident NPCs use UseTraits-only, zero VMAD, and protected exclusions
        stock_keys_replaced = {r["stock_npc"]["form_key"].lower() for r in self.manifest["resident_replacements"]}
        self.assertNotIn("dawnguard.esm:002B6C".lower(), stock_keys_replaced, "Serana must stay untouched")
        self.assertNotIn("skyrim.esm:01BDB4".lower(), stock_keys_replaced, "Astrid must stay untouched")
        for idx, rec in enumerate(resident_npcs):
            self.assertEqual(rec["fid"], 0x05001001 + idx)
            self.assertEqual(rec["edid"], f"SkyLive_Res_{idx + 1:04d}")
            subs = rec["subs"]
            sub_sigs = {st for st, _ in subs}
            self.assertNotIn(b"VMAD", sub_sigs, f"Resident {rec['edid']} must have zero scripts")
            acbs = next(sd for st, sd in subs if st == b"ACBS")
            aflags, _mag, _sta, _lvl, _cmin, _cmax, _spd, _disp, tflags, _ho, _bo = struct.unpack(
                "<IhhHHHHhHhh", acbs
            )
            self.assertEqual(tflags, 0x0001)
            self.assertFalse(bool(aflags & 0x00000002), "Resident must not be Essential")
            self.assertFalse(bool(aflags & 0x00000800), "Resident must not be Protected")
            snam_fid = struct.unpack("<I", next(sd for st, sd in subs if st == b"SNAM")[:4])[0]
            self.assertEqual(snam_fid, 0x05000965)
            pkid_fid = struct.unpack("<I", next(sd for st, sd in subs if st == b"PKID"))[0]
            self.assertEqual(pkid_fid, 0x05000986)

    def test_s3_3_holding_cell_achrs_and_formlists(self) -> None:
        """S3-3: Verify SkyLive_HoldingCell interior GRUPs, markers, Persistent ACHRs, and FLSTs."""
        cells = self.by_type["CELL"]
        self.assertEqual(len(cells), 1)
        hcell = cells[0]
        self.assertEqual(hcell["fid"], 0x05000950)
        self.assertEqual(hcell["edid"], "SkyLive_HoldingCell")
        self.assertEqual(hcell["parent_grups"][:3], [(0, 0x4C4C4543), (2, 4), (3, 8)])

        refrs = sorted(self.by_type["REFR"], key=lambda r: r["fid"])
        self.assertEqual([r["fid"] for r in refrs], [0x05000951, 0x05000952])
        for rr in refrs:
            self.assertEqual(rr["flags"], 0x00000400)

        all_achrs = sorted(self.by_type["ACHR"], key=lambda r: r["fid"])
        migrant_achrs = [r for r in all_achrs if r["fid"] < 0x05002000]
        resident_achrs = [r for r in all_achrs if r["fid"] >= 0x05002000]
        resident_cnt = len(self.manifest["resident_replacements"])
        self.assertEqual(len(migrant_achrs), 300)
        self.assertEqual(len(resident_achrs), resident_cnt)
        for i, ref in enumerate(migrant_achrs):
            self.assertEqual(ref["fid"], 0x05000A01 + i)
            self.assertEqual(ref["edid"], f"SkyLive_MigrantRef_{i + 1:04d}")
            self.assertEqual(ref["flags"], 0x00000400)
            name_fid = struct.unpack("<I", next(sd for st, sd in ref["subs"] if st == b"NAME"))[0]
            self.assertEqual(name_fid, 0x05000801 + i)
        for i, ref in enumerate(resident_achrs):
            self.assertEqual(ref["fid"], 0x05002001 + i)
            self.assertEqual(ref["edid"], f"SkyLive_ResRef_{i + 1:04d}")
            self.assertEqual(ref["flags"], 0x00000400)
            name_fid = struct.unpack("<I", next(sd for st, sd in ref["subs"] if st == b"NAME"))[0]
            self.assertEqual(name_fid, 0x05001001 + i)

        flst_by_edid = {r["edid"]: r for r in self.by_type["FLST"]}
        self.assertEqual(
            {k: sum(1 for st, _ in v["subs"] if st == b"LNAM") for k, v in flst_by_edid.items()},
            {
                "SkyLive_MigrantActorBaseList": 300,
                "SkyLive_MigrantRefList": 300,
                "SkyLive_PackageList": 7,
                "SkyLive_FactionList": 6,
                "SkyLive_ResidentActorList": resident_cnt,
                "SkyLive_ResidentRefList": resident_cnt,
            },
        )

    def test_s3_4_ai_packages_structure(self) -> None:
        """S3-4: Verify all 7 PACK records have valid templates, schedules, NearCurrentLocation PLDT, and clean subrecords."""
        packs = sorted(self.by_type["PACK"], key=lambda r: r["fid"])
        self.assertEqual(len(packs), 7)
        expected_edids = [
            "SkyLive_Pkg_Work",
            "SkyLive_Pkg_Patrol",
            "SkyLive_Pkg_ContractTravel",
            "SkyLive_Pkg_TavernRest",
            "SkyLive_Pkg_AttackTarget",
            "SkyLive_Pkg_FleeToSafety",
            "SkyLive_Pkg_ResidentSandbox",
        ]
        self.assertEqual([p["edid"] for p in packs], expected_edids)

        forbidden_subs = {b"CTDA", b"CIS1", b"CIS2", b"QNAM", b"SCHR", b"SCTX"}
        for p in packs:
            sub_sigs = {st for st, _ in p["subs"]}
            self.assertFalse(sub_sigs & forbidden_subs, f"Stale subrecords in {p['edid']}")
            pkdt = next(sd for st, sd in p["subs"] if st == b"PKDT")
            pkcu = next(sd for st, sd in p["subs"] if st == b"PKCU")
            psdt = next(sd for st, sd in p["subs"] if st == b"PSDT")
            tmpl_fid = struct.unpack("<I", pkcu[4:8])[0]
            self.assertIn(tmpl_fid, self.skyrim_pack_fids)
            self.assertEqual(psdt[:4], b"\xff\xff\x00\xff")

            if p["edid"] == "SkyLive_Pkg_AttackTarget":
                pk_flags = struct.unpack("<I", pkdt[:4])[0]
                self.assertTrue(bool(pk_flags & 0x00800000), "AttackTarget should preserve WeaponsDrawn bit")
            else:
                pk_flags = struct.unpack("<I", pkdt[:4])[0]
                self.assertFalse(bool(pk_flags & 0x00800000), f"{p['edid']} must not set WeaponsDrawn")

            has_target = any(st in (b"PLDT", b"PTDA") for st, _ in p["subs"])
            self.assertTrue(has_target, f"Missing PLDT/PTDA in {p['edid']}")
            if p["edid"] in ("SkyLive_Pkg_Work", "SkyLive_Pkg_TavernRest", "SkyLive_Pkg_ResidentSandbox"):
                pldt = next(sd for st, sd in p["subs"] if st == b"PLDT")
                self.assertEqual(struct.unpack("<I", pldt[:4])[0], 12, f"{p['edid']} must use PLDT type 12")

    def test_s3_5_vanilla_quest_suppression_and_utf8_lstrings(self) -> None:
        """S3-5: Verify quest suppression, cleared Essential aliases, UTF-8 text, and MQ101/DB preservation."""
        qust_by_fid = {r["fid"]: r for r in self.by_type["QUST"]}
        self.assertNotIn(0x0003372B, qust_by_fid, "MQ101 must remain untouched for Alternate Start")
        self.assertNotIn(0x00050F2E, qust_by_fid, "DBEntranceQuest must remain untouched (Item 4)")
        self.assertIn(0x050009A0, qust_by_fid, "Controller quest missing")

        for qfid in build_sandbox_esp.SILENCE_AND_DEESSENTIALIZE_QUSTS:
            q = qust_by_fid[qfid]
            dnam = next(sd for st, sd in q["subs"] if st == b"DNAM")
            qflags = struct.unpack("<H", dnam[:2])[0]
            self.assertFalse(bool(qflags & 0x0001), f"Start Game Enabled still active on {q['edid']}")

        for qfid in build_sandbox_esp.DEESSENTIALIZE_ALIAS_ONLY_QUSTS:
            q = qust_by_fid[qfid]
            dnam = next(sd for st, sd in q["subs"] if st == b"DNAM")
            qflags = struct.unpack("<H", dnam[:2])[0]
            self.assertTrue(bool(qflags & 0x0001), f"Alias-only quest {q['edid']} lost Start Game Enabled")

        for q in qust_by_fid.values():
            for st, sd in q["subs"]:
                if st == b"FNAM" and len(sd) >= 4:
                    aflags = struct.unpack("<I", sd[:4])[0]
                    self.assertEqual(aflags & 0x000C, 0, f"Essential/Protected alias left in {q['edid']}")
                elif st in (b"FULL", b"NNAM", b"CNAM"):
                    self.assertTrue(sd.endswith(b"\x00"), f"Unresolved binary lstring in {q['edid']} {st!r}")
                    txt = sd[:-1].decode("utf-8", errors="strict")
                    self.assertNotIn("\ufffd", txt)

    def test_s3_6_skypatcher_inis_guards_manifest_and_hygiene(self) -> None:
        """S3-6: Verify SkyPatcher INIs, Data/ write guard, manifest consistency, and zero forbidden names."""
        sp_dir = STAGE3_DIR / "skypatcher" / "npc" / "SkyLive"
        ini90 = (sp_dir / "90_skylive_migrants_ru_names.ini").read_text(encoding="utf-8")
        ini91 = (sp_dir / "91_skylive_no_essential.ini").read_text(encoding="utf-8")
        ini92 = (sp_dir / "92_skylive_delevel_static_levels.ini").read_text(encoding="utf-8")
        ini93 = (sp_dir / "93_skylive_residents_ru_names.ini").read_text(encoding="utf-8")
        ini95 = (sp_dir / "95_skylive_resident_visuals.ini").read_text(encoding="utf-8")

        self.assertIn("SkyLiveSandbox.esp|", ini90)
        res_name_lines = [ln for ln in ini93.splitlines() if ln.startswith("filterByNpcs=")]
        self.assertEqual(len(res_name_lines), len(self.manifest["resident_replacements"]))
        vis_lines = [ln for ln in ini95.splitlines() if ln.startswith("filterByNpcs=")]
        self.assertGreater(len(vis_lines), 0)
        for ln in vis_lines:
            self.assertRegex(ln, r"^filterByNpcs=SkyLiveSandbox\.esp\|[0-9A-F]+:(?:copyVisualStyle|skin)=")
        self.assertIn("filterByEssential=true:filterByNpcsExcluded=Skyrim.esm|000007:setEssential=false:setProtected=false", ini91)
        self.assertIn("filterByProtected=true:filterByNpcsExcluded=Skyrim.esm|000007:setProtected=false", ini91)
        self.assertIn("filterByKeywords=Skyrim.esm|035D59:setPcLevelMult=false:level=65", ini92)
        self.assertIn("filterByFactions=Skyrim.esm|01BCC0:filterByPCLevelMult=true:setPcLevelMult=false:level=10", ini92)
        self.assertIn("filterByFactions=Skyrim.esm|043599:filterByPCLevelMult=true:setPcLevelMult=false:level=12", ini92)
        self.assertIn("filterByFactions=Skyrim.esm|086EEE:filterByPCLevelMult=true:setPcLevelMult=false:level=22", ini92)

        npc_rules_91 = [ln for ln in ini91.splitlines() if ln.startswith("filterByNpcs=")]
        npc_rules_92 = [ln for ln in ini92.splitlines() if ln.startswith("filterByNpcs=")]
        self.assertEqual(len(npc_rules_91), 1340)
        self.assertEqual(len(npc_rules_92), 1340)

        for ln in npc_rules_91:
            self.assertRegex(ln, r"^filterByNpcs=[A-Za-z0-9_.-]+\|[0-9A-F]{6}:setEssential=false:setProtected=false$")
        for ln in npc_rules_92:
            self.assertRegex(ln, r"^filterByNpcs=[A-Za-z0-9_.-]+\|[0-9A-F]{6}:setPcLevelMult=false:level=\d{1,2}$")

        # Data/ write guards
        with self.assertRaises(PermissionError):
            build_sandbox_esp.build_sandbox_esp(
                data_dir=DATA_DIR,
                out_esp=DATA_DIR / "SkyLiveSandbox_test_should_fail.esp",
                snapshot_path=SNAPSHOT_JSON,
                allow_live_data=False,
            )
        with tempfile.TemporaryDirectory() as _tmp:
            with self.assertRaises(PermissionError):
                generate_stage3_patches.generate_stage3_patches(
                    npcs_json_path=NPCS_JSON,
                    snapshot_path=SNAPSHOT_JSON,
                    out_dir=DATA_DIR / "SKSE" / "Plugins" / "SkyPatcher",
                    data_dir=DATA_DIR,
                    allow_live_data=False,
                )

        # Manifest parity with compiled ESP
        self.assertEqual(self.manifest["plugin_name"], "SkyLiveSandbox.esp")
        self.assertEqual(len(self.manifest["migrant_slots"]), 300)
        self.assertEqual(self.manifest["baseline_npc_count"], 1340)
        self.assertEqual(len(self.manifest["runtime_dlc_quests_to_stop"]), 4)

        # Hygiene check against forbidden strings (build pattern dynamically so test file itself stays clean)
        forbid_pat = "|".join(("a" + "life", "a-" + "life", "a_" + "life"))
        proc = subprocess.run(
            [
                "grep",
                "-riE",
                "--exclude-dir=build",
                "--exclude-dir=build-win64",
                "--exclude-dir=__pycache__",
                forbid_pat,
                str(ROOT_DIR / "src" / "skylive"),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 1, f"Forbidden name match found:\n{proc.stdout}")


if __name__ == "__main__":
    suite = unittest.defaultTestLoader.loadTestsFromTestCase(SkyLiveStage3TestSuite)
    runner = unittest.TextTestRunner(verbosity=2)
    res = runner.run(suite)
    raise SystemExit(0 if res.wasSuccessful() else 1)
