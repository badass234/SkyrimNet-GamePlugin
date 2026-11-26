#include "skylive/migration.hpp"
#include "skylive/yaml_lite.hpp"

#include <algorithm>
#include <array>
#include <format>

namespace skylive {

namespace {

[[maybe_unused]] constexpr std::array<std::string_view, 10> kAllRaces = {
    "Nord",
    "Imperial",
    "Breton",
    "Redguard",
    "Dunmer",
    "Altmer",
    "Bosmer",
    "Orsimer",
    "Khajiit",
    "Argonian",
};

}  // namespace

void MigrationManager::init_slots(uint32_t pool_size) {
    slots_.clear();
    slots_.reserve(pool_size);
    // Weighted race distribution across the fixed 300-slot ESP pool
    static constexpr std::array<std::pair<std::string_view, uint32_t>, 10> kRaceShares = {{
        {"Nord", 22},
        {"Imperial", 15},
        {"Breton", 14},
        {"Redguard", 10},
        {"Dunmer", 14},
        {"Altmer", 5},
        {"Bosmer", 6},
        {"Orsimer", 5},
        {"Khajiit", 5},
        {"Argonian", 4},
    }};
    std::vector<std::string> race_cycle;
    for (const auto& [r, w] : kRaceShares) {
        for (uint32_t i = 0; i < w; ++i) race_cycle.emplace_back(r);
    }

    for (uint32_t i = 0; i < pool_size; ++i) {
        MigrantSlotTemplate s;
        s.slot_id = i;
        s.form_key = std::format("skylive_sandbox.esp:{:06X}", 0x801U + i);
        s.editor_id = std::format("SkyLive_Migrant_{:04d}", i + 1U);
        s.race = race_cycle[i % race_cycle.size()];
        s.gender = (i % 2U == 0U) ? 'M' : 'F';
        s.generation = 0;
        s.occupied = false;
        s.active_npc_uid = 0;
        slots_.push_back(std::move(s));
    }
}

void MigrationManager::load_names_yaml(const std::string& yaml_path, uint32_t pool_size) {
    init_slots(pool_size);
    arrival_reasons_.clear();
    port_origins_.clear();
    race_names_.clear();

    YamlNode root = YamlNode::parse_file(yaml_path);
    if (const YamlNode* reasons = root.get("arrival_reasons"); reasons && reasons->is_seq()) {
        for (const auto& item : reasons->seq) {
            if (!item.as_string().empty()) arrival_reasons_.push_back(item.as_string());
        }
    }
    if (arrival_reasons_.empty()) {
        arrival_reasons_.push_back("искатель заработка и новой жизни");
    }

    if (const YamlNode* ports = root.get("origin_provinces"); ports && ports->is_map()) {
        for (const auto& [port_id, pnode] : ports->map) {
            PortOriginConfig cfg;
            cfg.port_terrain_id = port_id;
            cfg.origin_ru = pnode.get_string("origin_ru", "соседняя провинция");
            if (const YamlNode* rmap = pnode.get("races"); rmap && rmap->is_map()) {
                for (const auto& [rname, rwt] : rmap->map) {
                    cfg.race_weights.emplace_back(rname, static_cast<int32_t>(std::max<int64_t>(1, rwt.as_int(1))));
                }
            }
            port_origins_[port_id] = std::move(cfg);
        }
    }

    if (const YamlNode* races = root.get("races"); races && races->is_map()) {
        for (const auto& [rname, rnode] : races->map) {
            RaceNamePool pool;
            if (const YamlNode* m = rnode.get("male"); m && m->is_seq()) {
                for (const auto& v : m->seq) pool.male.push_back(v.as_string());
            }
            if (const YamlNode* f = rnode.get("female"); f && f->is_seq()) {
                for (const auto& v : f->seq) pool.female.push_back(v.as_string());
            }
            if (const YamlNode* s = rnode.get("surnames"); s && s->is_seq()) {
                for (const auto& v : s->seq) pool.surnames.push_back(v.as_string());
            }
            race_names_[rname] = std::move(pool);
        }
    }
}

void MigrationManager::release_slot(uint32_t slot_id) {
    if (slot_id < slots_.size()) {
        slots_[slot_id].occupied = false;
        slots_[slot_id].active_npc_uid = 0;
    }
}

uint32_t MigrationManager::free_slot_count() const {
    uint32_t cnt = 0;
    for (const auto& s : slots_) {
        if (!s.occupied) ++cnt;
    }
    return cnt;
}

uint32_t MigrationManager::occupied_slot_count() const {
    return static_cast<uint32_t>(slots_.size()) - free_slot_count();
}

std::string MigrationManager::generate_ru_name(const std::string& race, char gender, DeterministicRng& rng) const {
    auto it = race_names_.find(race);
    if (it == race_names_.end()) {
        it = race_names_.find("Nord");
    }
    if (it == race_names_.end()) {
        return gender == 'F' ? "Фрейя Безымянная" : "Торвальд Безымянный";
    }
    const auto& pool = it->second;
    const auto& given_list = (gender == 'F' && !pool.female.empty()) ? pool.female : pool.male;
    std::string first = given_list.empty() ? "Странник" : rng.pick(given_list);
    if (pool.surnames.empty() || rng.chance(0.15)) {
        return first;
    }
    return first + " " + rng.pick(pool.surnames);
}

std::vector<MigrantSpawnPlan> MigrationManager::plan_monthly_wave(
    const std::vector<SmartTerrain>& terrains,
    const std::vector<uint32_t>& entry_port_indices,
    const SimConfig& cfg,
    DeterministicRng& rng
) {
    std::vector<MigrantSpawnPlan> plans;
    const uint32_t free_cnt = free_slot_count();
    if (free_cnt == 0 || entry_port_indices.empty()) return plans;

    uint32_t wanted = std::clamp(monthly_named_deaths_, cfg.min_monthly_inflow, std::min(cfg.max_monthly_inflow, free_cnt));
    if (wanted == 0) return plans;

    // Collect destination settled terrains with vacant slots (and fallback settled cities/towns)
    std::vector<uint32_t> critical_civic_dests;
    std::vector<uint32_t> guild_tavern_dests;
    std::vector<uint32_t> vacant_dests;
    std::vector<uint32_t> settled_dests;
    for (const auto& t : terrains) {
        if (!is_settled_terrain_type(t.type) || t.type == TerrainType::BorderPort) continue;
        if (t.owner_faction_idx != t.hold_faction_idx) continue;  // Skip conquered ruins
        settled_dests.push_back(t.index);
        if (t.total_vacancies() > 0) {
            vacant_dests.push_back(t.index);
        }
        if (t.has_vacant_slot(NpcRole::JarlRuler) ||
            t.has_vacant_slot(NpcRole::Blacksmith) ||
            t.has_vacant_slot(NpcRole::Innkeeper) ||
            t.has_vacant_slot(NpcRole::Merchant) ||
            (!t.is_solstheim && t.has_vacant_slot(NpcRole::CarriageDriver)) ||
            t.has_vacant_slot(NpcRole::GuardCaptain)) {
            critical_civic_dests.push_back(t.index);
        }
        if ((t.type == TerrainType::City || t.type == TerrainType::Town || t.type == TerrainType::Inn) &&
            (t.has_vacant_slot(NpcRole::Adventurer) || t.has_vacant_slot(NpcRole::Mercenary))) {
            guild_tavern_dests.push_back(t.index);
        }
    }
    if (settled_dests.empty()) return plans;

    auto pick_priority_role = [&](const SmartTerrain& dest) -> NpcRole {
        static constexpr std::array<NpcRole, 11> kPriority = {
            NpcRole::JarlRuler,
            NpcRole::Blacksmith,
            NpcRole::Innkeeper,
            NpcRole::Merchant,
            NpcRole::CarriageDriver,
            NpcRole::GuardCaptain,
            NpcRole::Mercenary,
            NpcRole::Adventurer,
            NpcRole::Guard,
            NpcRole::Farmer,
            NpcRole::Miner,
        };
        for (NpcRole pr : kPriority) {
            if (pr == NpcRole::CarriageDriver && dest.is_solstheim) continue;
            if (dest.has_vacant_slot(pr)) return pr;
        }
        double rr = rng.next_unit();
        if (rr < 0.22) return NpcRole::Adventurer;
        if (rr < 0.45) return NpcRole::Mercenary;
        return NpcRole::Citizen;
    };

    for (uint32_t w = 0; w < wanted; ++w) {
        uint32_t port_idx = rng.pick(entry_port_indices);
        const auto& port = terrains[port_idx];
        std::string desired_race = "Nord";
        std::string origin_ru = "соседняя провинция Тамриэля";

        if (auto pit = port_origins_.find(port.id); pit != port_origins_.end()) {
            origin_ru = pit->second.origin_ru;
            int32_t total_w = 0;
            for (const auto& [rn, wt] : pit->second.race_weights) total_w += wt;
            if (total_w > 0) {
                int32_t roll = rng.range_int(1, total_w);
                int32_t acc = 0;
                for (const auto& [rn, wt] : pit->second.race_weights) {
                    acc += wt;
                    if (roll <= acc) {
                        desired_race = rn;
                        break;
                    }
                }
            }
        }

        // Find free slot matching desired race, or fallback to any free slot
        int32_t chosen_slot = -1;
        std::vector<uint32_t> matching_slots;
        std::vector<uint32_t> any_free;
        for (const auto& sl : slots_) {
            if (sl.occupied) continue;
            any_free.push_back(sl.slot_id);
            if (sl.race == desired_race) matching_slots.push_back(sl.slot_id);
        }
        if (!matching_slots.empty()) {
            chosen_slot = static_cast<int32_t>(rng.pick(matching_slots));
        } else if (!any_free.empty()) {
            chosen_slot = static_cast<int32_t>(rng.pick(any_free));
        } else {
            break;
        }

        auto& slot = slots_[static_cast<size_t>(chosen_slot)];
        slot.occupied = true;
        ++slot.generation;

        uint32_t dest_idx = 0;
        NpcRole role = NpcRole::Citizen;
        if (!critical_civic_dests.empty() && rng.chance(0.30)) {
            dest_idx = rng.pick(critical_civic_dests);
            role = pick_priority_role(terrains[dest_idx]);
        } else if (!guild_tavern_dests.empty() && rng.chance(0.75)) {
            dest_idx = rng.pick(guild_tavern_dests);
            const auto& dest = terrains[dest_idx];
            const bool adv_open = dest.has_vacant_slot(NpcRole::Adventurer);
            const bool merc_open = dest.has_vacant_slot(NpcRole::Mercenary);
            if (adv_open && merc_open) {
                role = rng.chance(0.55) ? NpcRole::Adventurer : NpcRole::Mercenary;
            } else if (adv_open) {
                role = NpcRole::Adventurer;
            } else {
                role = NpcRole::Mercenary;
            }
        } else {
            dest_idx = !vacant_dests.empty() ? rng.pick(vacant_dests) : rng.pick(settled_dests);
            role = pick_priority_role(terrains[dest_idx]);
        }
        if (role == NpcRole::JarlRuler && !rng.chance(0.25)) {
            role = NpcRole::Mercenary;
        }

        CombatArchetype arch = CombatArchetype::Civilian;
        if (role == NpcRole::Mercenary || role == NpcRole::Guard || role == NpcRole::GuardCaptain || role == NpcRole::Blacksmith) {
            arch = rng.chance(0.25) ? CombatArchetype::Archer : CombatArchetype::Warrior;
        } else if (role == NpcRole::CarriageDriver) {
            arch = CombatArchetype::Warrior;
        } else if (role == NpcRole::CourtMage || role == NpcRole::Priest) {
            arch = CombatArchetype::Mage;
        } else if (role == NpcRole::Adventurer) {
            arch = rng.chance(0.35) ? CombatArchetype::Archer : (rng.chance(0.5) ? CombatArchetype::Rogue : CombatArchetype::Warrior);
        }

        MigrantSpawnPlan plan;
        plan.slot_id = slot.slot_id;
        plan.generation = slot.generation;
        plan.form_key = slot.form_key;
        plan.editor_id = slot.editor_id;
        plan.race = slot.race;
        plan.gender = slot.gender;
        plan.name_ru = generate_ru_name(slot.race, slot.gender, rng);
        plan.origin_province_ru = origin_ru;
        plan.arrival_reason_ru = rng.pick(arrival_reasons_);
        plan.entry_port_idx = port_idx;
        plan.dest_terrain_idx = dest_idx;
        plan.target_role = role;
        plan.archetype = arch;
        plan.start_gold = rng.range_int(cfg.initial_migrant_gold_min, cfg.initial_migrant_gold_max);
        plan.level = static_cast<uint16_t>(rng.range_int(cfg.migrant_level_min, cfg.migrant_level_max));
        plans.push_back(std::move(plan));
    }

    return plans;
}

void MigrationManager::record_wave(uint32_t year, uint32_t month, uint32_t deaths, uint32_t arrived, uint32_t living_after) {
    history_.push_back(MonthlyMigrationRecord{year, month, deaths, arrived, living_after});
}

}  // namespace skylive
