#pragma once

#include "skylive/npc.hpp"
#include "skylive/rng.hpp"
#include "skylive/smart_terrain.hpp"
#include "skylive/types.hpp"

#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

namespace skylive {

struct MigrantSlotTemplate {
    uint32_t slot_id = 0;  // 0..299
    std::string form_key;  // skylive_sandbox.esp:000801..
    std::string editor_id; // SkyLive_Migrant_0001..
    std::string race;
    char gender = 'M';
    uint32_t generation = 0;
    bool occupied = false;
    uint32_t active_npc_uid = 0;
};

struct PortOriginConfig {
    std::string port_terrain_id;
    std::string origin_ru;
    std::vector<std::pair<std::string, int32_t>> race_weights;
};

struct RaceNamePool {
    std::vector<std::string> male;
    std::vector<std::string> female;
    std::vector<std::string> surnames;
};

struct MigrantSpawnPlan {
    uint32_t slot_id = 0;
    uint32_t generation = 0;
    std::string form_key;
    std::string editor_id;
    std::string name_ru;
    std::string race;
    char gender = 'M';
    std::string origin_province_ru;
    std::string arrival_reason_ru;
    uint32_t entry_port_idx = 0;
    uint32_t dest_terrain_idx = 0;
    NpcRole target_role = NpcRole::Citizen;
    CombatArchetype archetype = CombatArchetype::Civilian;
    int32_t start_gold = 35;
    uint16_t level = 3;
};

struct MonthlyMigrationRecord {
    uint32_t year = 201;
    uint32_t month = 8;
    uint32_t deaths_in_month = 0;
    uint32_t arrivals_count = 0;
    uint32_t living_named_after = 0;
};

class MigrationManager {
public:
    friend class BinarySerializer;
    void load_names_yaml(const std::string& yaml_path, uint32_t pool_size);
    void init_slots(uint32_t pool_size);

    void notify_named_death() { ++monthly_named_deaths_; }
    uint32_t monthly_named_deaths() const { return monthly_named_deaths_; }
    void reset_monthly_deaths() { monthly_named_deaths_ = 0; }
    void consume_monthly_deaths(uint32_t arrived) {
        monthly_named_deaths_ = (monthly_named_deaths_ > arrived) ? (monthly_named_deaths_ - arrived) : 0U;
    }

    void release_slot(uint32_t slot_id);
    uint32_t free_slot_count() const;
    uint32_t occupied_slot_count() const;

    std::vector<MigrantSpawnPlan> plan_monthly_wave(
        const std::vector<SmartTerrain>& terrains,
        const std::vector<uint32_t>& entry_port_indices,
        const SimConfig& cfg,
        DeterministicRng& rng
    );

    void record_wave(uint32_t year, uint32_t month, uint32_t deaths, uint32_t arrived, uint32_t living_after);

    const std::vector<MigrantSlotTemplate>& slots() const { return slots_; }
    std::vector<MigrantSlotTemplate>& slots_mut() { return slots_; }
    const std::vector<MonthlyMigrationRecord>& history() const { return history_; }
    void set_state(std::vector<MigrantSlotTemplate> slots, uint32_t monthly_deaths, std::vector<MonthlyMigrationRecord> hist) {
        slots_ = std::move(slots);
        monthly_named_deaths_ = monthly_deaths;
        history_ = std::move(hist);
    }

private:
    std::vector<MigrantSlotTemplate> slots_;
    uint32_t monthly_named_deaths_ = 0;
    std::vector<MonthlyMigrationRecord> history_;

    std::vector<std::string> arrival_reasons_;
    std::unordered_map<std::string, PortOriginConfig> port_origins_;
    std::unordered_map<std::string, RaceNamePool> race_names_;

    std::string generate_ru_name(const std::string& race, char gender, DeterministicRng& rng) const;
};

}  // namespace skylive
