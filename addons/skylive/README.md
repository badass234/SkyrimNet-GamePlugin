# SkyLive — Autonomous Living World Simulation Engine

**SkyLive** is a standalone C++23 simulation core (`skylive_core`) and tooling suite designed to turn Skyrim into an autonomous, unscripted living sandbox:

- **Smart Terrains**: Cities, towns, villages, inns, farms, lumber mills, mines, military forts, bandit camps, Forsworn redoubts, Nordic/Dwarven ruins, vampire/warlock lairs, giant camps, dragon roosts, and 8 border/port entry hubs.
- **Road Graph & Continuous Offline Travel**: Real Skyrim navmesh road graph (`1,830+` nodes stitched into 1 connected component + Solstheim ferry link) with A* pathfinding and continuous `(x, y)` squad tracking.
- **Offline Combat & Zero Essential Protection**: Multi-round ranged/magic/melee resolution, fortification bonuses, civilian sheltering during city/town raids, morale routing, looting, gear upgrades, permanent death of any NPC, and automatic `BloodFeud` creation.
- **WorldTask Board**: Dynamic contracts (`ClearCamp`, `DragonHunt`, `EscortCaravan`, `TradeDelivery`, `PatrolRoad`, `BountyManhunt`, `RetakeFort`, `SupplyRun`) claimed and executed autonomously by mercenary companies, guild squads, patrols, and indebted adventurers.
- **Monthly Population Homeostasis**: Fixed 300-slot reusable migrant pool (`SkyLive_Migrant_0001`..`SkyLive_Migrant_0300`), stratified across `(Race × Gender × VoiceSlot)` with incrementing `migrant_generation` on slot reuse, entering through 8 border/port hubs and walking real roads to fill vacant roles.
- **World-Gen & Binary Persistence**: Fast multi-year historical simulation outputting a Russian chronicle (`chronicle_ru.md`), Stage-2 LLM/graph snapshot (`worldgen_snapshot.json`), and deterministic `"SKLV"` binary save state (`worldgen_state.sklv`).

---

## Directory Layout

- `configs/` — Runtime YAML configs (`simulation.yaml`, `roles_and_terrains.yaml`, `names_ru.yaml`)
- `tools/` — Binary ESM/ESP + BSA `.STRINGS` + SkyPatcher + road network extractor (`extract_world_data.py`)
- `data/` — Extracted world graph (`world_graph.json`), macro-factions (`factions.json`), and living NPC seed (`npcs.json`)
- `include/skylive/` & `src/` — Pure standard C++23 `skylive_core` library (zero third-party C++ dependencies; Linux & Win64 `clang-cl`/MSVC portable)
- `apps/skylive_cli.cpp` — `skylive_cli` (`worldgen` & `inspect` commands)
- `tests/skylive_tests.cpp` — Automated unit, determinism, and balance suite (`skylive_tests`)

---

## Quick Start (Linux Console / Stage 1)

```bash
# 1. Extract real Skyrim + DLC + 3DNPC world data and road graph
python3 src/skylive/tools/extract_world_data.py --game-data Data --out-dir src/skylive/data

# 2. Build skylive_core, skylive_cli, and skylive_tests
cmake -S src/skylive -B src/skylive/build -G Ninja -DCMAKE_BUILD_TYPE=Release
cmake --build src/skylive/build

# 3. Run automated verification suite
./src/skylive/build/skylive_tests --data-dir src/skylive/data --config-dir src/skylive/configs

# 4. Run 2-year World-Gen simulation
./src/skylive/build/skylive_cli worldgen \
  --data-dir src/skylive/data \
  --config-dir src/skylive/configs \
  --years 2 --seed 2026 \
  --out-dir src/skylive/output

# 5. Inspect saved simulation state
./src/skylive/build/skylive_cli inspect --state src/skylive/output/worldgen_state.sklv --tasks
```

---

## Stage 3/4 Cutover Checklist (Mod Disabling & Conflict Resolution)

In Stage 1, existing `Data/` plugins remain untouched. When deploying Stage 3/4 (`SkyLiveSandbox.esp` + `SkyLive.dll` SKSE plugin), disable overlapping AI directors so `skylive_core` has sole authority over travel, faction warfare, economy, and schedules:

1. **IntelEngine** (must be disabled before activating `SkyLive.dll`):
   - Disable `Data/IntelEngine.esp`, `Data/CalmSandboxes - IntelEngine.esp`, and `Data/SKSE/Plugins/IntelEngine.dll` (plus `Data/SKSE/Plugins/SkyrimNet/external/galanx.intelengine` actions if superseded).
2. **SeverActions** (`Data/SKSE/Plugins/SeverActions/Modules/*.json`):
   - Disable conflicting macro-simulation modules: `travel.json`, `travelcore.json`, `couriers.json`, `economy.json`, `enterprises.json` (or disable `SeverActionsNative.dll` completely if SkyLive manages all packages and behaviors).
3. **SkyrimNet Integration (Stage 2 & 5)**:
   - Keep `SkyrimNet.dll` and `entity-guardrail-proxy` active; Stage 2 syncs `worldgen_snapshot.json` into `entity_graph.db` and generates `.prompt` character cards while purging stale `SkyLive_Migrant_*` memories whenever `migrant_generation` increments.
