#include "skylive/offline_combat.hpp"
#include "skylive/serialization.hpp"
#include "skylive/simulation.hpp"

#include <chrono>
#include <cmath>
#include <filesystem>
#include <format>
#include <iostream>
#include <set>
#include <stdexcept>
#include <string>
#include <vector>

namespace {

#define SKYLIVE_CHECK(cond, msg)                                                      \
    do {                                                                              \
        if (!(cond)) {                                                                \
            throw std::runtime_error(std::format("Assertion failed ({}): {}", #cond, (msg))); \
        }                                                                             \
    } while (0)

bool has_utf8_cyrillic(const std::string& s) {
    for (size_t i = 0; i + 1 < s.size(); ++i) {
        auto b0 = static_cast<unsigned char>(s[i]);
        auto b1 = static_cast<unsigned char>(s[i + 1]);
        if ((b0 == 0xD0 || b0 == 0xD1) && (b1 >= 0x80 && b1 <= 0xBF)) return true;
    }
    return false;
}

bool is_ascii_only(const std::string& s) {
    for (unsigned char c : s) {
        if (c >= 0x80) return false;
    }
    return !s.empty();
}

void test_1_extracted_data_integrity(const std::string& data_dir, const std::string& config_dir) {
    skylive::SkyLiveWorld w;
    w.load_from_files(data_dir, config_dir, 42ULL);

    SKYLIVE_CHECK(w.road_graph().count_connected_components() == 1, "Road graph must be 1 connected component");
    SKYLIVE_CHECK(w.terrains().size() >= 250, "Expected >= 250 SmartTerrains");

    size_t ports = 0;
    for (const auto& t : w.terrains()) {
        if (t.is_entry_port) ++ports;
        SKYLIVE_CHECK(has_utf8_cyrillic(t.name_ru), "Terrain name_ru missing Cyrillic: " + t.id);
    }
    SKYLIVE_CHECK(ports == 8, "Expected exactly 8 EntryPorts");
    SKYLIVE_CHECK(w.npcs().size() >= 1000, "Expected >= 1000 living named NPCs");

    size_t count_3dnpc = 0;
    size_t count_drivers = 0;
    for (const auto& n : w.npcs()) {
        if (n.form_key.rfind("3dnpc.esp:", 0) == 0) ++count_3dnpc;
        if (n.role == skylive::NpcRole::CarriageDriver) ++count_drivers;
        SKYLIVE_CHECK(has_utf8_cyrillic(n.name_ru), "NPC missing Cyrillic name_ru: " + n.form_key);
        SKYLIVE_CHECK(is_ascii_only(n.form_key), "NPC form_key must be ASCII Latin");
        SKYLIVE_CHECK(is_ascii_only(n.editor_id), "NPC editor_id must be ASCII Latin");
        SKYLIVE_CHECK(n.level >= 1 && n.level <= 65, "NPC level out of sane bounds [1..65]");
        if (n.role == skylive::NpcRole::Bandit) {
            SKYLIVE_CHECK(n.level >= 5 && n.level <= 15, "Named bandit level must be 5..15");
        } else if (n.role == skylive::NpcRole::Guard || n.role == skylive::NpcRole::GuardCaptain) {
            SKYLIVE_CHECK(n.level >= 15 && n.level <= 30, "Named guard level must be 15..30");
        }
    }
    SKYLIVE_CHECK(count_3dnpc >= 200, "Expected >= 200 3DNPC.esp actors included");
    SKYLIVE_CHECK(count_drivers >= 10, "Expected >= 10 CarriageDriver/Ferryman NPCs");
    const auto* bjorlam = w.find_npc_by_edid_or_name("CarriageDriverWhiterun");
    SKYLIVE_CHECK(bjorlam && bjorlam->role == skylive::NpcRole::CarriageDriver, "Bjorlam must be CarriageDriver");
    std::cout << "[PASS] Test 1: Extracted data integrity (" << w.terrains().size()
              << " SmartTerrains, " << w.npcs().size() << " NPCs, drivers=" << count_drivers << ")\n";
}

void test_2_road_pathfinding_and_movement(const std::string& data_dir, const std::string& config_dir) {
    skylive::SkyLiveWorld w;
    w.load_from_files(data_dir, config_dir, 42ULL);

    int32_t sol_idx = w.find_terrain_index("SolitudeLocation");
    int32_t rif_idx = w.find_terrain_index("RiftenLocation");
    int32_t whi_idx = w.find_terrain_index("WhiterunLocation");
    int32_t rr_idx = w.find_terrain_index("DLC2RavenRockLocation");
    SKYLIVE_CHECK(sol_idx >= 0 && rif_idx >= 0 && whi_idx >= 0 && rr_idx >= 0, "Major hubs missing");

    const auto& p1 = w.road_graph().find_path(
        w.terrains()[sol_idx].anchor_road_idx,
        w.terrains()[rif_idx].anchor_road_idx
    );
    SKYLIVE_CHECK(p1.size() >= 5, "Expected multi-hop road path Solitude -> Riften");

    const auto& p2 = w.road_graph().find_path(
        w.terrains()[whi_idx].anchor_road_idx,
        w.terrains()[rr_idx].anchor_road_idx
    );
    SKYLIVE_CHECK(p2.size() >= 4, "Expected cross-sea path Whiterun -> Raven Rock via Windhelm ferry");

    // Dispatch a test party from Whiterun to Raven Rock and confirm continuous coordinate updates & arrival
    int32_t citizens_fac = w.factions().find_index("Citizens");
    uint32_t sq_id = w.spawn_squad("Тестовый отряд", static_cast<uint16_t>(citizens_fac),
                                   skylive::SquadType::NamedParty, static_cast<uint32_t>(whi_idx), {}, 3, 2, 10);
    SKYLIVE_CHECK(w.dispatch_squad_to_terrain(sq_id, static_cast<uint32_t>(rr_idx), skylive::SquadState::Traveling),
                  "Dispatch failed");

    w.step_tick();
    const auto* mid = w.find_squad(sq_id);
    SKYLIVE_CHECK(mid && !mid->at_terrain, "Squad should leave origin along road");
    bool arrived_raven_rock = false;
    for (int d = 0; d < 15 && !arrived_raven_rock; ++d) {
        w.step_days(1);
        const auto* arr = w.find_squad(sq_id);
        if (arr && arr->at_terrain && arr->current_terrain_idx == static_cast<uint32_t>(rr_idx)) {
            arrived_raven_rock = true;
        }
    }
    SKYLIVE_CHECK(arrived_raven_rock, "Squad should arrive at Raven Rock across sea ferry");
    std::cout << "[PASS] Test 2: Road A* pathfinding & continuous movement (Solitude->Riften & Whiterun->Solstheim)\n";
}

void test_3_offline_combat_and_blood_feud(const std::string& data_dir, const std::string& config_dir) {
    skylive::SkyLiveWorld w;
    w.load_from_files(data_dir, config_dir, 42ULL);

    skylive::SimConfig cfg = w.config();
    cfg.named_lethality_chance = 1.0;  // Deterministic lethal check for unit test verification

    std::vector<skylive::NpcRecord> npcs(3);
    // Victim (#1) + friend (#2) vs Killer (#3)
    npcs[0].uid = 1; npcs[0].name_ru = "Жертва"; npcs[0].alive = true; npcs[0].level = 2; npcs[0].max_hp = 40; npcs[0].hp = 40; npcs[0].gear_tier = 1; npcs[0].gold = 60;
    npcs[0].archetype = skylive::CombatArchetype::Warrior; npcs[0].bravery = 0.99;
    npcs[0].relationships.push_back({2, skylive::RelationshipKind::Friend, 80});

    npcs[1].uid = 2; npcs[1].name_ru = "Мститель"; npcs[1].alive = true; npcs[1].level = 10; npcs[1].max_hp = 180; npcs[1].hp = 180;
    npcs[1].role = skylive::NpcRole::Mercenary; npcs[1].archetype = skylive::CombatArchetype::Warrior;

    npcs[2].uid = 3; npcs[2].name_ru = "Налётчик Убийца"; npcs[2].alive = true; npcs[2].level = 28; npcs[2].max_hp = 450; npcs[2].hp = 450; npcs[2].gear_tier = 4; npcs[2].gold = 200;
    npcs[2].archetype = skylive::CombatArchetype::Warrior; npcs[2].bravery = 0.95;

    skylive::Squad att;
    att.id = 10; att.name_ru = "Отряд Убийцы"; att.type = skylive::SquadType::BanditRaiders;
    att.member_npc_uids = {3}; att.generic_troop_count = 3; att.generic_troop_tier = 3; att.generic_troop_level = 15;

    skylive::Squad def;
    def.id = 11; def.name_ru = "Одиночка"; def.type = skylive::SquadType::NamedParty;
    def.member_npc_uids = {1};

    skylive::DeterministicRng rng(99ULL);
    auto out = skylive::OfflineCombatResolver::resolve(att, def, nullptr, npcs, cfg, rng, 100);
    SKYLIVE_CHECK(out.occurred, "Combat must occur");
    SKYLIVE_CHECK(out.winner_squad_id == att.id, "Stronger squad must win");
    SKYLIVE_CHECK(!npcs[0].alive && npcs[0].death_info.is_dead, "Named victim must die permanently (zero Essential)");
    SKYLIVE_CHECK(out.looted_gold > 0, "Victors must loot gold");
    SKYLIVE_CHECK(!out.new_blood_feuds.empty(), "Friend of slain victim must gain BloodFeud");
    std::cout << "[PASS] Test 3: OfflineCombat, permanent named death, loot & BloodFeud\n";
}

void test_4_world_tasks_and_debt(const std::string& data_dir, const std::string& config_dir) {
    // Unit-check XP leveling cap at 65
    skylive::NpcRecord dummy;
    dummy.uid = 1; dummy.alive = true; dummy.level = 1;
    for (int i = 0; i < 60; ++i) dummy.gain_xp(600U, 65U, static_cast<uint64_t>(i));
    SKYLIVE_CHECK(dummy.level <= 65, "XP level must never exceed max_npc_level=65");
    SKYLIVE_CHECK(dummy.level >= 15, "XP gain must raise NPC levels");

    skylive::SkyLiveWorld w;
    w.load_from_files(data_dir, config_dir, 100ULL);
    w.step_days(35);

    auto st = w.compute_stats();
    SKYLIVE_CHECK(st.completed_tasks >= 2, "Expected autonomous squads to claim and complete WorldTasks within 35 days");

    size_t xp_earners = 0;
    for (const auto& n : w.npcs()) {
        if (n.completed_contracts > 0 && (n.xp > 0 || n.level > 1)) ++xp_earners;
    }
    SKYLIVE_CHECK(xp_earners > 0, "Contract completers must gain XP/levels");

    // Check player task claiming API
    auto open = w.task_board().list_open_tasks(-1);
    if (!open.empty()) {
        uint32_t tid = open[0]->id;
        SKYLIVE_CHECK(w.task_board_mut().claim_task_for_player(tid), "Player claim failed");
    }
    std::cout << "[PASS] Test 4: WorldTasks autonomous bidding/completion & XP (" << st.completed_tasks << " completed in 35d)\n";
}

void test_5_migration_homeostasis(const std::string& data_dir, const std::string& config_dir) {
    skylive::SkyLiveWorld w;
    w.load_from_files(data_dir, config_dir, 777ULL);

    // Verify MigrationManager spawns migrants strictly at level 1..3
    {
        auto mgr = w.migration();
        mgr.notify_named_death();
        mgr.notify_named_death();
        mgr.notify_named_death();
        std::vector<uint32_t> ports;
        for (const auto& t : w.terrains()) if (t.is_entry_port) ports.push_back(t.index);
        auto plans = mgr.plan_monthly_wave(w.terrains(), ports, w.config(), w.rng());
        for (const auto& pl : plans) {
            SKYLIVE_CHECK(pl.level >= 1 && pl.level <= 3, "Newly arrived migrants must be level 1..3");
        }
    }

    // Run 75 days (crosses at least 2 monthly boundary migrations)
    w.step_days(75);
    auto st = w.compute_stats();
    SKYLIVE_CHECK(w.migration().slots().size() == 300, "Fixed migrant pool must remain 300 slots");
    SKYLIVE_CHECK(w.migration().occupied_slot_count() <= 300, "Occupied slots cannot exceed 300");

    // Verify all spawned migrants have Cyrillic name_ru, Latin editor_id, generation >= 1, and check carriage drivers
    bool any_carriage_activity = false;
    for (const auto& n : w.npcs()) {
        if (n.is_migrant) {
            SKYLIVE_CHECK(has_utf8_cyrillic(n.name_ru), "Migrant name_ru must be Cyrillic");
            SKYLIVE_CHECK(is_ascii_only(n.editor_id), "Migrant editor_id must be Latin");
            SKYLIVE_CHECK(n.migrant_generation >= 1, "Migrant generation must be >= 1");
            for (const auto& le : n.life_events) {
                if (le.text_ru.find("повозку") != std::string::npos) any_carriage_activity = true;
            }
        }
        if (n.role == skylive::NpcRole::CarriageDriver && n.alive) {
            SKYLIVE_CHECK(n.gold < 600, "Carriage drivers must spend money & live their life instead of infinite hoarding");
            if (!n.life_events.empty() || n.xp > 0) any_carriage_activity = true;
        }
    }
    SKYLIVE_CHECK(any_carriage_activity, "Carriage drivers should actively transport passengers & live their life");
    std::cout << "[PASS] Test 5: Monthly migration (lvl 1..3) & Carriage activity (arrived=" << st.total_migrants_arrived
              << ", occupied_slots=" << w.migration().occupied_slot_count() << "/300)\n";
}

void test_6_binary_serialization_determinism(const std::string& data_dir, const std::string& config_dir) {
    skylive::SkyLiveWorld w1;
    w1.load_from_files(data_dir, config_dir, 555ULL);
    w1.step_days(60);

    auto bytes = skylive::BinarySerializer::serialize_to_bytes(w1);
    SKYLIVE_CHECK(bytes.size() > 1024, "Serialized SKLV bytes unexpected small size");

    skylive::SkyLiveWorld w2;
    skylive::BinarySerializer::deserialize_from_bytes(w2, bytes);

    w1.step_days(60);
    w2.step_days(60);

    auto s1 = w1.compute_stats();
    auto s2 = w2.compute_stats();
    SKYLIVE_CHECK(w1.current_tick() == w2.current_tick(), "Tick mismatch after SKLV reload");
    SKYLIVE_CHECK(s1.final_living_named == s2.final_living_named, "Living NPC count mismatch");
    SKYLIVE_CHECK(s1.baseline_deaths == s2.baseline_deaths, "Baseline deaths mismatch");
    SKYLIVE_CHECK(s1.completed_tasks == s2.completed_tasks, "Completed tasks mismatch");
    SKYLIVE_CHECK(s1.battles_fought == s2.battles_fought, "Battles fought mismatch");
    SKYLIVE_CHECK(w1.rng().state() == w2.rng().state(), "RNG state diverged after SKLV reload");
    std::cout << "[PASS] Test 6: Binary SKLV save/load bit-exact determinism (bytes=" << bytes.size() << ")\n";
}

void test_7_online_offline_radius_toggle(const std::string& data_dir, const std::string& config_dir) {
    skylive::SkyLiveWorld w;
    w.load_from_files(data_dir, config_dir, 42ULL);

    int32_t whi_idx = w.find_terrain_index("WhiterunLocation");
    int32_t rif_idx = w.find_terrain_index("RiftenLocation");
    SKYLIVE_CHECK(whi_idx >= 0 && rif_idx >= 0, "Missing Whiterun/Riften");

    const auto& whi = w.terrains()[static_cast<size_t>(whi_idx)];
    w.set_player_focus(whi.x, whi.y, 12000.0);
    auto evs = w.consume_materialize_events();
    SKYLIVE_CHECK(!evs.empty(), "Expected MaterializeSquadEvents when player focuses on Whiterun");
    SKYLIVE_CHECK(w.terrains()[static_cast<size_t>(whi_idx)].sim_mode == skylive::SimMode::Online,
                  "Whiterun must switch to Online");
    SKYLIVE_CHECK(w.terrains()[static_cast<size_t>(rif_idx)].sim_mode == skylive::SimMode::Offline,
                  "Riften must remain Offline");
    std::cout << "[PASS] Test 7: Online/Offline player radius transition (" << evs.size() << " squads materialized)\n";
}

void test_8_two_year_worldgen_balance_and_perf(const std::string& data_dir, const std::string& config_dir) {
    skylive::SkyLiveWorld w;
    w.load_from_files(data_dir, config_dir, 2026ULL);

    auto t0 = std::chrono::steady_clock::now();
    w.run_worldgen(2, 2026ULL);
    auto t1 = std::chrono::steady_clock::now();
    double elapsed_s = std::chrono::duration<double>(t1 - t0).count();

    auto st = w.compute_stats();
    double mortality_pct = 100.0 * static_cast<double>(st.baseline_deaths) / static_cast<double>(st.initial_living_named);
    double pop_diff_pct = 100.0 * std::abs(static_cast<double>(st.final_living_named) - static_cast<double>(st.initial_living_named)) /
                          static_cast<double>(st.initial_living_named);

    std::cout << std::format("  [2Y Telemetry] elapsed={:.3f}s | init={} | final={} (diff={:.1f}%) | base_deaths={} ({:.1f}%) | migrants={} | tasks={} | battles={} | dragons={} | rumors={}\n",
                             elapsed_s, st.initial_living_named, st.final_living_named, pop_diff_pct,
                             st.baseline_deaths, mortality_pct, st.total_migrants_arrived,
                             st.completed_tasks, st.battles_fought, st.dragon_raids, st.active_rumors);

    for (const auto& s : w.squads()) {
        if (s.type == skylive::SquadType::Dragon) {
            SKYLIVE_CHECK(s.generic_troop_level == 65, "Dragons must be max level 65");
        }
    }
    for (const auto& n : w.npcs()) {
        if (n.role == skylive::NpcRole::CarriageDriver && n.alive) {
            SKYLIVE_CHECK(n.gold < 600, "Carriage driver gold must circulate instead of hoarding");
        }
        SKYLIVE_CHECK(n.level <= 65, "No NPC may exceed level 65");
    }

    SKYLIVE_CHECK(elapsed_s < 3.0, "2-year simulation must run under 3.0s");
    SKYLIVE_CHECK(st.dragon_raids >= 4 && st.dragon_raids <= 16, "Dragon raids must be seasonal (~1/season)");
    SKYLIVE_CHECK(mortality_pct >= 5.0 && mortality_pct <= 35.0, "2-year baseline mortality must be in [5%, 35%]");
    SKYLIVE_CHECK(pop_diff_pct <= 8.0, "Post-migration living named population must stay within +-8% of baseline");
    SKYLIVE_CHECK(st.completed_tasks >= 50, "Expected >= 50 completed WorldTasks in 2 years");
    SKYLIVE_CHECK(st.active_rumors > 0, "Expected active tavern rumors");
    std::cout << "[PASS] Test 8: Full 2-year World-Gen performance & balance invariants\n";
}

void test_9_closed_economy_invariants(const std::string& data_dir, const std::string& config_dir) {
    skylive::SkyLiveWorld w;
    w.load_from_files(data_dir, config_dir, 2026ULL);

    int64_t init_npc_gold = 0;
    for (const auto& n : w.npcs()) {
        if (n.alive) init_npc_gold += n.gold;
    }

    w.run_worldgen(2, 2026ULL);
    auto st = w.compute_stats();
    SKYLIVE_CHECK(st.completed_tasks >= 150, "Expected >= 150 completed treasury-funded contracts in 2 years");

    int64_t end_npc_gold = 0;
    int32_t max_npc_gold = 0;

    int64_t merc_sum = 0, smith_sum = 0, merch_sum = 0, inn_sum = 0, guard_sum = 0, drv_sum = 0;
    size_t merc_cnt = 0, smith_cnt = 0, merch_cnt = 0, inn_cnt = 0, guard_cnt = 0, drv_cnt = 0, drv_solvent = 0;

    for (const auto& n : w.npcs()) {
        if (!n.alive) continue;
        end_npc_gold += n.gold;
        max_npc_gold = std::max(max_npc_gold, n.gold);
        switch (n.role) {
            case skylive::NpcRole::Mercenary:
                merc_sum += n.gold;
                ++merc_cnt;
                break;
            case skylive::NpcRole::Blacksmith:
                smith_sum += n.gold;
                ++smith_cnt;
                break;
            case skylive::NpcRole::Merchant:
                merch_sum += n.gold;
                ++merch_cnt;
                break;
            case skylive::NpcRole::Innkeeper:
                inn_sum += n.gold;
                ++inn_cnt;
                break;
            case skylive::NpcRole::Guard:
                guard_sum += n.gold;
                ++guard_cnt;
                break;
            case skylive::NpcRole::CarriageDriver:
                drv_sum += n.gold;
                ++drv_cnt;
                if (n.gold > 10) ++drv_solvent;
                SKYLIVE_CHECK(n.gold < 600, "Carriage driver gold must stay below 600");
                break;
            default:
                break;
        }
    }

    const double drv_avg = drv_cnt ? static_cast<double>(drv_sum) / static_cast<double>(drv_cnt) : 0.0;
    const double smith_avg = smith_cnt ? static_cast<double>(smith_sum) / static_cast<double>(smith_cnt) : 0.0;
    const double merch_avg = merch_cnt ? static_cast<double>(merch_sum) / static_cast<double>(merch_cnt) : 0.0;
    const double inn_avg = inn_cnt ? static_cast<double>(inn_sum) / static_cast<double>(inn_cnt) : 0.0;
    const double guard_avg = guard_cnt ? static_cast<double>(guard_sum) / static_cast<double>(guard_cnt) : 0.0;
    const double merc_avg = merc_cnt ? static_cast<double>(merc_sum) / static_cast<double>(merc_cnt) : 0.0;

    std::set<int32_t> city_treasuries;
    for (const auto& t : w.terrains()) {
        SKYLIVE_CHECK(t.treasury_gold >= 0, "Terrain treasury must remain non-negative");
        if (t.type == skylive::TerrainType::City) {
            SKYLIVE_CHECK(t.treasury_gold < 50000, "City treasury must not saturate at 50000 cap");
            city_treasuries.insert(t.treasury_gold);
        }
    }

    std::cout << std::format(
        "  [Economy Telemetry] npc_gold {} -> {} ({:.2f}x) | max_npc={} | avg(merc={:.1f}, smith={:.1f}, merch={:.1f}, inn={:.1f}, guard={:.1f}, drv={:.1f}, drv_ok={}/{}) | city_distinct={}\n",
        init_npc_gold, end_npc_gold,
        init_npc_gold > 0 ? static_cast<double>(end_npc_gold) / static_cast<double>(init_npc_gold) : 0.0,
        max_npc_gold, merc_avg, smith_avg, merch_avg, inn_avg, guard_avg, drv_avg,
        drv_solvent, drv_cnt, city_treasuries.size()
    );

    SKYLIVE_CHECK(drv_cnt > 0 && drv_avg >= 25.0 && drv_avg <= 350.0, "CarriageDriver avg gold must be in [25, 350]");
    SKYLIVE_CHECK(drv_solvent * 10 >= drv_cnt * 8, "At least 80% of CarriageDrivers must have gold > 10");
    SKYLIVE_CHECK(smith_avg >= 60.0, "Blacksmith avg gold must be >= 60");
    SKYLIVE_CHECK(merch_avg >= 60.0, "Merchant avg gold must be >= 60");
    SKYLIVE_CHECK(inn_avg >= 50.0, "Innkeeper avg gold must be >= 50");
    SKYLIVE_CHECK(guard_avg >= 40.0, "Guard avg gold must be >= 40");
    SKYLIVE_CHECK(max_npc_gold < 6000, "Max single NPC gold must remain < 6000");
    SKYLIVE_CHECK(merc_avg < 1500.0, "Mercenary avg gold must remain < 1500");
    SKYLIVE_CHECK(city_treasuries.size() >= 5, "Hold capitals must diverge into >= 5 distinct treasury balances");
    SKYLIVE_CHECK(static_cast<double>(end_npc_gold) >= 0.65 * static_cast<double>(init_npc_gold) &&
                  static_cast<double>(end_npc_gold) <= 1.55 * static_cast<double>(init_npc_gold),
                  "Total living NPC gold must remain within [0.65x, 1.55x] of initial");

    // Verify Item 4 kept untouched
    const auto* titus = w.find_npc_by_edid_or_name("TitusMedeII");
    const auto* astrid = w.find_npc_by_edid_or_name("Astrid");
    SKYLIVE_CHECK(titus && titus->role == skylive::NpcRole::Mercenary, "TitusMedeII must stay untouched");
    SKYLIVE_CHECK(astrid && astrid->role == skylive::NpcRole::Mercenary, "Astrid must stay untouched");

    std::cout << "[PASS] Test 9: Closed-loop economy invariants (solvency, anti-inflation, treasuries)\n";
}

void test_10_adventurer_expeditions_and_dungeon_respawn(const std::string& data_dir, const std::string& config_dir) {
    skylive::SkyLiveWorld w;
    w.load_from_files(data_dir, config_dir, 2026ULL);
    w.run_worldgen(2, 2026ULL);

    auto st = w.compute_stats();

    size_t living_adv_explorers = 0;
    for (const auto& n : w.npcs()) {
        if (n.alive && n.role == skylive::NpcRole::Adventurer && n.expeditions_completed > 0) {
            ++living_adv_explorers;
        }
    }

    size_t total_bandit_camps = 0, active_bandit_camps = 0;
    size_t total_nordic_ruins = 0, active_nordic_ruins = 0;
    std::vector<std::string> dwarven_names;
    bool dwarven_visited = false;

    for (const auto& t : w.terrains()) {
        if (skylive::is_hostile_terrain_type(t.type) && t.cleared) {
            SKYLIVE_CHECK(t.respawn_ready_tick > 0, "Cleared hostile terrain must schedule respawn_ready_tick: " + t.id);
        }
        if (t.type == skylive::TerrainType::BanditCamp) {
            ++total_bandit_camps;
            if (!t.cleared) ++active_bandit_camps;
        } else if (t.type == skylive::TerrainType::NordicRuin) {
            ++total_nordic_ruins;
            if (!t.cleared) ++active_nordic_ruins;
        } else if (t.type == skylive::TerrainType::DwarvenRuin) {
            dwarven_names.push_back(t.name_ru);
            if (t.cleared) dwarven_visited = true;
        }
    }

    if (!dwarven_visited) {
        for (const auto& ce : w.chronicle().entries()) {
            for (const auto& dn : dwarven_names) {
                if (ce.summary_ru.find(dn) != std::string::npos) {
                    dwarven_visited = true;
                    break;
                }
            }
            if (dwarven_visited) break;
        }
    }
    if (!dwarven_visited) {
        for (const auto& n : w.npcs()) {
            for (const auto& le : n.life_events) {
                for (const auto& dn : dwarven_names) {
                    if (le.text_ru.find(dn) != std::string::npos) {
                        dwarven_visited = true;
                        break;
                    }
                }
                if (dwarven_visited) break;
            }
            if (dwarven_visited) break;
        }
    }

    std::cout << std::format(
        "  [Expedition Telemetry] expeditions={} | adv_explorers={} | active_bandits={}/{} | active_nordic={}/{} | dwarven_visited={}\n",
        st.expeditions_completed, living_adv_explorers,
        active_bandit_camps, total_bandit_camps,
        active_nordic_ruins, total_nordic_ruins,
        dwarven_visited ? "yes" : "no"
    );

    SKYLIVE_CHECK(st.expeditions_completed >= 80, "Expected >= 80 autonomous adventurer expeditions in 2 years");
    SKYLIVE_CHECK(living_adv_explorers >= 15, "Expected >= 15 living adventurers with completed expeditions");
    SKYLIVE_CHECK(active_bandit_camps * 10 >= total_bandit_camps * 4, "At least 40% of BanditCamps must remain active / respawning");
    SKYLIVE_CHECK(active_nordic_ruins * 10 >= total_nordic_ruins * 4, "At least 40% of NordicRuins must remain active / respawning");
    SKYLIVE_CHECK(dwarven_visited, "At least one DwarvenRuin must be visited/delved within 2 years");

    std::cout << "[PASS] Test 10: Adventurer dungeon expeditions, DwarvenRuins & respawn integrity\n";
}

void test_11_ten_year_longevity_invariants(const std::string& data_dir, const std::string& config_dir) {
    skylive::SkyLiveWorld w;
    w.load_from_files(data_dir, config_dir, 2026ULL);

    int64_t init_npc_gold = 0;
    for (const auto& n : w.npcs()) {
        if (n.alive) init_npc_gold += n.gold;
    }

    auto t0 = std::chrono::steady_clock::now();
    w.run_worldgen(10, 2026ULL);
    auto t1 = std::chrono::steady_clock::now();
    double elapsed_s = std::chrono::duration<double>(t1 - t0).count();

    auto st = w.compute_stats();
    double pop_diff_pct = 100.0 * std::abs(static_cast<double>(st.final_living_named) - static_cast<double>(st.initial_living_named)) /
                          static_cast<double>(st.initial_living_named);

    size_t living_adv = 0, living_merc = 0;
    uint32_t max_mig_gen = 0;
    int64_t end_npc_gold = 0;
    for (const auto& n : w.npcs()) {
        if (n.is_migrant) max_mig_gen = std::max(max_mig_gen, n.migrant_generation);
        if (!n.alive) continue;
        end_npc_gold += n.gold;
        if (n.role == skylive::NpcRole::Adventurer) ++living_adv;
        else if (n.role == skylive::NpcRole::Mercenary) ++living_merc;
    }

    std::cout << std::format(
        "  [10Y Telemetry] elapsed={:.3f}s | init={} | final={} (diff={:.1f}%) | base_deaths={} | migrants={} | max_gen={} | adv={} | merc={} | gold={:.2f}x | dragons={}\n",
        elapsed_s, st.initial_living_named, st.final_living_named, pop_diff_pct,
        st.baseline_deaths, st.total_migrants_arrived, max_mig_gen, living_adv, living_merc,
        init_npc_gold > 0 ? static_cast<double>(end_npc_gold) / static_cast<double>(init_npc_gold) : 0.0,
        st.dragon_raids
    );

    SKYLIVE_CHECK(elapsed_s < 8.0, "10-year simulation must run under 8.0s");
    SKYLIVE_CHECK(pop_diff_pct <= 5.0, "10-year population homeostasis must stay within +-5%");
    SKYLIVE_CHECK(living_adv >= 15, "At least 15 Adventurers must remain active after 10 years");
    SKYLIVE_CHECK(living_merc >= 25, "At least 25 Mercenaries must remain active after 10 years");
    SKYLIVE_CHECK(max_mig_gen >= 2, "Recycled migrant slots must reach generation >= 2 over 10 years");
    SKYLIVE_CHECK(w.migration().occupied_slot_count() <= 300, "Occupied migrant pool cannot exceed 300");
    SKYLIVE_CHECK(static_cast<double>(end_npc_gold) >= 0.65 * static_cast<double>(init_npc_gold) &&
                  static_cast<double>(end_npc_gold) <= 1.55 * static_cast<double>(init_npc_gold),
                  "10-year total living NPC gold must remain in [0.65x, 1.55x]");
    SKYLIVE_CHECK(st.dragon_raids >= 32 && st.dragon_raids <= 48, "10-year seasonal dragon raids must stay in [32, 48]");

    std::cout << "[PASS] Test 11: 10-year world longevity, guild replenishment & multi-gen homeostasis\n";
}

}  // namespace

int main(int argc, char** argv) {
    std::string data_dir = "src/skylive/data";
    std::string config_dir = "src/skylive/configs";
    for (int i = 1; i + 1 < argc; ++i) {
        if (std::string_view(argv[i]) == "--data-dir") data_dir = argv[i + 1];
        else if (std::string_view(argv[i]) == "--config-dir") config_dir = argv[i + 1];
    }

    try {
        test_1_extracted_data_integrity(data_dir, config_dir);
        test_2_road_pathfinding_and_movement(data_dir, config_dir);
        test_3_offline_combat_and_blood_feud(data_dir, config_dir);
        test_4_world_tasks_and_debt(data_dir, config_dir);
        test_5_migration_homeostasis(data_dir, config_dir);
        test_6_binary_serialization_determinism(data_dir, config_dir);
        test_7_online_offline_radius_toggle(data_dir, config_dir);
        test_8_two_year_worldgen_balance_and_perf(data_dir, config_dir);
        test_9_closed_economy_invariants(data_dir, config_dir);
        test_10_adventurer_expeditions_and_dungeon_respawn(data_dir, config_dir);
        test_11_ten_year_longevity_invariants(data_dir, config_dir);
        std::cout << "\nALL 11 SKYLIVE TEST SUITES PASSED!\n";
        return 0;
    } catch (const std::exception& ex) {
        std::cerr << "\n[FAIL] " << ex.what() << "\n";
        return 1;
    }
}
