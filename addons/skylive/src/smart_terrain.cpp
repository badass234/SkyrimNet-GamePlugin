#include "skylive/smart_terrain.hpp"
#include "skylive/yaml_lite.hpp"

#include <algorithm>

namespace skylive {

uint32_t SmartTerrain::total_vacancies() const {
    uint32_t sum = 0;
    for (const auto& rs : role_slots) {
        sum += rs.vacant_count();
    }
    return sum;
}

bool SmartTerrain::has_vacant_slot(NpcRole role) const {
    for (const auto& rs : role_slots) {
        if (rs.role == role && rs.vacant_count() > 0) return true;
    }
    return false;
}

void SmartTerrain::add_rumor(const TerrainRumor& rumor, uint32_t max_rumors) {
    for (const auto& existing : local_rumors) {
        if (existing.event_id == rumor.event_id) return;
    }
    if (local_rumors.size() >= max_rumors) {
        auto worst = std::min_element(
            local_rumors.begin(),
            local_rumors.end(),
            [](const TerrainRumor& a, const TerrainRumor& b) {
                if (a.importance != b.importance) return a.importance < b.importance;
                return a.created_tick < b.created_tick;
            }
        );
        if (worst != local_rumors.end()) {
            *worst = rumor;
            return;
        }
    }
    local_rumors.push_back(rumor);
}

void SmartTerrain::prune_expired_rumors(uint64_t current_tick) {
    std::erase_if(local_rumors, [current_tick](const TerrainRumor& r) { return current_tick >= r.expires_tick; });
}

void TerrainProfileCatalog::load_from_yaml(const std::string& path) {
    profiles_.clear();
    YamlNode root = YamlNode::parse_file(path);
    const YamlNode* terrains = root.get("terrains");
    if (!terrains || !terrains->is_map()) return;

    for (const auto& [k, node] : terrains->map) {
        TerrainType tt = parse_terrain_type(k);
        TerrainProfile prof;
        prof.daily_food = static_cast<int32_t>(node.get_int("daily_food", 2));
        prof.daily_goods = static_cast<int32_t>(node.get_int("daily_goods", 2));
        prof.daily_tax_gold = static_cast<int32_t>(node.get_int("daily_tax_gold", 10));
        prof.garrison_cap = static_cast<uint32_t>(std::max<int64_t>(0, node.get_int("garrison_cap", 4)));
        prof.garrison_tier = static_cast<uint8_t>(std::clamp<int64_t>(node.get_int("garrison_tier", 2), 1, 5));
        prof.defense_bonus = node.get_double("defense_bonus", 0.15);

        if (const YamlNode* slots = node.get("slots"); slots && slots->is_map()) {
            for (const auto& [rk, rv] : slots->map) {
                uint32_t cap = static_cast<uint32_t>(std::max<int64_t>(0, rv.as_int(0)));
                if (cap > 0) {
                    prof.default_slots.emplace_back(parse_npc_role(rk), cap);
                }
            }
        }
        profiles_[tt] = std::move(prof);
    }
}

const TerrainProfile& TerrainProfileCatalog::get(TerrainType type) const {
    auto it = profiles_.find(type);
    return it == profiles_.end() ? fallback_ : it->second;
}

}  // namespace skylive
