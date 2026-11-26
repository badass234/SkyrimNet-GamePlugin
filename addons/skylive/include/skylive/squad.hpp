#pragma once

#include "skylive/types.hpp"

#include <cstdint>
#include <string>
#include <vector>

namespace skylive {

struct Squad {
    uint32_t id = 0;
    std::string name_ru;
    uint16_t faction_idx = 0;
    SquadType type = SquadType::NamedParty;
    SquadState state = SquadState::Idle;

    std::vector<uint32_t> member_npc_uids;
    std::vector<uint32_t> passenger_npc_uids;
    uint32_t generic_troop_count = 0;
    uint8_t generic_troop_tier = 1;
    uint16_t generic_troop_level = 6;
    double generic_hp = 0.0;
    double generic_max_hp = 0.0;

    uint32_t home_terrain_idx = 0;
    uint32_t current_terrain_idx = 0;
    uint32_t target_terrain_idx = 0;
    bool at_terrain = true;

    std::vector<uint32_t> road_path;
    uint32_t path_idx = 0;
    double segment_progress = 0.0;
    double pos_x = 0.0;
    double pos_y = 0.0;

    uint32_t active_task_id = 0;
    int32_t loot_gold = 0;
    int32_t loot_goods = 0;
    uint64_t rest_until_tick = 0;
    bool is_player_escort = false;

    SimMode sim_mode = SimMode::Offline;

    bool is_dragon() const { return type == SquadType::Dragon; }
    bool is_combatant() const { return type != SquadType::MigrantGroup; }
    bool is_empty() const { return member_npc_uids.empty() && generic_troop_count == 0; }
};

struct MaterializeSquadEvent {
    uint32_t squad_id = 0;
    SimMode new_mode = SimMode::Online;
    double pos_x = 0.0;
    double pos_y = 0.0;
};

struct MigrantReincarnationEvent {
    uint32_t slot_id = 0;
    uint32_t generation = 0;
    std::string form_key;
    uint32_t new_uid = 0;
    std::string new_name_ru;
    NpcRole role = NpcRole::Citizen;
    uint16_t level = 1;
    double entry_x = 0.0;
    double entry_y = 0.0;
    bool entry_on_solstheim = false;
};

}  // namespace skylive
