#pragma once

#include "skylive/factions.hpp"
#include "skylive/npc.hpp"
#include "skylive/rng.hpp"
#include "skylive/smart_terrain.hpp"
#include "skylive/squad.hpp"
#include "skylive/types.hpp"

#include <cstdint>
#include <string>
#include <vector>

namespace skylive {

struct CombatDeathLog {
    uint32_t victim_uid = 0;
    uint32_t killer_uid = 0;
    std::string killer_desc_ru;
};

struct CombatOutcome {
    bool occurred = false;
    uint32_t winner_squad_id = 0;
    uint32_t loser_squad_id = 0;
    bool loser_routed = false;
    bool loser_wiped = false;
    uint32_t rounds_fought = 0;
    int32_t looted_gold = 0;
    int32_t looted_goods = 0;
    uint32_t attacker_troop_losses = 0;
    uint32_t defender_troop_losses = 0;
    std::vector<CombatDeathLog> named_deaths;
    std::vector<std::pair<uint32_t, uint32_t>> new_blood_feuds;  // (avenger_uid, killer_uid)
};

class OfflineCombatResolver {
public:
    static double squad_power(
        const Squad& sq,
        const std::vector<NpcRecord>& npcs,
        const SmartTerrain* terrain_bonus_site,
        const SimConfig& cfg
    );

    static CombatOutcome resolve(
        Squad& attacker,
        Squad& defender,
        const SmartTerrain* site,
        std::vector<NpcRecord>& npcs,
        const SimConfig& cfg,
        DeterministicRng& rng,
        uint64_t current_tick
    );
};

}  // namespace skylive
