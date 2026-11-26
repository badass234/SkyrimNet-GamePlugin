#pragma once

#include "skylive/types.hpp"

#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

namespace skylive {

struct RoleSlot {
    NpcRole role = NpcRole::Citizen;
    uint32_t capacity = 0;
    std::vector<uint32_t> holder_uids;

    uint32_t vacant_count() const {
        return holder_uids.size() >= capacity ? 0U : (capacity - static_cast<uint32_t>(holder_uids.size()));
    }
};

struct TerrainRumor {
    uint32_t event_id = 0;
    std::string summary_ru;
    uint8_t importance = 1;
    uint32_t origin_terrain_idx = 0;
    uint64_t created_tick = 0;
    uint64_t expires_tick = 0;
};

struct TerrainProfile {
    int32_t daily_food = 2;
    int32_t daily_goods = 2;
    int32_t daily_tax_gold = 10;
    uint32_t garrison_cap = 4;
    uint8_t garrison_tier = 2;
    double defense_bonus = 0.15;
    std::vector<std::pair<NpcRole, uint32_t>> default_slots;
};

struct SmartTerrain {
    uint32_t index = 0;
    std::string id;
    std::string form_key;
    std::string name_ru;
    std::string name_en;
    TerrainType type = TerrainType::Landmark;
    double x = 0.0;
    double y = 0.0;
    uint32_t anchor_road_idx = 0;
    double access_distance = 0.0;
    bool is_solstheim = false;
    bool is_entry_port = false;

    uint16_t hold_faction_idx = 0;
    uint16_t owner_faction_idx = 0;
    uint16_t original_owner_faction_idx = 0;

    int32_t prosperity = 60;
    int32_t food_stock = 100;
    int32_t goods_stock = 50;
    int32_t treasury_gold = 400;
    double threat_level = 0.1;

    uint32_t garrison_squad_id = 0;
    uint32_t garrison_cap = 4;
    uint8_t garrison_tier = 2;
    double defense_bonus = 0.15;
    uint64_t respawn_ready_tick = 0;
    bool cleared = false;

    SimMode sim_mode = SimMode::Offline;
    std::vector<std::string> sub_locations;
    std::vector<RoleSlot> role_slots;
    std::vector<TerrainRumor> local_rumors;

    uint32_t total_vacancies() const;
    bool has_vacant_slot(NpcRole role) const;
    void add_rumor(const TerrainRumor& rumor, uint32_t max_rumors);
    void prune_expired_rumors(uint64_t current_tick);
};

class TerrainProfileCatalog {
public:
    friend class BinarySerializer;
    void load_from_yaml(const std::string& path);
    const TerrainProfile& get(TerrainType type) const;

private:
    std::unordered_map<TerrainType, TerrainProfile> profiles_;
    TerrainProfile fallback_{};
};

}  // namespace skylive
