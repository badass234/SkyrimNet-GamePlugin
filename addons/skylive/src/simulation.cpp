#include "skylive/simulation.hpp"
#include "skylive/json.hpp"
#include "skylive/yaml_lite.hpp"

#include <algorithm>
#include <array>
#include <cctype>
#include <cmath>
#include <filesystem>
#include <format>
#include <fstream>
#include <sstream>
#include <stdexcept>

namespace skylive {

namespace {

bool is_critical_succession_role(NpcRole r) {
    return r == NpcRole::JarlRuler || r == NpcRole::Steward || r == NpcRole::GuardCaptain ||
           r == NpcRole::CourtMage || r == NpcRole::Blacksmith || r == NpcRole::Innkeeper ||
           r == NpcRole::Merchant || r == NpcRole::CarriageDriver;
}

std::string format_double(double v) {
    return std::format("{:.1f}", v);
}

}  // namespace

struct SkyLiveWorld::LocalServiceDir {
    std::vector<std::vector<uint32_t>> at_terrain;
};

void SkyLiveWorld::load_from_files(const std::string& data_dir, const std::string& config_dir, uint64_t seed) {
    namespace fs = std::filesystem;
    rng_.reseed(seed);
    tick_ = 0;
    next_squad_id_ = 1;
    last_processed_day_ = 0;
    last_migration_month_key_ = 0;
    battles_fought_ = 0;
    role_successions_ = 0;
    terrain_captures_ = 0;
    dragon_raids_ = 0;
    expeditions_completed_ = 0;
    squads_.clear();
    task_board_.clear();
    chronicle_.clear();
    materialize_queue_.clear();

    load_config_yaml((fs::path(config_dir) / "simulation.yaml").string());
    terrain_profiles_.load_from_yaml((fs::path(config_dir) / "roles_and_terrains.yaml").string());
    migration_.load_names_yaml((fs::path(config_dir) / "names_ru.yaml").string(), config_.migrant_pool_size);

    factions_.load_from_json((fs::path(data_dir) / "factions.json").string());
    load_world_graph((fs::path(data_dir) / "world_graph.json").string());
    load_npcs((fs::path(data_dir) / "npcs.json").string());

    assign_initial_slots();
    initialize_garrisons_and_initial_parties();

    initial_living_named_ = 0;
    for (const auto& n : npcs_) {
        if (n.alive) ++initial_living_named_;
    }

    GameDate d = current_date();
    last_migration_month_key_ = d.year * 100U + d.month;
    if (!terrains_.empty()) {
        chronicle_.add(
            tick_,
            config_.calendar,
            EventKind::SimStart,
            2,
            0,
            std::format("Начало летописи SkyLive: {} живых именных жителей, {} узлов мира, {} дорожных вершин.",
                        initial_living_named_, terrains_.size(), road_graph_.node_count())
        );
    }
}

void SkyLiveWorld::load_config_yaml(const std::string& path) {
    YamlNode root = YamlNode::parse_file(path);
    config_ = SimConfig{};
    if (const YamlNode* c = root.get("calendar")) {
        config_.calendar.tick_minutes = static_cast<uint32_t>(c->get_int("tick_minutes", 15));
        config_.calendar.ticks_per_hour = static_cast<uint32_t>(c->get_int("ticks_per_hour", 4));
        config_.calendar.hours_per_day = static_cast<uint32_t>(c->get_int("hours_per_day", 24));
        config_.calendar.days_per_month = static_cast<uint32_t>(c->get_int("days_per_month", 30));
        config_.calendar.months_per_year = static_cast<uint32_t>(c->get_int("months_per_year", 12));
        config_.calendar.start_year = static_cast<uint32_t>(c->get_int("start_year", 201));
        config_.calendar.start_month = static_cast<uint32_t>(c->get_int("start_month", 8));
        config_.calendar.start_day = static_cast<uint32_t>(c->get_int("start_day", 17));
    }
    if (const YamlNode* m = root.get("movement")) {
        config_.foot_speed_per_tick = m->get_double("foot_speed_per_tick", 1950.0);
        config_.caravan_speed_per_tick = m->get_double("caravan_speed_per_tick", 1550.0);
        config_.patrol_speed_per_tick = m->get_double("patrol_speed_per_tick", 2150.0);
        config_.carriage_speed_per_tick = m->get_double("carriage_speed_per_tick", 2950.0);
        config_.dragon_speed_per_tick = m->get_double("dragon_speed_per_tick", 5200.0);
        config_.ferry_speed_per_tick = m->get_double("ferry_speed_per_tick", 4200.0);
    }
    if (const YamlNode* e = root.get("economy")) {
        config_.daily_food_per_person = static_cast<int32_t>(e->get_int("daily_food_per_person", 1));
        config_.daily_food_per_troop = static_cast<int32_t>(e->get_int("daily_food_per_troop", 1));
        config_.inn_heal_cost_gold = static_cast<int32_t>(e->get_int("inn_heal_cost_gold", 15));
        config_.inn_heal_hp_per_day = static_cast<int32_t>(e->get_int("inn_heal_hp_per_day", 45));
        config_.borrow_threshold_gold = static_cast<int32_t>(e->get_int("borrow_threshold_gold", 12));
        config_.loan_amount_gold = static_cast<int32_t>(e->get_int("loan_amount_gold", 75));
        config_.gear_upgrade_cost_t2 = static_cast<int32_t>(e->get_int("gear_upgrade_cost_t2", 90));
        config_.gear_upgrade_cost_t3 = static_cast<int32_t>(e->get_int("gear_upgrade_cost_t3", 240));
        config_.gear_upgrade_cost_t4 = static_cast<int32_t>(e->get_int("gear_upgrade_cost_t4", 550));
        config_.gear_upgrade_cost_t5 = static_cast<int32_t>(e->get_int("gear_upgrade_cost_t5", 1100));
        config_.caravan_profit_per_unit = static_cast<int32_t>(e->get_int("caravan_profit_per_unit", 8));
        config_.caravan_dispatch_interval_hours = static_cast<uint32_t>(e->get_int("caravan_dispatch_interval_hours", 18));
        config_.carriage_base_fare_gold = static_cast<int32_t>(e->get_int("carriage_base_fare_gold", 24));
        config_.carriage_daily_upkeep_gold = static_cast<int32_t>(e->get_int("carriage_daily_upkeep_gold", 2));
        config_.carriage_trip_forage_gold = static_cast<int32_t>(e->get_int("carriage_trip_forage_gold", 5));
        config_.carriage_tavern_spend_gold = static_cast<int32_t>(e->get_int("carriage_tavern_spend_gold", 8));
        config_.mercenary_daily_upkeep_gold = static_cast<int32_t>(e->get_int("mercenary_daily_upkeep_gold", 3));
        config_.mercenary_carouse_base_gold = static_cast<int32_t>(e->get_int("mercenary_carouse_base_gold", 12));
        config_.wealth_tax_threshold_gold = static_cast<int32_t>(e->get_int("wealth_tax_threshold_gold", 260));
        config_.wealth_tax_rate = e->get_double("wealth_tax_rate", 0.06);
        config_.guard_daily_wage_gold = static_cast<int32_t>(e->get_int("guard_daily_wage_gold", 2));
        config_.garrison_recruit_cost_gold = static_cast<int32_t>(e->get_int("garrison_recruit_cost_gold", 25));
    }
    if (const YamlNode* cb = root.get("combat")) {
        config_.max_rounds = static_cast<uint32_t>(cb->get_int("max_rounds", 6));
        config_.max_npc_level = static_cast<uint16_t>(cb->get_int("max_npc_level", 65));
        config_.ranged_opening_multiplier = cb->get_double("ranged_opening_multiplier", 0.45);
        config_.fort_defense_bonus = cb->get_double("fort_defense_bonus", 0.35);
        config_.city_defense_bonus = cb->get_double("city_defense_bonus", 0.45);
        config_.village_defense_bonus = cb->get_double("village_defense_bonus", 0.20);
        config_.armor_mitigation_per_tier = cb->get_double("armor_mitigation_per_tier", 0.08);
        config_.base_hit_damage = cb->get_double("base_hit_damage", 9.0);
        config_.damage_per_level = cb->get_double("damage_per_level", 1.65);
        config_.dragon_aoe_multiplier = cb->get_double("dragon_aoe_multiplier", 3.20);
        config_.named_lethality_chance = cb->get_double("named_lethality_chance", 0.34);
        config_.civilian_shelter_leak_chance = cb->get_double("civilian_shelter_leak_chance", 0.14);
        config_.pursuit_casualty_chance = cb->get_double("pursuit_casualty_chance", 0.22);
        config_.base_retreat_hp_ratio = cb->get_double("base_retreat_hp_ratio", 0.30);
        config_.coward_retreat_hp_ratio = cb->get_double("coward_retreat_hp_ratio", 0.45);
        config_.brave_retreat_hp_ratio = cb->get_double("brave_retreat_hp_ratio", 0.18);
        config_.xp_gain_per_victory = static_cast<uint32_t>(cb->get_int("xp_gain_per_victory", 1));
        config_.xp_per_combat_base = static_cast<uint32_t>(cb->get_int("xp_per_combat_base", 28));
        config_.xp_per_enemy_level = static_cast<uint32_t>(cb->get_int("xp_per_enemy_level", 5));
        config_.xp_per_contract_difficulty = static_cast<uint32_t>(cb->get_int("xp_per_contract_difficulty", 40));
    }
    if (const YamlNode* ec = root.get("ecology")) {
        config_.raid_check_interval_hours = static_cast<uint32_t>(ec->get_int("raid_check_interval_hours", 12));
        config_.bandit_raid_chance_per_check = ec->get_double("bandit_raid_chance_per_check", 0.14);
        config_.forsworn_raid_chance_per_check = ec->get_double("forsworn_raid_chance_per_check", 0.14);
        config_.vampire_raid_chance_per_check = ec->get_double("vampire_raid_chance_per_check", 0.08);
        config_.bandit_level_min = static_cast<uint16_t>(ec->get_int("bandit_level_min", 5));
        config_.bandit_level_max = static_cast<uint16_t>(ec->get_int("bandit_level_max", 15));
        config_.guard_level_min = static_cast<uint16_t>(ec->get_int("guard_level_min", 15));
        config_.guard_level_max = static_cast<uint16_t>(ec->get_int("guard_level_max", 30));
        config_.dragon_level = static_cast<uint16_t>(ec->get_int("dragon_level", 65));
        config_.dragon_raid_interval_days = static_cast<uint32_t>(ec->get_int("dragon_raid_interval_days", 90));
        config_.max_active_raiding_parties = static_cast<uint32_t>(ec->get_int("max_active_raiding_parties", 14));
        config_.lair_respawn_min_days = static_cast<uint32_t>(ec->get_int("lair_respawn_min_days", 28));
        config_.lair_respawn_max_days = static_cast<uint32_t>(ec->get_int("lair_respawn_max_days", 46));
        config_.dragon_roost_respawn_min_days = static_cast<uint32_t>(ec->get_int("dragon_roost_respawn_min_days", 75));
        config_.dragon_roost_respawn_max_days = static_cast<uint32_t>(ec->get_int("dragon_roost_respawn_max_days", 120));
        config_.hold_garrison_regen_days = static_cast<uint32_t>(ec->get_int("hold_garrison_regen_days", 7));
        config_.max_open_tasks = static_cast<uint32_t>(ec->get_int("max_open_tasks", 48));
        config_.task_expiry_days = static_cast<uint32_t>(ec->get_int("task_expiry_days", 21));
        config_.bidding_interval_hours = static_cast<uint32_t>(ec->get_int("bidding_interval_hours", 4));
    }
    if (const YamlNode* mg = root.get("migration")) {
        config_.migrant_pool_size = static_cast<uint32_t>(mg->get_int("migrant_pool_size", 300));
        config_.migration_day_of_month = static_cast<uint32_t>(mg->get_int("migration_day_of_month", 1));
        config_.min_monthly_inflow = static_cast<uint32_t>(mg->get_int("min_monthly_inflow", 0));
        config_.max_monthly_inflow = static_cast<uint32_t>(mg->get_int("max_monthly_inflow", 35));
        config_.initial_migrant_gold_min = static_cast<int32_t>(mg->get_int("initial_migrant_gold_min", 22));
        config_.initial_migrant_gold_max = static_cast<int32_t>(mg->get_int("initial_migrant_gold_max", 68));
        config_.migrant_level_min = static_cast<uint16_t>(mg->get_int("migrant_level_min", 1));
        config_.migrant_level_max = static_cast<uint16_t>(mg->get_int("migrant_level_max", 3));
    }
    if (const YamlNode* rm = root.get("rumors")) {
        config_.max_rumors_per_terrain = static_cast<uint32_t>(rm->get_int("max_rumors_per_terrain", 14));
        config_.rumor_ttl_days = static_cast<uint32_t>(rm->get_int("rumor_ttl_days", 45));
        config_.min_importance_for_chronicle = static_cast<uint8_t>(rm->get_int("min_importance_for_chronicle", 2));
    }
}

void SkyLiveWorld::load_world_graph(const std::string& path) {
    JsonValue root = JsonValue::parse_file(path);

    std::vector<RoadNode> rnodes;
    const auto& rn_arr = root.get("road_nodes")->as_array();
    rnodes.reserve(rn_arr.size());
    for (const auto& n : rn_arr) {
        rnodes.push_back(RoadNode{
            static_cast<uint32_t>(n.get_int("id")),
            n.get_double("x"),
            n.get_double("y"),
        });
    }

    std::vector<RoadEdge> redges;
    const auto& re_arr = root.get("road_edges")->as_array();
    redges.reserve(re_arr.size());
    for (const auto& e : re_arr) {
        redges.push_back(RoadEdge{
            static_cast<uint32_t>(e.get_int("u")),
            static_cast<uint32_t>(e.get_int("v")),
            e.get_double("dist"),
            e.get_bool("is_bridge"),
            e.get_bool("is_ferry"),
        });
    }
    road_graph_.load(std::move(rnodes), std::move(redges));

    terrains_.clear();
    terrain_id_to_idx_.clear();
    entry_port_indices_.clear();

    const auto& st_arr = root.get("smart_terrains")->as_array();
    terrains_.reserve(st_arr.size());
    for (const auto& t : st_arr) {
        SmartTerrain st;
        st.index = static_cast<uint32_t>(terrains_.size());
        st.id = t.get_string("id");
        st.form_key = t.get_string("form_key");
        st.name_ru = t.get_string("name_ru");
        st.name_en = t.get_string("name_en");
        st.type = parse_terrain_type(t.get_string("type"));
        st.x = t.get_double("x");
        st.y = t.get_double("y");
        uint32_t anchor_id = static_cast<uint32_t>(t.get_int("anchor_road_node"));
        int32_t anchor_idx = road_graph_.find_index_by_id(anchor_id);
        if (anchor_idx < 0) anchor_idx = road_graph_.nearest_node_index(st.x, st.y);
        st.anchor_road_idx = anchor_idx >= 0 ? static_cast<uint32_t>(anchor_idx) : 0U;
        st.access_distance = t.get_double("access_distance", 0.0);
        st.is_solstheim = t.get_bool("is_solstheim", false);
        st.is_entry_port = t.get_bool("is_entry_port", false);

        int32_t h_idx = factions_.find_index(t.get_string("hold_faction_id", "Hold_Whiterun"));
        int32_t o_idx = factions_.find_index(t.get_string("owner_faction_id", "Hold_Whiterun"));
        st.hold_faction_idx = h_idx >= 0 ? static_cast<uint16_t>(h_idx) : 0U;
        st.owner_faction_idx = o_idx >= 0 ? static_cast<uint16_t>(o_idx) : st.hold_faction_idx;
        st.original_owner_faction_idx = st.owner_faction_idx;

        if (const auto* subs = t.get("sub_locations")) {
            for (const auto& sub : subs->as_array()) {
                st.sub_locations.push_back(sub.as_string());
            }
        }

        const auto& prof = terrain_profiles_.get(st.type);
        st.garrison_cap = prof.garrison_cap;
        st.garrison_tier = prof.garrison_tier;
        st.defense_bonus = prof.defense_bonus;
        st.food_stock = std::max(25, prof.daily_food * 12);
        st.goods_stock = std::max(20, prof.daily_goods * 10);
        if (st.type == TerrainType::City) {
            st.treasury_gold = prof.daily_tax_gold * 36;
        } else if (st.type == TerrainType::Town) {
            st.treasury_gold = prof.daily_tax_gold * 28;
        } else if (st.type == TerrainType::Village) {
            st.treasury_gold = prof.daily_tax_gold * 24;
        } else if (is_hostile_terrain_type(st.type)) {
            st.treasury_gold = std::max(60, prof.daily_tax_gold * 12);
        } else {
            st.treasury_gold = std::max(140, prof.daily_tax_gold * 18);
        }
        st.prosperity = is_settled_terrain_type(st.type) ? 65 : 35;
        st.threat_level = is_hostile_terrain_type(st.type) ? 0.85 : 0.12;
        for (const auto& [role, cap] : prof.default_slots) {
            st.role_slots.push_back(RoleSlot{role, cap, {}});
        }

        if (st.is_entry_port) {
            entry_port_indices_.push_back(st.index);
        }
        terrain_id_to_idx_[st.id] = st.index;
        terrains_.push_back(std::move(st));
    }
}

void SkyLiveWorld::load_npcs(const std::string& path) {
    JsonValue root = JsonValue::parse_file(path);
    const auto& arr = root.get("npcs")->as_array();
    npcs_.clear();
    npcs_.reserve(arr.size() + 320);

    for (const auto& item : arr) {
        NpcRecord n;
        n.uid = static_cast<uint32_t>(npcs_.size() + 1);
        n.form_key = item.get_string("form_key");
        n.editor_id = item.get_string("editor_id");
        n.name_ru = item.get_string("name_ru");
        n.name_en = item.get_string("name_en");
        n.race = item.get_string("race", "Nord");
        std::string g = item.get_string("gender", "M");
        n.gender = (!g.empty() && g[0] == 'F') ? 'F' : 'M';
        n.level = static_cast<uint16_t>(std::max<int64_t>(1, item.get_int("level", 4)));
        n.max_hp = 85.0 + static_cast<double>(n.level) * 11.0;
        n.hp = n.max_hp;
        n.gear_tier = static_cast<uint8_t>(std::clamp<int64_t>(item.get_int("gear_tier", 1), 1, 5));
        n.gold = static_cast<int32_t>(item.get_int("gold", 50));
        n.bravery = item.get_double("bravery", 0.55);
        n.role = parse_npc_role(item.get_string("role", "citizen"));
        n.archetype = parse_combat_archetype(item.get_string("archetype", "Civilian"));

        int32_t fidx = factions_.find_index(item.get_string("faction_id", "Citizens"));
        n.faction_idx = fidx >= 0 ? static_cast<uint16_t>(fidx) : 0U;

        int32_t hidx = find_terrain_index(item.get_string("home_terrain_id"));
        if (hidx < 0 && !terrains_.empty()) hidx = 0;
        n.home_terrain_idx = static_cast<uint32_t>(std::max(0, hidx));
        n.current_terrain_idx = n.home_terrain_idx;

        if (const auto* rels = item.get("relationships")) {
            for (const auto& r : rels->as_array()) {
                uint32_t tuid = static_cast<uint32_t>(r.get_int("target_uid", 0));
                if (tuid > 0) {
                    n.relationships.push_back(Relationship{tuid, parse_relationship_kind(r.get_string("kind")), 60});
                }
            }
        }
        npcs_.push_back(std::move(n));
    }
}

void SkyLiveWorld::assign_initial_slots() {
    for (auto& n : npcs_) {
        if (!n.alive || n.home_terrain_idx >= terrains_.size()) continue;
        auto& t = terrains_[n.home_terrain_idx];
        for (auto& rs : t.role_slots) {
            if (rs.role == n.role && rs.vacant_count() > 0) {
                rs.holder_uids.push_back(n.uid);
                break;
            }
        }
    }
}

void SkyLiveWorld::initialize_garrisons_and_initial_parties() {
    // 1. Spawn terrain garrisons (including dragons lv65 in DragonLair, bandits 5..15, town guards 15..30)
    for (auto& t : terrains_) {
        if (t.garrison_cap == 0 && t.type != TerrainType::DragonLair) continue;
        SquadType gtype = SquadType::Garrison;
        std::string gname = std::format("Гарнизон: {}", t.name_ru);
        uint32_t count = t.garrison_cap;
        uint16_t glevel = static_cast<uint16_t>(rng_.range_int(config_.guard_level_min, config_.guard_level_max));

        if (t.type == TerrainType::DragonLair) {
            gtype = SquadType::Dragon;
            gname = std::format("Дракон логова {}", t.name_ru);
            count = 1;
            glevel = config_.dragon_level;
        } else if (t.type == TerrainType::BanditCamp) {
            gname = std::format("Шайка: {}", t.name_ru);
            glevel = static_cast<uint16_t>(rng_.range_int(config_.bandit_level_min, config_.bandit_level_max));
        } else if (t.type == TerrainType::ForswornCamp) {
            gname = std::format("Отряд изгоев: {}", t.name_ru);
            glevel = static_cast<uint16_t>(rng_.range_int(8, 16));
        } else if (t.type == TerrainType::VampireLair) {
            gname = std::format("Ковен: {}", t.name_ru);
            glevel = static_cast<uint16_t>(rng_.range_int(20, 34));
        } else if (t.type == TerrainType::NordicRuin) {
            gname = std::format("Драугры руин: {}", t.name_ru);
            glevel = static_cast<uint16_t>(rng_.range_int(14, 24));
        } else if (t.type == TerrainType::DwarvenRuin) {
            gname = std::format("Автоматоны руин: {}", t.name_ru);
            glevel = static_cast<uint16_t>(rng_.range_int(20, 34));
        } else if (t.type == TerrainType::City || t.type == TerrainType::Fort) {
            glevel = static_cast<uint16_t>(rng_.range_int(std::max<uint16_t>(20, config_.guard_level_min), config_.guard_level_max));
        } else {
            glevel = static_cast<uint16_t>(rng_.range_int(config_.guard_level_min, std::min<uint16_t>(24, config_.guard_level_max)));
        }

        std::vector<uint32_t> members;
        for (auto& n : npcs_) {
            if (!n.alive || n.squad_id != 0 || n.current_terrain_idx != t.index) continue;
            if (n.role == NpcRole::CarriageDriver) continue;  // Carriage drivers run dedicated SquadType::Carriage
            if (factions_.is_hostile(n.faction_idx, t.owner_faction_idx)) continue;
            if (n.role == NpcRole::Guard || n.role == NpcRole::GuardCaptain ||
                n.role == NpcRole::Bandit || n.role == NpcRole::Necromancer ||
                (is_settled_terrain_type(t.type) && is_civilian_role(n.role))) {
                members.push_back(n.uid);
            }
        }

        uint32_t sq_id = spawn_squad(std::move(gname), t.owner_faction_idx, gtype, t.index, std::move(members), count, t.garrison_tier, glevel);
        t.garrison_squad_id = sq_id;
    }

    // 1b. Assign any unattached named bandits/necromancers to the nearest matching hostile camp/lair
    for (auto& n : npcs_) {
        if (!n.alive || n.squad_id != 0) continue;
        if (n.role != NpcRole::Bandit && n.role != NpcRole::Necromancer) continue;
        int32_t best_camp = -1;
        double best_d2 = std::numeric_limits<double>::max();
        const auto& cur = terrains_[n.current_terrain_idx];
        for (const auto& t : terrains_) {
            if (t.garrison_squad_id == 0) continue;
            if (n.role == NpcRole::Bandit && t.type != TerrainType::BanditCamp && t.type != TerrainType::ForswornCamp) continue;
            if (n.role == NpcRole::Necromancer && t.type != TerrainType::VampireLair && t.type != TerrainType::NordicRuin) continue;
            double d2 = (cur.x - t.x) * (cur.x - t.x) + (cur.y - t.y) * (cur.y - t.y);
            if (d2 < best_d2) {
                best_d2 = d2;
                best_camp = static_cast<int32_t>(t.index);
            }
        }
        if (best_camp >= 0) {
            auto& camp = terrains_[static_cast<size_t>(best_camp)];
            if (auto* gar = find_squad_mut(camp.garrison_squad_id)) {
                n.home_terrain_idx = camp.index;
                n.current_terrain_idx = camp.index;
                n.faction_idx = camp.owner_faction_idx;
                n.squad_id = gar->id;
                gar->member_npc_uids.push_back(n.uid);
            }
        }
    }

    // 1c. Spawn dedicated living Carriage squads for CarriageDriver NPCs
    for (auto& n : npcs_) {
        if (!n.alive || n.role != NpcRole::CarriageDriver || n.squad_id != 0) continue;
        spawn_squad(std::format("Повозка: {}", n.name_ru), n.faction_idx,
                    SquadType::Carriage, n.home_terrain_idx, {n.uid}, 0, n.gear_tier, n.level);
    }

    // 2. Group mercenaries & adventurers separately so mercenaries run contracts and adventurers delve dungeons
    const int32_t tg_idx = factions_.find_index("ThievesGuild");
    for (uint32_t tidx = 0; tidx < terrains_.size(); ++tidx) {
        std::vector<uint32_t> free_mercs;
        std::vector<uint32_t> free_adventurers;
        for (const auto& n : npcs_) {
            if (!n.alive || n.squad_id != 0 || n.current_terrain_idx != tidx) continue;
            if (tg_idx >= 0 && n.faction_idx == static_cast<uint16_t>(tg_idx)) continue;  // Thieves Guild stays covert in Riften
            if (n.role == NpcRole::Mercenary || n.role == NpcRole::CourtMage) {
                free_mercs.push_back(n.uid);
            } else if (n.role == NpcRole::Adventurer) {
                free_adventurers.push_back(n.uid);
            }
        }

        size_t pos = 0;
        while (pos < free_mercs.size()) {
            size_t take = std::min<size_t>(3, free_mercs.size() - pos);
            std::vector<uint32_t> group(free_mercs.begin() + static_cast<ptrdiff_t>(pos),
                                        free_mercs.begin() + static_cast<ptrdiff_t>(pos + take));
            pos += take;
            const auto& leader = npcs_[group[0] - 1];
            std::string sname = (take == 1)
                                    ? std::format("Наёмник {}", leader.name_ru)
                                    : std::format("Отряд «{}»", leader.name_ru);
            spawn_squad(std::move(sname), leader.faction_idx, SquadType::MercenaryCompany,
                        tidx, std::move(group), 0, leader.gear_tier, leader.level);
        }

        pos = 0;
        while (pos < free_adventurers.size()) {
            size_t take = std::min<size_t>(3, free_adventurers.size() - pos);
            std::vector<uint32_t> group(free_adventurers.begin() + static_cast<ptrdiff_t>(pos),
                                        free_adventurers.begin() + static_cast<ptrdiff_t>(pos + take));
            pos += take;
            const auto& leader = npcs_[group[0] - 1];
            std::string sname = (take == 1)
                                    ? std::format("Искатель {}", leader.name_ru)
                                    : std::format("Экспедиция «{}»", leader.name_ru);
            spawn_squad(std::move(sname), leader.faction_idx, SquadType::NamedParty,
                        tidx, std::move(group), 0, leader.gear_tier, leader.level);
        }
    }

    // 3. Spawn initial HoldPatrol squads at Hold Capitals (guards lv 15..30)
    for (const auto& t : terrains_) {
        if (t.type == TerrainType::City) {
            uint16_t plvl = static_cast<uint16_t>(rng_.range_int(config_.guard_level_min, std::min<uint16_t>(26, config_.guard_level_max)));
            spawn_squad(std::format("Патруль {}", t.name_ru), t.owner_faction_idx,
                        SquadType::HoldPatrol, t.index, {}, 4, 2, plvl);
        }
    }
}

uint32_t SkyLiveWorld::spawn_squad(
    std::string name_ru,
    uint16_t faction_idx,
    SquadType type,
    uint32_t terrain_idx,
    std::vector<uint32_t> member_uids,
    uint32_t generic_count,
    uint8_t generic_tier,
    uint16_t generic_level
) {
    if (terrain_idx >= terrains_.size()) return 0;
    const auto& t = terrains_[terrain_idx];
    Squad sq;
    sq.id = next_squad_id_++;
    sq.name_ru = std::move(name_ru);
    sq.faction_idx = faction_idx;
    sq.type = type;
    sq.state = SquadState::Idle;
    sq.member_npc_uids = std::move(member_uids);
    sq.generic_troop_count = generic_count;
    sq.generic_troop_tier = generic_tier;
    sq.generic_troop_level = generic_level;
    if (generic_count > 0) {
        double per_hp = (type == SquadType::Dragon)
                            ? (900.0 + static_cast<double>(generic_level) * 26.0)
                            : (70.0 + static_cast<double>(generic_level) * 9.0 + static_cast<double>(generic_tier) * 18.0);
        sq.generic_max_hp = static_cast<double>(generic_count) * per_hp;
        sq.generic_hp = sq.generic_max_hp;
    }
    sq.home_terrain_idx = terrain_idx;
    sq.current_terrain_idx = terrain_idx;
    sq.target_terrain_idx = terrain_idx;
    sq.at_terrain = true;
    sq.pos_x = t.x;
    sq.pos_y = t.y;
    sq.sim_mode = t.sim_mode;

    for (uint32_t uid : sq.member_npc_uids) {
        if (uid > 0 && uid <= npcs_.size()) {
            npcs_[uid - 1].squad_id = sq.id;
            npcs_[uid - 1].current_terrain_idx = terrain_idx;
        }
    }

    squads_.push_back(std::move(sq));
    return squads_.back().id;
}

bool SkyLiveWorld::dispatch_squad_to_terrain(uint32_t squad_id, uint32_t dst_terrain_idx, SquadState new_state) {
    Squad* sq = find_squad_mut(squad_id);
    if (!sq || dst_terrain_idx >= terrains_.size()) return false;
    uint32_t src_road = road_graph_.nearest_node_index(sq->pos_x, sq->pos_y);
    if (sq->at_terrain && sq->current_terrain_idx < terrains_.size()) {
        src_road = terrains_[sq->current_terrain_idx].anchor_road_idx;
    }
    uint32_t dst_road = terrains_[dst_terrain_idx].anchor_road_idx;
    const auto& path = road_graph_.find_path(src_road, dst_road);
    if (path.empty()) return false;

    sq->target_terrain_idx = dst_terrain_idx;
    sq->state = new_state;
    sq->road_path = path;
    sq->path_idx = 0;
    sq->segment_progress = 0.0;
    sq->at_terrain = (src_road == dst_road && path.size() <= 1);
    return true;
}

int32_t SkyLiveWorld::find_terrain_index(std::string_view id_or_edid) const {
    auto it = terrain_id_to_idx_.find(std::string(id_or_edid));
    if (it != terrain_id_to_idx_.end()) return static_cast<int32_t>(it->second);
    for (const auto& t : terrains_) {
        if (t.name_ru == id_or_edid || t.name_en == id_or_edid) return static_cast<int32_t>(t.index);
    }
    return -1;
}

const NpcRecord* SkyLiveWorld::find_npc_by_uid(uint32_t uid) const {
    if (uid == 0 || uid > npcs_.size()) return nullptr;
    return &npcs_[uid - 1];
}

const NpcRecord* SkyLiveWorld::find_npc_by_edid_or_name(std::string_view query) const {
    for (const auto& n : npcs_) {
        if (n.editor_id == query || n.form_key == query || n.name_ru == query || n.name_en == query) {
            return &n;
        }
    }
    return nullptr;
}

Squad* SkyLiveWorld::find_squad_mut(uint32_t squad_id) {
    for (auto& s : squads_) {
        if (s.id == squad_id) return &s;
    }
    return nullptr;
}

const Squad* SkyLiveWorld::find_squad(uint32_t squad_id) const {
    for (const auto& s : squads_) {
        if (s.id == squad_id) return &s;
    }
    return nullptr;
}

double SkyLiveWorld::squad_speed_for(const Squad& sq, uint32_t node_a, uint32_t node_b) const {
    if (sq.is_dragon()) return config_.dragon_speed_per_tick;
    if (road_graph_.is_ferry_segment(node_a, node_b)) return config_.ferry_speed_per_tick;
    if (sq.type == SquadType::Carriage) return config_.carriage_speed_per_tick;
    if (sq.type == SquadType::TradeCaravan) return config_.caravan_speed_per_tick;
    if (sq.type == SquadType::HoldPatrol) return config_.patrol_speed_per_tick;
    return config_.foot_speed_per_tick;
}

uint32_t SkyLiveWorld::nearest_friendly_terrain(uint16_t faction_idx, double x, double y, bool prefer_settled) const {
    uint32_t best = 0;
    double best_d2 = std::numeric_limits<double>::max();
    for (const auto& t : terrains_) {
        if (prefer_settled && !is_settled_terrain_type(t.type)) continue;
        if (factions_.is_hostile(faction_idx, t.owner_faction_idx)) continue;
        double d2 = (x - t.x) * (x - t.x) + (y - t.y) * (y - t.y);
        if (d2 < best_d2) {
            best_d2 = d2;
            best = t.index;
        }
    }
    return best;
}

void SkyLiveWorld::refund_task_escrow(WorldTask& task) {
    if (!task.treasury_escrowed) return;
    if (task.issuer_terrain_idx < terrains_.size() && task.reward_gold > 0) {
        terrains_[task.issuer_terrain_idx].treasury_gold =
            std::min(50000, terrains_[task.issuer_terrain_idx].treasury_gold + task.reward_gold);
    }
    task.treasury_escrowed = false;
}

void SkyLiveWorld::mark_hostile_terrain_cleared(SmartTerrain& site) {
    site.cleared = true;
    site.threat_level = 0.05;
    if (site.respawn_ready_tick == 0 || site.respawn_ready_tick <= tick_) {
        uint32_t min_d = (site.type == TerrainType::DragonLair) ? config_.dragon_roost_respawn_min_days : config_.lair_respawn_min_days;
        uint32_t max_d = (site.type == TerrainType::DragonLair) ? config_.dragon_roost_respawn_max_days : config_.lair_respawn_max_days;
        uint32_t resp_days = static_cast<uint32_t>(rng_.range_int(static_cast<int32_t>(min_d), static_cast<int32_t>(max_d)));
        site.respawn_ready_tick = tick_ + static_cast<uint64_t>(resp_days) * config_.calendar.ticks_per_day();
    }
}

bool SkyLiveWorld::is_adventurer_squad(const Squad& sq) const {
    size_t alive_cnt = 0;
    size_t adv_cnt = 0;
    for (uint32_t uid : sq.member_npc_uids) {
        if (const auto* n = find_npc_by_uid(uid); n && n->alive) {
            ++alive_cnt;
            if (n->role == NpcRole::Adventurer) ++adv_cnt;
        }
    }
    return alive_cnt > 0 && adv_cnt * 2 >= alive_cnt;
}

bool SkyLiveWorld::try_launch_adventurer_expedition(Squad& sq, double my_power) {
    if (terrains_.empty() || sq.is_empty()) return false;
    uint32_t cur_tidx = sq.current_terrain_idx < terrains_.size() ? sq.current_terrain_idx : sq.home_terrain_idx;
    if (cur_tidx >= terrains_.size()) return false;
    const auto& cur = terrains_[cur_tidx];
    const uint32_t home_hub = resolve_economic_hub(cur_tidx, sq.home_terrain_idx);

    double total_lvl = 0.0;
    size_t alive_members = 0;
    for (uint32_t uid : sq.member_npc_uids) {
        if (const auto* n = find_npc_by_uid(uid); n && n->alive) {
            total_lvl += static_cast<double>(n->level);
            ++alive_members;
        }
    }
    const double avg_level = alive_members > 0 ? (total_lvl / static_cast<double>(alive_members)) : 1.0;

    std::vector<uint32_t> landmark_cands;
    std::vector<uint32_t> dungeon_cands;
    const bool allow_cross_sea = rng_.chance(0.15);

    for (const auto& t : terrains_) {
        if (t.index == cur_tidx) continue;
        if (!allow_cross_sea && t.is_solstheim != cur.is_solstheim) continue;

        if (t.type == TerrainType::Landmark) {
            if (t.goods_stock >= 8) landmark_cands.push_back(t.index);
        } else if (!t.cleared) {
            if ((t.type == TerrainType::BanditCamp || t.type == TerrainType::ForswornCamp) &&
                my_power >= 185.0 && avg_level >= 8.0) {
                dungeon_cands.push_back(t.index);
            } else if (t.type == TerrainType::NordicRuin && my_power >= 265.0 && avg_level >= 14.0) {
                dungeon_cands.push_back(t.index);
            } else if ((t.type == TerrainType::DwarvenRuin || t.type == TerrainType::VampireLair) &&
                       my_power >= 330.0 && avg_level >= 18.0) {
                dungeon_cands.push_back(t.index);
            }
        }
    }

    const std::vector<uint32_t>* pool = nullptr;
    if (!dungeon_cands.empty() && (landmark_cands.empty() || (my_power >= 180.0 && rng_.chance(0.70)) || rng_.chance(0.45))) {
        pool = &dungeon_cands;
    } else if (!landmark_cands.empty()) {
        pool = &landmark_cands;
    } else if (!dungeon_cands.empty()) {
        pool = &dungeon_cands;
    } else {
        return false;
    }

    uint32_t chosen_idx = (*pool)[0];
    double best_d2 = std::numeric_limits<double>::max();
    for (int s = 0; s < 12; ++s) {
        uint32_t cand = rng_.pick(*pool);
        double d2 = (cur.x - terrains_[cand].x) * (cur.x - terrains_[cand].x) +
                    (cur.y - terrains_[cand].y) * (cur.y - terrains_[cand].y);
        if (d2 < best_d2) {
            best_d2 = d2;
            chosen_idx = cand;
        }
    }

    sq.home_terrain_idx = home_hub;
    sq.loot_goods = 0;
    return dispatch_squad_to_terrain(sq.id, chosen_idx, SquadState::Exploring);
}

int32_t SkyLiveWorld::sell_expedition_haul_at_terrain(SmartTerrain& market, int32_t goods_units, uint32_t seller_uid) {
    if (goods_units <= 0) return 0;
    int32_t remaining = goods_units * 9;
    int32_t total_paid = 0;

    for (const auto& rs : market.role_slots) {
        if (rs.role != NpcRole::Merchant && rs.role != NpcRole::CourtMage &&
            rs.role != NpcRole::Blacksmith && rs.role != NpcRole::Innkeeper) {
            continue;
        }
        for (uint32_t uid : rs.holder_uids) {
            if (remaining <= 0) break;
            if (uid == 0 || uid > npcs_.size() || uid == seller_uid) continue;
            NpcRecord& buyer = npcs_[uid - 1];
            if (!buyer.alive || buyer.gold <= 75) continue;
            int32_t take = std::min(remaining, buyer.gold - 55);
            if (take > 0) {
                buyer.gold -= take;
                total_paid += take;
                remaining -= take;
            }
        }
        if (remaining <= 0) break;
    }

    if (remaining > 0 && market.treasury_gold > 260) {
        int32_t tbuy = std::min(remaining, market.treasury_gold - 260);
        market.treasury_gold -= tbuy;
        total_paid += tbuy;
    }

    market.goods_stock = std::min(600, market.goods_stock + goods_units);
    market.prosperity = std::min(100, market.prosperity + 1);
    return total_paid;
}

uint32_t SkyLiveWorld::find_hold_capital_index(uint16_t hold_faction_idx) const {
    for (const auto& t : terrains_) {
        if (t.type == TerrainType::City && t.hold_faction_idx == hold_faction_idx) {
            return t.index;
        }
    }
    return std::numeric_limits<uint32_t>::max();
}

uint32_t SkyLiveWorld::resolve_economic_hub(uint32_t terrain_idx, uint32_t home_terrain_idx) const {
    if (terrain_idx < terrains_.size() && is_settled_terrain_type(terrains_[terrain_idx].type)) {
        return terrain_idx;
    }
    if (home_terrain_idx < terrains_.size() && is_settled_terrain_type(terrains_[home_terrain_idx].type)) {
        return home_terrain_idx;
    }
    return terrain_idx < terrains_.size() ? terrain_idx : 0U;
}

SkyLiveWorld::LocalServiceDir SkyLiveWorld::build_local_service_dir() const {
    LocalServiceDir dir;
    dir.at_terrain.resize(terrains_.size());
    for (const auto& n : npcs_) {
        if (!n.alive || n.current_terrain_idx >= terrains_.size()) continue;
        dir.at_terrain[n.current_terrain_idx].push_back(n.uid);
    }
    return dir;
}

void SkyLiveWorld::pay_service(
    uint32_t cur_tidx,
    uint32_t home_tidx,
    uint32_t buyer_uid,
    int32_t amount,
    std::initializer_list<NpcRole> roles,
    const LocalServiceDir* dir
) {
    if (amount <= 0 || terrains_.empty()) return;

    auto find_best_in_dir = [&](uint32_t tidx, NpcRole r) -> NpcRecord* {
        if (!dir || tidx >= dir->at_terrain.size()) return nullptr;
        NpcRecord* best = nullptr;
        for (uint32_t uid : dir->at_terrain[tidx]) {
            NpcRecord& cand = npcs_[uid - 1];
            if (!cand.alive || cand.uid == buyer_uid || cand.role != r) continue;
            if (!best || cand.gold < best->gold) best = &cand;
        }
        return best;
    };

    auto find_best_in_slots = [&](uint32_t tidx, NpcRole r) -> NpcRecord* {
        if (tidx >= terrains_.size()) return nullptr;
        NpcRecord* best = nullptr;
        for (const auto& rs : terrains_[tidx].role_slots) {
            if (rs.role != r) continue;
            for (uint32_t uid : rs.holder_uids) {
                if (uid == 0 || uid > npcs_.size() || uid == buyer_uid) continue;
                NpcRecord& cand = npcs_[uid - 1];
                if (!cand.alive) continue;
                if (!best || cand.gold < best->gold) best = &cand;
            }
        }
        return best;
    };

    for (NpcRole r : roles) {
        if (NpcRecord* rec = dir ? find_best_in_dir(cur_tidx, r) : find_best_in_slots(cur_tidx, r)) {
            rec->gold += amount;
            return;
        }
    }
    if (home_tidx != cur_tidx) {
        for (NpcRole r : roles) {
            if (NpcRecord* rec = dir ? find_best_in_dir(home_tidx, r) : find_best_in_slots(home_tidx, r)) {
                rec->gold += amount;
                return;
            }
        }
    }

    uint32_t hub = resolve_economic_hub(cur_tidx, home_tidx);
    if (hub < terrains_.size()) {
        terrains_[hub].treasury_gold = std::min(50000, terrains_[hub].treasury_gold + amount);
    }
}

void SkyLiveWorld::step_tick() {
    ++tick_;
    advance_squads();
    check_road_encounters();
    check_terrain_encounters();

    const uint32_t tph = std::max(1U, config_.calendar.ticks_per_hour);
    const uint32_t tpd = std::max(1U, config_.calendar.ticks_per_day());

    if (tick_ % (static_cast<uint64_t>(config_.bidding_interval_hours) * tph) == 0) {
        run_hourly_task_bidding();
    }
    if (tick_ % (static_cast<uint64_t>(config_.raid_check_interval_hours) * tph) == 0) {
        run_task_generation();
        run_ecology_and_raids();
    }

    const uint32_t cur_day = static_cast<uint32_t>(tick_ / tpd);
    if (cur_day > last_processed_day_) {
        last_processed_day_ = cur_day;
        run_daily_cycle();
    }
}

void SkyLiveWorld::step_days(uint32_t days) {
    const uint64_t total_ticks = static_cast<uint64_t>(days) * config_.calendar.ticks_per_day();
    for (uint64_t i = 0; i < total_ticks; ++i) {
        step_tick();
    }
}

void SkyLiveWorld::run_worldgen(uint32_t years, uint64_t seed) {
    rng_.reseed(seed);
    const uint64_t total_ticks = static_cast<uint64_t>(years) * config_.calendar.ticks_per_year();
    for (uint64_t i = 0; i < total_ticks; ++i) {
        step_tick();
    }
}

void SkyLiveWorld::advance_squads() {
    for (size_t i = 0; i < squads_.size(); ++i) {
        Squad& sq = squads_[i];
        if (sq.state == SquadState::Disbanded || sq.is_empty()) continue;
        if (sq.sim_mode == SimMode::Online) continue;

        if (sq.state == SquadState::Resting) {
            if (tick_ >= sq.rest_until_tick) {
                sq.state = SquadState::Idle;
            }
            continue;
        }
        if (sq.state == SquadState::Idle) continue;
        if (sq.at_terrain && sq.current_terrain_idx == sq.target_terrain_idx) {
            handle_squad_arrival(sq);
            continue;
        }
        if (sq.road_path.empty()) {
            sq.at_terrain = true;
            sq.state = SquadState::Idle;
            continue;
        }

        sq.at_terrain = false;
        if (sq.path_idx + 1 >= sq.road_path.size()) {
            const auto& dest = terrains_[sq.target_terrain_idx];
            sq.pos_x = dest.x;
            sq.pos_y = dest.y;
            sq.current_terrain_idx = dest.index;
            sq.at_terrain = true;
            for (uint32_t uid : sq.member_npc_uids) {
                if (uid > 0 && uid <= npcs_.size()) npcs_[uid - 1].current_terrain_idx = dest.index;
            }
            for (uint32_t uid : sq.passenger_npc_uids) {
                if (uid > 0 && uid <= npcs_.size()) npcs_[uid - 1].current_terrain_idx = dest.index;
            }
            handle_squad_arrival(sq);
            continue;
        }

        uint32_t na = sq.road_path[sq.path_idx];
        uint32_t nb = sq.road_path[sq.path_idx + 1];
        double rem_move = squad_speed_for(sq, na, nb);

        while (rem_move > 0.0 && sq.path_idx + 1 < sq.road_path.size()) {
            na = sq.road_path[sq.path_idx];
            nb = sq.road_path[sq.path_idx + 1];
            const auto& node_a = road_graph_.node(na);
            const auto& node_b = road_graph_.node(nb);
            double seg_len = std::max(1.0, std::hypot(node_b.x - node_a.x, node_b.y - node_a.y));
            double left_on_seg = seg_len * (1.0 - sq.segment_progress);
            if (rem_move >= left_on_seg) {
                rem_move -= left_on_seg;
                ++sq.path_idx;
                sq.segment_progress = 0.0;
                sq.pos_x = node_b.x;
                sq.pos_y = node_b.y;
            } else {
                sq.segment_progress += rem_move / seg_len;
                sq.pos_x = node_a.x + (node_b.x - node_a.x) * sq.segment_progress;
                sq.pos_y = node_a.y + (node_b.y - node_a.y) * sq.segment_progress;
                rem_move = 0.0;
            }
        }

        if (sq.path_idx + 1 >= sq.road_path.size()) {
            const auto& dest = terrains_[sq.target_terrain_idx];
            sq.pos_x = dest.x;
            sq.pos_y = dest.y;
            sq.current_terrain_idx = dest.index;
            sq.at_terrain = true;
            for (uint32_t uid : sq.member_npc_uids) {
                if (uid > 0 && uid <= npcs_.size()) npcs_[uid - 1].current_terrain_idx = dest.index;
            }
            for (uint32_t uid : sq.passenger_npc_uids) {
                if (uid > 0 && uid <= npcs_.size()) npcs_[uid - 1].current_terrain_idx = dest.index;
            }
            handle_squad_arrival(sq);
        }
    }
}

void SkyLiveWorld::settle_migrant_at_terrain(uint32_t npc_uid, uint32_t terrain_idx) {
    if (npc_uid == 0 || npc_uid > npcs_.size() || terrain_idx >= terrains_.size()) return;
    NpcRecord& m = npcs_[npc_uid - 1];
    if (!m.alive) return;
    SmartTerrain& dest = terrains_[terrain_idx];

    m.home_terrain_idx = terrain_idx;
    m.current_terrain_idx = terrain_idx;
    m.faction_idx = dest.hold_faction_idx;
    m.squad_id = 0;

    bool slotted = false;
    for (auto& rs : dest.role_slots) {
        if (rs.role == m.role && rs.vacant_count() > 0) {
            rs.holder_uids.push_back(m.uid);
            slotted = true;
            break;
        }
    }
    if (!slotted) {
        if (m.role != NpcRole::Adventurer && m.role != NpcRole::Mercenary) {
            for (auto& rs : dest.role_slots) {
                if (dest.is_solstheim && rs.role == NpcRole::CarriageDriver) continue;
                if (rs.vacant_count() > 0) {
                    rs.holder_uids.push_back(m.uid);
                    m.role = rs.role;
                    slotted = true;
                    break;
                }
            }
            if (!slotted && m.role == NpcRole::CarriageDriver) {
                m.role = NpcRole::Mercenary;
            }
        }
    }
    m.record_life_event(tick_, std::format("Добрался(лась) до места «{}» и обосновался(лась) там как {}",
                                           dest.name_ru, to_ru_string(m.role)));

    if (m.role == NpcRole::CarriageDriver) {
        spawn_squad(std::format("Повозка: {}", m.name_ru), m.faction_idx,
                    SquadType::Carriage, terrain_idx, {m.uid}, 0, m.gear_tier, m.level);
    } else if (m.role == NpcRole::Mercenary || m.role == NpcRole::Adventurer) {
        Squad* joined = nullptr;
        const SquadType desired_type = (m.role == NpcRole::Adventurer) ? SquadType::NamedParty : SquadType::MercenaryCompany;
        for (auto& sq : squads_) {
            if (sq.state != SquadState::Idle || sq.current_terrain_idx != terrain_idx) continue;
            if (sq.type != desired_type) continue;
            if (factions_.is_hostile(sq.faction_idx, m.faction_idx)) continue;
            size_t living = 0;
            for (uint32_t uid : sq.member_npc_uids) {
                if (uid > 0 && uid <= npcs_.size() && npcs_[uid - 1].alive) ++living;
            }
            if (living > 0 && living < 3) {
                joined = &sq;
                break;
            }
        }
        if (joined != nullptr) {
            joined->member_npc_uids.push_back(m.uid);
            m.squad_id = joined->id;
        } else {
            const std::string title = (m.role == NpcRole::Adventurer)
                                          ? std::format("Искатель {}", m.name_ru)
                                          : std::format("Наёмник {}", m.name_ru);
            spawn_squad(title, m.faction_idx, desired_type, terrain_idx, {m.uid}, 0, m.gear_tier, m.level);
        }
    } else if (dest.garrison_squad_id != 0) {
        if (auto* gar = find_squad_mut(dest.garrison_squad_id)) {
            gar->member_npc_uids.push_back(m.uid);
            m.squad_id = gar->id;
        }
    }
}

void SkyLiveWorld::handle_squad_arrival(Squad& sq) {
    const uint32_t tidx = sq.current_terrain_idx;
    if (tidx >= terrains_.size()) {
        sq.state = SquadState::Idle;
        return;
    }
    SmartTerrain& dest = terrains_[tidx];
    spread_rumors_from_squad(sq, tidx);

    if (sq.state == SquadState::Fleeing) {
        if (sq.type == SquadType::Carriage && !sq.passenger_npc_uids.empty()) {
            for (uint32_t puid : sq.passenger_npc_uids) {
                settle_migrant_at_terrain(puid, tidx);
            }
            sq.passenger_npc_uids.clear();
        }
        sq.state = SquadState::Resting;
        sq.rest_until_tick = tick_ + config_.calendar.ticks_per_day();
        return;
    }

    if (sq.type == SquadType::MigrantGroup) {
        for (uint32_t uid : sq.member_npc_uids) {
            settle_migrant_at_terrain(uid, tidx);
        }
        sq.member_npc_uids.clear();
        sq.state = SquadState::Disbanded;
        return;
    }

    if (sq.type == SquadType::Carriage) {
        if (!sq.passenger_npc_uids.empty()) {
            for (uint32_t puid : sq.passenger_npc_uids) {
                settle_migrant_at_terrain(puid, tidx);
            }
            sq.passenger_npc_uids.clear();
        }
        for (uint32_t uid : sq.member_npc_uids) {
            if (uid > 0 && uid <= npcs_.size()) {
                npcs_[uid - 1].gain_xp(18U, config_.max_npc_level, tick_);
            }
        }
        sq.state = SquadState::Resting;
        sq.rest_until_tick = tick_ + config_.calendar.ticks_per_hour * 6;
        return;
    }

    if (sq.type == SquadType::TradeCaravan) {
        if (tidx != sq.home_terrain_idx) {
            int32_t want = 35 + std::min(dest.goods_stock, 20) * config_.caravan_profit_per_unit / 4;
            int32_t paid = std::clamp(std::min(want, dest.treasury_gold - 40), 0, want);
            dest.treasury_gold -= paid;
            dest.goods_stock += 12;
            dest.food_stock += 8;
            dest.prosperity = std::min(100, dest.prosperity + 1);
            sq.loot_gold += paid;
            dispatch_squad_to_terrain(sq.id, sq.home_terrain_idx, SquadState::Traveling);
        } else {
            int32_t total = sq.loot_gold;
            int32_t half = total / 2;
            sq.loot_gold = 0;
            std::vector<NpcRecord*> earners;
            for (const auto& rs : dest.role_slots) {
                if (rs.role == NpcRole::Farmer || rs.role == NpcRole::Miner || rs.role == NpcRole::Merchant) {
                    for (uint32_t uid : rs.holder_uids) {
                        if (uid > 0 && uid <= npcs_.size() && npcs_[uid - 1].alive) {
                            earners.push_back(&npcs_[uid - 1]);
                        }
                    }
                }
            }
            if (!earners.empty() && half > 0) {
                int32_t share = half / static_cast<int32_t>(earners.size());
                int32_t rem = half - share * static_cast<int32_t>(earners.size());
                for (NpcRecord* ep : earners) ep->gold += share;
                dest.treasury_gold = std::min(50000, dest.treasury_gold + (total - half) + rem);
            } else {
                dest.treasury_gold = std::min(50000, dest.treasury_gold + total);
            }
            sq.state = SquadState::Disbanded;
        }
        return;
    }

    if (sq.type == SquadType::HoldPatrol) {
        if (tidx != sq.home_terrain_idx) {
            dest.threat_level = std::max(0.05, dest.threat_level - 0.18);
            dispatch_squad_to_terrain(sq.id, sq.home_terrain_idx, SquadState::Traveling);
        } else {
            if (sq.loot_gold > 0) {
                dest.treasury_gold = std::min(50000, dest.treasury_gold + sq.loot_gold);
                sq.loot_gold = 0;
            }
            sq.state = SquadState::Idle;
        }
        return;
    }

    if (sq.state == SquadState::Raiding) {
        if (tidx != sq.home_terrain_idx) {
            // Check if garrison defends; if empty/cleared, plunder and return home
            Squad* gar = find_squad_mut(dest.garrison_squad_id);
            if (gar && !gar->is_empty() && factions_.is_hostile(sq.faction_idx, gar->faction_idx)) {
                auto out = OfflineCombatResolver::resolve(sq, *gar, &dest, npcs_, config_, rng_, tick_);
                process_battle_outcome(sq, *gar, &dest, out);
            } else {
                int32_t plunder = std::min(dest.treasury_gold / 4, 85);
                dest.treasury_gold -= plunder;
                dest.food_stock = std::max(0, dest.food_stock - 10);
                sq.loot_gold += plunder;
            }
            if (!sq.is_empty() && sq.state != SquadState::Disbanded && sq.state != SquadState::Fleeing) {
                dispatch_squad_to_terrain(sq.id, sq.home_terrain_idx, SquadState::Traveling);
            }
        } else {
            if (sq.loot_gold > 0) {
                dest.treasury_gold = std::min(50000, dest.treasury_gold + sq.loot_gold);
                sq.loot_gold = 0;
            }
            sq.state = SquadState::Disbanded;
        }
        return;
    }

    if (sq.state == SquadState::Exploring) {
        if (tidx != sq.home_terrain_idx) {
            if (is_hostile_terrain_type(dest.type)) {
                Squad* gar = find_squad_mut(dest.garrison_squad_id);
                if (gar && !gar->is_empty() && gar->faction_idx != sq.faction_idx) {
                    auto out = OfflineCombatResolver::resolve(sq, *gar, &dest, npcs_, config_, rng_, tick_);
                    process_battle_outcome(sq, *gar, &dest, out);
                    if (out.winner_squad_id != sq.id || sq.is_empty()) {
                        return;
                    }
                }
                int32_t haul = rng_.range_int(6, 14);
                uint32_t exp_xp = 35U;
                if (dest.type == TerrainType::DwarvenRuin) {
                    haul = rng_.range_int(14, 26);
                    exp_xp = 65U;
                } else if (dest.type == TerrainType::VampireLair) {
                    haul = rng_.range_int(10, 20);
                    exp_xp = 55U;
                } else if (dest.type == TerrainType::NordicRuin) {
                    haul = rng_.range_int(8, 18);
                    exp_xp = 45U;
                }
                sq.loot_goods += haul;
                if (!dest.cleared && (!gar || gar->is_empty())) {
                    mark_hostile_terrain_cleared(dest);
                }

                std::vector<NpcRecord*> living_exp;
                for (uint32_t uid : sq.member_npc_uids) {
                    if (uid > 0 && uid <= npcs_.size() && npcs_[uid - 1].alive) {
                        living_exp.push_back(&npcs_[uid - 1]);
                    }
                }
                if (!living_exp.empty()) {
                    ++expeditions_completed_;
                    if (rng_.chance(0.30)) {
                        NpcRecord* finder = rng_.pick(living_exp);
                        if (finder->gear_tier < 4) {
                            ++finder->gear_tier;
                            finder->record_life_event(tick_, std::format("Нашёл(ла) древнее снаряжение в «{}»", dest.name_ru));
                        }
                    }
                    for (NpcRecord* mp : living_exp) {
                        ++mp->expeditions_completed;
                        mp->fame += 12;
                        mp->gain_xp(exp_xp, config_.max_npc_level, tick_);
                        mp->record_life_event(tick_, std::format("Исследовал(а) «{}» и добыл(а) древние трофеи", dest.name_ru));
                    }
                }
                if (dest.type == TerrainType::DwarvenRuin || dest.type == TerrainType::VampireLair ||
                    (dest.type == TerrainType::NordicRuin && dest.cleared)) {
                    emit_rumor(
                        tidx,
                        2,
                        std::format("Отряд «{}» совершил вылазку в «{}» и вынес добычу!", sq.name_ru, dest.name_ru),
                        EventKind::DungeonExplored,
                        sq.member_npc_uids
                    );
                }
                dispatch_squad_to_terrain(sq.id, sq.home_terrain_idx, SquadState::Exploring);
            } else {
                int32_t found_goods = rng_.range_int(4, 10);
                sq.loot_goods += found_goods;
                dest.goods_stock = std::max(0, dest.goods_stock - 4);

                std::vector<NpcRecord*> living_exp;
                for (uint32_t uid : sq.member_npc_uids) {
                    if (uid > 0 && uid <= npcs_.size() && npcs_[uid - 1].alive) {
                        living_exp.push_back(&npcs_[uid - 1]);
                    }
                }
                if (!living_exp.empty() && rng_.chance(0.25)) {
                    NpcRecord* hurt = rng_.pick(living_exp);
                    hurt->hp = std::max(15.0, hurt->hp - rng_.range_double(12.0, 32.0));
                }
                if (rng_.chance(0.25) && dest.treasury_gold > 25) {
                    int32_t pouch = std::min(dest.treasury_gold - 20, rng_.range_int(10, 26));
                    dest.treasury_gold -= pouch;
                    sq.loot_gold += pouch;
                }
                if (!living_exp.empty()) {
                    ++expeditions_completed_;
                    for (NpcRecord* mp : living_exp) {
                        ++mp->expeditions_completed;
                        mp->fame += 6;
                        mp->gain_xp(28U, config_.max_npc_level, tick_);
                        mp->record_life_event(tick_, std::format("Исследовал(а) урочище «{}» и собрал(а) находки", dest.name_ru));
                    }
                }
                dispatch_squad_to_terrain(sq.id, sq.home_terrain_idx, SquadState::Exploring);
            }
        } else {
            uint32_t seller_uid = 0;
            std::vector<NpcRecord*> living_exp;
            for (uint32_t uid : sq.member_npc_uids) {
                if (uid > 0 && uid <= npcs_.size() && npcs_[uid - 1].alive) {
                    if (seller_uid == 0) seller_uid = uid;
                    living_exp.push_back(&npcs_[uid - 1]);
                }
            }
            int32_t proceeds = sell_expedition_haul_at_terrain(dest, sq.loot_goods, seller_uid);
            int32_t total_gold = proceeds + sq.loot_gold;
            sq.loot_goods = 0;
            sq.loot_gold = 0;

            if (!living_exp.empty() && total_gold > 0) {
                const int32_t count = static_cast<int32_t>(living_exp.size());
                const int32_t share = total_gold / count;
                const int32_t rem = total_gold - share * count;
                if (rem > 0) {
                    dest.treasury_gold = std::min(50000, dest.treasury_gold + rem);
                }
                for (NpcRecord* mp : living_exp) {
                    mp->gold += share;
                    if (share >= 25) {
                        mp->record_life_event(tick_, std::format("Продал(а) трофеи из экспедиции в «{}» на {} зол.", dest.name_ru, share));
                    }
                    if (mp->debt_gold > 0 && mp->gold >= mp->debt_gold + 15) {
                        int32_t paid = mp->debt_gold;
                        mp->gold -= paid;
                        mp->debt_gold = 0;
                        if (mp->creditor_uid > 0 && mp->creditor_uid <= npcs_.size() && npcs_[mp->creditor_uid - 1].alive) {
                            npcs_[mp->creditor_uid - 1].gold += paid;
                        } else {
                            dest.treasury_gold = std::min(50000, dest.treasury_gold + paid);
                        }
                        mp->creditor_uid = 0;
                        mp->record_life_event(tick_, std::format("Погасил(а) долг {} зол. после экспедиции", paid));
                    }
                }
            } else if (total_gold > 0) {
                dest.treasury_gold = std::min(50000, dest.treasury_gold + total_gold);
            }
            sq.state = SquadState::Resting;
            sq.rest_until_tick = tick_ + config_.calendar.ticks_per_day();
        }
        return;
    }

    if (sq.state == SquadState::ExecutingTask && sq.active_task_id != 0) {
        WorldTask* task = task_board_.find_mut(sq.active_task_id);
        if (!task || task->status != TaskStatus::Claimed) {
            sq.active_task_id = 0;
            sq.state = SquadState::Idle;
            return;
        }
        if (!task->phase_returning) {
            // Arrived at target site!
            bool step_ok = true;
            if (task->type == TaskType::ClearCamp || task->type == TaskType::DragonHunt || task->type == TaskType::RetakeFort) {
                Squad* target_gar = find_squad_mut(dest.garrison_squad_id);
                if (target_gar && !target_gar->is_empty() && target_gar->faction_idx != sq.faction_idx) {
                    auto out = OfflineCombatResolver::resolve(sq, *target_gar, &dest, npcs_, config_, rng_, tick_);
                    process_battle_outcome(sq, *target_gar, &dest, out);
                    step_ok = (out.winner_squad_id == sq.id && !sq.is_empty());
                } else if (is_hostile_terrain_type(dest.type)) {
                    mark_hostile_terrain_cleared(dest);
                } else {
                    dest.cleared = true;
                    dest.threat_level = 0.05;
                }
            } else if (task->type == TaskType::BountyManhunt && task->target_npc_uid != 0) {
                const NpcRecord* tgt = find_npc_by_uid(task->target_npc_uid);
                if (tgt && tgt->alive && tgt->squad_id != 0) {
                    if (Squad* tsq = find_squad_mut(tgt->squad_id); tsq && !tsq->is_empty()) {
                        auto out = OfflineCombatResolver::resolve(sq, *tsq, &dest, npcs_, config_, rng_, tick_);
                        process_battle_outcome(sq, *tsq, &dest, out);
                        step_ok = (out.winner_squad_id == sq.id && !sq.is_empty());
                    }
                }
            } else {
                // SupplyRun / TradeDelivery / PatrolRoad / EscortCaravan
                dest.food_stock += 18;
                dest.goods_stock += 12;
                dest.threat_level = std::max(0.05, dest.threat_level - 0.12);
            }

            if (step_ok && !sq.is_empty()) {
                task->phase_returning = true;
                dispatch_squad_to_terrain(sq.id, task->issuer_terrain_idx, SquadState::ExecutingTask);
            } else {
                if (task->status == TaskStatus::Claimed) {
                    task->status = TaskStatus::Failed;
                    task_board_.increment_failed();
                }
                refund_task_escrow(*task);
                sq.active_task_id = 0;
                if (sq.is_empty()) sq.state = SquadState::Disbanded;
            }
        } else {
            // Returned to issuer to claim reward!
            task->status = TaskStatus::Completed;
            task->completed_tick = tick_;
            task_board_.increment_completed();

            std::vector<NpcRecord*> living_members;
            living_members.reserve(sq.member_npc_uids.size());
            for (uint32_t uid : sq.member_npc_uids) {
                if (uid > 0 && uid <= npcs_.size() && npcs_[uid - 1].alive) {
                    living_members.push_back(&npcs_[uid - 1]);
                }
            }

            std::string leader_name = sq.name_ru;
            if (!living_members.empty()) {
                const int32_t count = static_cast<int32_t>(living_members.size());
                const int32_t share = task->reward_gold / count;
                const int32_t rem = task->reward_gold - share * count;
                if (task->treasury_escrowed && rem > 0 && task->issuer_terrain_idx < terrains_.size()) {
                    terrains_[task->issuer_terrain_idx].treasury_gold =
                        std::min(50000, terrains_[task->issuer_terrain_idx].treasury_gold + rem);
                }
                task->treasury_escrowed = false;

                const uint32_t task_xp = static_cast<uint32_t>(std::max(15.0, std::round(task->difficulty * config_.xp_per_contract_difficulty)));
                leader_name = living_members[0]->name_ru;
                for (NpcRecord* mp : living_members) {
                    NpcRecord& m = *mp;
                    m.gold += share;
                    m.fame += 18;
                    ++m.completed_contracts;
                    m.record_life_event(tick_, std::format("Выполнил(а) контракт «{}» и получил(а) {} зол.", task->title_ru, share));
                    m.gain_xp(task_xp, config_.max_npc_level, tick_);
                    // Repay debt immediately if carrying enough gold
                    if (m.debt_gold > 0 && m.gold >= m.debt_gold + 15) {
                        int32_t paid = m.debt_gold;
                        m.gold -= paid;
                        m.debt_gold = 0;
                        if (m.creditor_uid > 0 && m.creditor_uid <= npcs_.size() && npcs_[m.creditor_uid - 1].alive) {
                            npcs_[m.creditor_uid - 1].gold += paid;
                        } else if (tidx < terrains_.size()) {
                            terrains_[tidx].treasury_gold = std::min(50000, terrains_[tidx].treasury_gold + paid);
                        }
                        m.creditor_uid = 0;
                        m.record_life_event(tick_, std::format("Погасил(а) долг {} зол. после контракта", paid));
                    }
                }
            } else {
                // Generic patrol / garrison: return escrowed reward back to issuer treasury
                refund_task_escrow(*task);
            }

            emit_rumor(
                tidx,
                2,
                std::format("{} завершил(а) контракт «{}» (награда {} зол.)", leader_name, task->title_ru, task->reward_gold),
                EventKind::ContractCompleted,
                sq.member_npc_uids
            );

            sq.active_task_id = 0;
            sq.state = SquadState::Resting;
            sq.rest_until_tick = tick_ + config_.calendar.ticks_per_hour * 8;
        }
        return;
    }

    sq.state = SquadState::Idle;
}

void SkyLiveWorld::check_road_encounters() {
    const size_t n_nodes = road_graph_.node_count();
    if (n_nodes == 0) return;

    // Flat per-node bucket tracking first active traveling squad index for O(S + N) collision check
    static thread_local std::vector<int32_t> bucket;
    bucket.assign(n_nodes, -1);

    for (size_t i = 0; i < squads_.size(); ++i) {
        Squad& s1 = squads_[i];
        if (s1.sim_mode == SimMode::Online || s1.at_terrain || s1.state == SquadState::Disbanded ||
            s1.state == SquadState::Fleeing || s1.state == SquadState::Idle || s1.is_empty()) {
            continue;
        }
        if (s1.path_idx >= s1.road_path.size()) continue;
        const uint32_t rnode = s1.road_path[s1.path_idx];
        if (rnode >= n_nodes) continue;

        int32_t prev = bucket[rnode];
        if (prev < 0) {
            bucket[rnode] = static_cast<int32_t>(i);
            continue;
        }
        Squad& s2 = squads_[static_cast<size_t>(prev)];
        if (s2.sim_mode == SimMode::Online || s2.state == SquadState::Disbanded || s2.is_empty()) continue;
        if (!factions_.is_hostile(s1.faction_idx, s2.faction_idx)) continue;

        double dist = std::hypot(s1.pos_x - s2.pos_x, s1.pos_y - s2.pos_y);
        if (dist > 3200.0) continue;

        auto out = OfflineCombatResolver::resolve(s1, s2, nullptr, npcs_, config_, rng_, tick_);
        process_battle_outcome(s1, s2, nullptr, out);
    }
}

void SkyLiveWorld::check_terrain_encounters() {
    // Only check active mobile hostile squads arriving on an enemy terrain not already handled via arrival
    // (Most terrain battles happen cleanly in handle_squad_arrival!)
}

void SkyLiveWorld::apply_npc_death(NpcRecord& npc, uint32_t killer_uid, const std::string& killer_desc_ru, uint32_t terrain_idx) {
    npc.alive = false;
    npc.hp = 0.0;
    npc.death_info = DeathInfo{true, tick_, killer_uid, killer_desc_ru, terrain_idx};
    npc.squad_id = 0;

    if (npc.is_migrant && npc.migrant_slot_id >= 0) {
        migration_.release_slot(static_cast<uint32_t>(npc.migrant_slot_id));
    }
    migration_.notify_named_death();

    if (terrain_idx < terrains_.size()) {
        auto& terr = terrains_[terrain_idx];
        for (auto& rs : terr.role_slots) {
            std::erase(rs.holder_uids, npc.uid);
        }
    }
    if (npc.home_terrain_idx < terrains_.size()) {
        auto& hterr = terrains_[npc.home_terrain_idx];
        bool held_critical = false;
        for (auto& rs : hterr.role_slots) {
            if (std::erase(rs.holder_uids, npc.uid) > 0 && is_critical_succession_role(rs.role)) {
                held_critical = true;
            }
        }
        if (held_critical || is_critical_succession_role(npc.role)) {
            handle_role_succession(hterr, npc.role, npc.uid);
        }
    }
}

void SkyLiveWorld::handle_role_succession(SmartTerrain& terrain, NpcRole lost_role, uint32_t deceased_uid) {
    if (!is_settled_terrain_type(terrain.type)) return;
    // Find an eligible living citizen/deputy at the same terrain to promote
    uint32_t candidate_uid = 0;
    for (const auto& n : npcs_) {
        if (!n.alive || n.uid == deceased_uid || n.current_terrain_idx != terrain.index) continue;
        if (lost_role == NpcRole::JarlRuler && (n.role == NpcRole::Steward || n.role == NpcRole::GuardCaptain)) {
            candidate_uid = n.uid;
            break;
        }
        if (n.role == NpcRole::Citizen || n.role == NpcRole::Farmer || n.role == NpcRole::Miner) {
            candidate_uid = n.uid;
            if (rng_.chance(0.4)) break;
        }
    }
    if (candidate_uid == 0) return;

    NpcRecord& successor = npcs_[candidate_uid - 1];
    // Free previous slot if any
    for (auto& rs : terrain.role_slots) {
        std::erase(rs.holder_uids, candidate_uid);
    }
    successor.role = lost_role;
    for (auto& rs : terrain.role_slots) {
        if (rs.role == lost_role && rs.vacant_count() > 0) {
            rs.holder_uids.push_back(candidate_uid);
            break;
        }
    }
    successor.fame += 15;
    ++role_successions_;
    if (lost_role == NpcRole::CarriageDriver) {
        successor.archetype = CombatArchetype::Warrior;
        spawn_squad(std::format("Повозка: {}", successor.name_ru), successor.faction_idx,
                    SquadType::Carriage, terrain.index, {successor.uid}, 0, successor.gear_tier, successor.level);
    }
    std::string msg = std::format("После гибели прежнего владельца {} занял(а) место {} в локации «{}»",
                                  successor.name_ru, to_ru_string(lost_role), terrain.name_ru);
    successor.record_life_event(tick_, msg);
    emit_rumor(terrain.index, 2, msg, EventKind::RoleSuccession, {deceased_uid, candidate_uid});
}

void SkyLiveWorld::process_battle_outcome(Squad& attacker, Squad& defender, SmartTerrain* site, const CombatOutcome& out) {
    if (!out.occurred) return;
    ++battles_fought_;

    uint32_t site_idx = site ? site->index : attacker.current_terrain_idx;
    if (site_idx >= terrains_.size()) site_idx = 0;

    // Process named NPC deaths (release migrant slots, trigger role successions, notify migration homeostasis)
    for (const auto& d : out.named_deaths) {
        if (d.victim_uid == 0 || d.victim_uid > npcs_.size()) continue;
        NpcRecord& v = npcs_[d.victim_uid - 1];
        if (v.is_migrant && v.migrant_slot_id >= 0) {
            migration_.release_slot(static_cast<uint32_t>(v.migrant_slot_id));
        }
        migration_.notify_named_death();
        v.squad_id = 0;

        if (v.home_terrain_idx < terrains_.size()) {
            auto& ht = terrains_[v.home_terrain_idx];
            for (auto& rs : ht.role_slots) {
                std::erase(rs.holder_uids, v.uid);
            }
            if (is_critical_succession_role(v.role)) {
                handle_role_succession(ht, v.role, v.uid);
            }
        }

        uint8_t imp = (v.role == NpcRole::JarlRuler || v.fame >= 40 || v.level >= 15) ? 3 : 2;
        emit_rumor(
            site_idx,
            imp,
            std::format("{} пал(а) в бою при «{}» от руки: {}", v.name_ru, terrains_[site_idx].name_ru, d.killer_desc_ru),
            EventKind::NpcDeath,
            d.killer_uid ? std::vector<uint32_t>{v.uid, d.killer_uid} : std::vector<uint32_t>{v.uid}
        );
    }

    // Emit BloodFeud rumors & optional BountyManhunt task funded by avenger + local treasury
    for (const auto& [av_uid, k_uid] : out.new_blood_feuds) {
        if (av_uid == 0 || av_uid > npcs_.size()) continue;
        NpcRecord& av_mut = npcs_[av_uid - 1];
        const NpcRecord* k = find_npc_by_uid(k_uid);
        if (!av_mut.alive || !k || task_board_.has_active_task_for_target(TaskType::BountyManhunt, k->current_terrain_idx, k->uid)) {
            continue;
        }
        uint32_t iss_idx = resolve_economic_hub(av_mut.home_terrain_idx, av_mut.current_terrain_idx);
        const int32_t desired = 140 + static_cast<int32_t>(k->level) * 6;
        const int32_t personal = std::min(desired / 2, std::max(0, av_mut.gold - 25));

        int32_t treasury_contrib = 0;
        uint32_t fund_tidx = iss_idx;
        if (terrains_[fund_tidx].treasury_gold > 60) {
            treasury_contrib = std::min(desired - personal, terrains_[fund_tidx].treasury_gold - 60);
        }
        if (personal + treasury_contrib < 50) {
            uint32_t cap_idx = find_hold_capital_index(terrains_[iss_idx].hold_faction_idx);
            if (cap_idx != std::numeric_limits<uint32_t>::max() && terrains_[cap_idx].treasury_gold > 120) {
                int32_t cap_avail = std::min(desired - personal, terrains_[cap_idx].treasury_gold - 120);
                if (cap_avail > treasury_contrib) {
                    fund_tidx = cap_idx;
                    treasury_contrib = cap_avail;
                }
            }
        }
        const int32_t funded = personal + treasury_contrib;
        if (funded < 50) continue;

        av_mut.gold -= personal;
        terrains_[fund_tidx].treasury_gold = std::min(50000, terrains_[fund_tidx].treasury_gold + personal);
        terrains_[fund_tidx].treasury_gold -= funded;

        uint64_t exp = tick_ + static_cast<uint64_t>(config_.task_expiry_days) * config_.calendar.ticks_per_day();
        task_board_.issue_task(
            TaskType::BountyManhunt,
            fund_tidx,
            k->current_terrain_idx,
            k->uid,
            av_mut.faction_idx,
            funded,
            1.0 + static_cast<double>(k->level) * 0.08,
            tick_,
            exp,
            std::format("Охота за головой: {}", k->name_ru),
            true
        );
        emit_rumor(
            fund_tidx,
            2,
            std::format("{} поклялся(лась) отомстить убийце по имени {}", av_mut.name_ru, k->name_ru),
            EventKind::BloodFeudBorn,
            {av_uid, k_uid}
        );
    }

    Squad& losers = (out.loser_squad_id == attacker.id) ? attacker : defender;
    Squad& winners = (out.winner_squad_id == attacker.id) ? attacker : defender;

    // Handle site clearing or capture if site garrison lost
    if (site != nullptr && losers.id == site->garrison_squad_id && out.loser_wiped) {
        if (is_hostile_terrain_type(site->type)) {
            mark_hostile_terrain_cleared(*site);
            if (site->treasury_gold > 0) {
                int32_t chest = site->treasury_gold;
                site->treasury_gold = 0;
                std::vector<NpcRecord*> living_w;
                for (uint32_t uid : winners.member_npc_uids) {
                    if (uid > 0 && uid <= npcs_.size() && npcs_[uid - 1].alive) {
                        living_w.push_back(&npcs_[uid - 1]);
                    }
                }
                if (!living_w.empty()) {
                    int32_t share = chest / static_cast<int32_t>(living_w.size());
                    int32_t rem = chest - share * static_cast<int32_t>(living_w.size());
                    for (NpcRecord* wp : living_w) wp->gold += share;
                    winners.loot_gold += rem;
                } else {
                    winners.loot_gold += chest;
                }
            }
            emit_rumor(
                site->index,
                site->type == TerrainType::DragonLair ? 3 : 2,
                std::format("Отряд «{}» зачистил локацию «{}»!", winners.name_ru, site->name_ru),
                EventKind::Battle,
                winners.member_npc_uids
            );
        } else if (site->type == TerrainType::Fort && winners.faction_idx != site->owner_faction_idx) {
            site->owner_faction_idx = winners.faction_idx;
            ++terrain_captures_;
            const std::string& fname = factions_.get(winners.faction_idx).name_ru;
            emit_rumor(
                site->index,
                3,
                std::format("«{}» перешёл под контроль фракции «{}» после штурма отрядом «{}»!", site->name_ru, fname, winners.name_ru),
                EventKind::TerrainCaptured,
                winners.member_npc_uids
            );
            site->garrison_squad_id = spawn_squad(
                std::format("Гарнизон: {}", site->name_ru),
                site->owner_faction_idx,
                SquadType::Garrison,
                site->index,
                {},
                std::max(3U, site->garrison_cap / 2),
                site->garrison_tier,
                static_cast<uint16_t>(rng_.range_int(config_.guard_level_min, config_.guard_level_max))
            );
        }
    }

    // If a Carriage lost its driver, surviving passengers continue on foot as a MigrantGroup
    if (losers.type == SquadType::Carriage && losers.member_npc_uids.empty() && !losers.passenger_npc_uids.empty()) {
        std::vector<uint32_t> alive_pax;
        for (uint32_t puid : losers.passenger_npc_uids) {
            if (puid > 0 && puid <= npcs_.size() && npcs_[puid - 1].alive) {
                alive_pax.push_back(puid);
            }
        }
        losers.passenger_npc_uids.clear();
        if (!alive_pax.empty()) {
            uint32_t fallback_dst = losers.target_terrain_idx < terrains_.size() ? losers.target_terrain_idx : 0U;
            uint32_t cur_nearest = 0U;
            double best_d2 = std::numeric_limits<double>::max();
            for (const auto& t : terrains_) {
                double d2 = (losers.pos_x - t.x) * (losers.pos_x - t.x) + (losers.pos_y - t.y) * (losers.pos_y - t.y);
                if (d2 < best_d2) {
                    best_d2 = d2;
                    cur_nearest = t.index;
                }
            }
            uint32_t mg = spawn_squad(
                "Пешие путники (после засады на повозку)",
                terrains_[fallback_dst].hold_faction_idx,
                SquadType::MigrantGroup,
                cur_nearest,
                std::move(alive_pax),
                0,
                1,
                2
            );
            dispatch_squad_to_terrain(mg, fallback_dst, SquadState::Traveling);
        }
    }

    // Fail & refund escrowed contract if defeated/routed squad had an active task
    if (losers.active_task_id != 0 && (losers.is_empty() || losers.id != (site ? site->garrison_squad_id : 0U))) {
        if (WorldTask* ft = task_board_.find_mut(losers.active_task_id)) {
            if (ft->status == TaskStatus::Claimed || ft->status == TaskStatus::Open) {
                ft->status = TaskStatus::Failed;
                task_board_.increment_failed();
            }
            refund_task_escrow(*ft);
        }
        losers.active_task_id = 0;
    }

    // Handle defeated squad state
    if (losers.is_empty()) {
        losers.state = SquadState::Disbanded;
    } else if (losers.id != (site ? site->garrison_squad_id : 0U)) {
        uint32_t safe_idx = nearest_friendly_terrain(losers.faction_idx, losers.pos_x, losers.pos_y, true);
        dispatch_squad_to_terrain(losers.id, safe_idx, SquadState::Fleeing);
    }

    if (out.named_deaths.empty() && (attacker.is_dragon() || defender.is_dragon())) {
        emit_rumor(
            site_idx,
            2,
            std::format("Ожесточённая схватка с драконом при «{}» завершилась победой «{}».", terrains_[site_idx].name_ru, winners.name_ru),
            EventKind::Battle,
            winners.member_npc_uids
        );
    }
}

void SkyLiveWorld::run_hourly_task_bidding() {
    auto open_tasks = task_board_.list_open_tasks(-1);

    for (size_t i = 0; i < squads_.size(); ++i) {
        Squad& sq = squads_[i];
        if (sq.sim_mode == SimMode::Online || sq.state != SquadState::Idle) continue;

        // Return idle Carriages back to their home hub when away from home
        if (sq.type == SquadType::Carriage) {
            if (sq.current_terrain_idx != sq.home_terrain_idx && rng_.chance(0.55)) {
                dispatch_squad_to_terrain(sq.id, sq.home_terrain_idx, SquadState::Traveling);
            }
            continue;
        }

        if (sq.type != SquadType::MercenaryCompany && sq.type != SquadType::NamedParty && sq.type != SquadType::HoldPatrol) {
            continue;
        }
        if (sq.is_empty()) continue;
        if (sq.type != SquadType::HoldPatrol && sq.member_npc_uids.empty()) continue;

        double my_power = OfflineCombatResolver::squad_power(sq, npcs_, nullptr, config_);
        double debt_boost = 1.0;
        bool any_wounded = false;
        for (uint32_t uid : sq.member_npc_uids) {
            if (const auto* n = find_npc_by_uid(uid); n && n->alive) {
                if (n->debt_gold > 0) debt_boost += 0.45;
                if (n->hp < 0.70 * n->max_hp) any_wounded = true;
            }
        }

        const bool adv_sq = is_adventurer_squad(sq);
        if (adv_sq && !any_wounded && sq.active_task_id == 0 && debt_boost == 1.0 && rng_.chance(0.22)) {
            if (try_launch_adventurer_expedition(sq, my_power)) continue;
        }

        if (open_tasks.empty() || sq.active_task_id != 0) {
            if (adv_sq && !any_wounded && sq.active_task_id == 0 && rng_.chance(0.28)) {
                try_launch_adventurer_expedition(sq, my_power);
            }
            continue;
        }

        const WorldTask* best_task = nullptr;
        double best_score = -1.0;
        for (const WorldTask* wt : open_tasks) {
            if (wt->status != TaskStatus::Open) continue;
            if (sq.type == SquadType::HoldPatrol && wt->issuer_faction_idx != sq.faction_idx) continue;
            if (factions_.is_hostile(sq.faction_idx, wt->issuer_faction_idx)) continue;
            if (any_wounded && wt->type != TaskType::TradeDelivery && wt->type != TaskType::SupplyRun) continue;

            double min_power = 40.0;
            if (wt->type == TaskType::DragonHunt) {
                min_power = 460.0;
            } else if (wt->type == TaskType::ClearCamp || wt->type == TaskType::RetakeFort || wt->type == TaskType::BountyManhunt) {
                min_power = wt->difficulty * 140.0;
            }
            if (my_power < min_power) continue;

            const auto& tgt = terrains_[wt->target_terrain_idx];
            double dist = std::hypot(sq.pos_x - tgt.x, sq.pos_y - tgt.y);
            double score = (static_cast<double>(wt->reward_gold) * debt_boost) / (1.0 + dist / 85000.0);
            if (score > best_score) {
                best_score = score;
                best_task = wt;
            }
        }

        if (best_task != nullptr) {
            WorldTask* mut = task_board_.find_mut(best_task->id);
            if (mut && mut->status == TaskStatus::Open) {
                mut->status = TaskStatus::Claimed;
                mut->claimed_by_squad_id = sq.id;
                mut->phase_returning = false;
                sq.active_task_id = mut->id;
                dispatch_squad_to_terrain(sq.id, mut->target_terrain_idx, SquadState::ExecutingTask);
            }
        } else if (adv_sq && !any_wounded && rng_.chance(0.28)) {
            try_launch_adventurer_expedition(sq, my_power);
        }
    }
}

void SkyLiveWorld::run_task_generation() {
    for (auto& t : task_board_.all_mut()) {
        if (t.status == TaskStatus::Open && tick_ >= t.expires_tick) {
            refund_task_escrow(t);
        }
    }
    task_board_.expire_old_tasks(tick_);
    if (task_board_.count_open_tasks() >= config_.max_open_tasks) return;

    const uint64_t exp = tick_ + static_cast<uint64_t>(config_.task_expiry_days) * config_.calendar.ticks_per_day();

    // Collect settled issuers (cities/towns/villages) and threat targets
    std::vector<uint32_t> issuers;
    std::vector<uint32_t> camp_targets;
    std::vector<uint32_t> dragon_targets;
    for (const auto& t : terrains_) {
        if (t.type == TerrainType::City || t.type == TerrainType::Town || t.type == TerrainType::Village) {
            issuers.push_back(t.index);
        } else if (t.type == TerrainType::DragonLair && !t.cleared) {
            dragon_targets.push_back(t.index);
        } else if ((t.type == TerrainType::BanditCamp || t.type == TerrainType::ForswornCamp ||
                    t.type == TerrainType::VampireLair || t.type == TerrainType::NordicRuin ||
                    t.type == TerrainType::DwarvenRuin || t.type == TerrainType::Fort) &&
                   !t.cleared && t.owner_faction_idx != t.hold_faction_idx) {
            camp_targets.push_back(t.index);
        }
    }
    if (issuers.empty()) return;

    auto try_fund_and_issue = [&](uint32_t iss_idx, TaskType tt, uint32_t tgt_idx, int32_t base_reward,
                                  double diff, std::string title_ru) {
        if (task_board_.has_active_task_for_target(tt, tgt_idx)) return;
        SmartTerrain& iss = terrains_[iss_idx];
        int32_t reserve = 50;
        if (iss.type == TerrainType::City) reserve = 220;
        else if (iss.type == TerrainType::Town) reserve = 100;

        uint32_t fund_idx = iss_idx;
        int32_t actual_reward = base_reward;
        if (iss.treasury_gold >= base_reward + reserve) {
            iss.treasury_gold -= base_reward;
        } else {
            uint32_t cap_idx = find_hold_capital_index(iss.hold_faction_idx);
            if (cap_idx != std::numeric_limits<uint32_t>::max() &&
                terrains_[cap_idx].treasury_gold >= base_reward + 260) {
                fund_idx = cap_idx;
                terrains_[cap_idx].treasury_gold -= base_reward;
            } else if (iss.treasury_gold >= (base_reward / 2) + reserve && rng_.chance(0.45)) {
                actual_reward = std::max(35, base_reward / 2);
                iss.treasury_gold -= actual_reward;
            } else {
                return;
            }
        }
        task_board_.issue_task(
            tt, fund_idx, tgt_idx, 0, terrains_[fund_idx].hold_faction_idx, actual_reward, diff, tick_, exp,
            std::move(title_ru), true
        );
    };

    for (int attempt = 0; attempt < 6 && task_board_.count_open_tasks() < config_.max_open_tasks; ++attempt) {
        uint32_t iss_idx = rng_.pick(issuers);
        const auto& iss = terrains_[iss_idx];
        double r = rng_.next_unit();

        if (r < 0.55 && !camp_targets.empty()) {
            uint32_t tgt_idx = rng_.pick(camp_targets);
            const auto& tgt = terrains_[tgt_idx];
            if (iss.is_solstheim != tgt.is_solstheim) continue;
            TaskType tt = (tgt.type == TerrainType::Fort) ? TaskType::RetakeFort : TaskType::ClearCamp;
            int32_t rew = (tt == TaskType::RetakeFort) ? 300 : ((tgt.type == TerrainType::DwarvenRuin) ? 220 : 180);
            double diff = 1.15;
            if (tgt.type == TerrainType::DwarvenRuin) diff = 1.55;
            else if (tgt.type == TerrainType::NordicRuin || tgt.type == TerrainType::VampireLair) diff = 1.45;
            try_fund_and_issue(iss_idx, tt, tgt_idx, rew, diff, std::format("{}: {}", to_ru_string(tt), tgt.name_ru));
        } else if (r < 0.65 && !dragon_targets.empty()) {
            uint32_t tgt_idx = rng_.pick(dragon_targets);
            const auto& tgt = terrains_[tgt_idx];
            if (iss.is_solstheim != tgt.is_solstheim) continue;
            try_fund_and_issue(iss_idx, TaskType::DragonHunt, tgt_idx, 850, 4.0,
                               std::format("Охота на дракона у «{}»", tgt.name_ru));
        } else {
            uint32_t dst_idx = rng_.pick(issuers);
            if (dst_idx == iss_idx) continue;
            if (iss.is_solstheim != terrains_[dst_idx].is_solstheim) continue;
            TaskType tt = rng_.chance(0.5) ? TaskType::TradeDelivery : TaskType::PatrolRoad;
            try_fund_and_issue(iss_idx, tt, dst_idx, 95, 0.75,
                               std::format("{}: {} — {}", to_ru_string(tt), iss.name_ru, terrains_[dst_idx].name_ru));
        }
    }
}

void SkyLiveWorld::run_ecology_and_raids() {
    uint32_t active_raiders = 0;
    uint32_t active_caravans = 0;
    for (const auto& s : squads_) {
        if (s.state == SquadState::Raiding) ++active_raiders;
        else if (s.type == SquadType::TradeCaravan && s.state != SquadState::Disbanded) ++active_caravans;
    }

    // Dispatch periodic trade caravans between farms/mines and hold cities
    if (active_caravans < 12) {
        std::vector<uint32_t> producers;
        std::vector<uint32_t> markets;
        for (const auto& t : terrains_) {
            if (t.type == TerrainType::Farm || t.type == TerrainType::Mine || t.type == TerrainType::Village) {
                producers.push_back(t.index);
            } else if (t.type == TerrainType::City || t.type == TerrainType::Town) {
                markets.push_back(t.index);
            }
        }
        if (!producers.empty() && !markets.empty() && rng_.chance(0.45)) {
            uint32_t src_idx = rng_.pick(producers);
            uint32_t dst_idx = rng_.pick(markets);
            if (src_idx != dst_idx && terrains_[src_idx].is_solstheim == terrains_[dst_idx].is_solstheim) {
                const auto& src = terrains_[src_idx];
                uint16_t glvl = static_cast<uint16_t>(rng_.range_int(config_.guard_level_min, 20));
                uint32_t cid = spawn_squad(
                    std::format("Караван из «{}»", src.name_ru),
                    src.hold_faction_idx,
                    SquadType::TradeCaravan,
                    src_idx,
                    {},
                    3,
                    2,
                    glvl
                );
                dispatch_squad_to_terrain(cid, dst_idx, SquadState::Traveling);
            }
        }
    }

    // Dispatch idle Carriage drivers for inter-city passenger & mail runs
    std::vector<uint32_t> carriage_hubs;
    for (const auto& t : terrains_) {
        if ((t.type == TerrainType::City || t.type == TerrainType::Town || t.type == TerrainType::BorderPort) && !t.is_solstheim) {
            carriage_hubs.push_back(t.index);
        }
    }
    if (carriage_hubs.size() >= 2) {
        for (size_t i = 0; i < squads_.size(); ++i) {
            Squad& csq = squads_[i];
            if (csq.type != SquadType::Carriage || csq.state != SquadState::Idle || csq.sim_mode == SimMode::Online || csq.is_empty()) continue;
            if (!rng_.chance(0.28)) continue;
            uint32_t dst = rng_.pick(carriage_hubs);
            if (dst == csq.current_terrain_idx) continue;
            if (terrains_[csq.current_terrain_idx].is_solstheim != terrains_[dst].is_solstheim) continue;

            uint32_t drv_uid = csq.member_npc_uids.empty() ? 0U : csq.member_npc_uids[0];
            if (drv_uid == 0 || drv_uid > npcs_.size() || !npcs_[drv_uid - 1].alive) continue;
            NpcRecord& drv = npcs_[drv_uid - 1];

            int32_t fare = rng_.range_int(config_.carriage_base_fare_gold - 4, config_.carriage_base_fare_gold + 12);
            bool funded = false;
            uint32_t src_tidx = csq.current_terrain_idx;
            if (src_tidx < terrains_.size()) {
                NpcRecord* payer = nullptr;
                for (const auto& rs : terrains_[src_tidx].role_slots) {
                    if (rs.role == NpcRole::Merchant || rs.role == NpcRole::Steward ||
                        rs.role == NpcRole::Citizen || rs.role == NpcRole::CourtMage) {
                        for (uint32_t uid : rs.holder_uids) {
                            if (uid > 0 && uid <= npcs_.size() && uid != drv_uid && npcs_[uid - 1].alive &&
                                npcs_[uid - 1].gold >= fare + 40) {
                                if (!payer || npcs_[uid - 1].gold > payer->gold) {
                                    payer = &npcs_[uid - 1];
                                }
                            }
                        }
                    }
                }
                if (payer) {
                    payer->gold -= fare;
                    drv.gold += fare;
                    funded = true;
                } else if (terrains_[src_tidx].treasury_gold >= fare + 120) {
                    terrains_[src_tidx].treasury_gold -= fare;
                    drv.gold += fare;
                    funded = true;
                }
            }
            if (!funded) continue;

            int32_t forage = std::min(drv.gold, config_.carriage_trip_forage_gold);
            if (forage > 0) {
                drv.gold -= forage;
                pay_service(src_tidx, drv.home_terrain_idx, drv_uid, forage,
                            {NpcRole::Farmer, NpcRole::Blacksmith, NpcRole::Merchant}, nullptr);
            }
            dispatch_squad_to_terrain(csq.id, dst, SquadState::Traveling);
        }
    }

    if (active_raiders >= config_.max_active_raiding_parties) return;

    std::vector<uint32_t> settled_targets;
    std::vector<uint32_t> fort_targets;
    std::vector<uint32_t> bandit_sources;
    std::vector<uint32_t> forsworn_sources;
    std::vector<uint32_t> vampire_sources;
    std::vector<uint32_t> dragon_sources;

    for (const auto& t : terrains_) {
        if (t.type == TerrainType::Farm || t.type == TerrainType::Village ||
            t.type == TerrainType::Mine || t.type == TerrainType::Town || t.type == TerrainType::City) {
            settled_targets.push_back(t.index);
        } else if (t.type == TerrainType::Fort) {
            fort_targets.push_back(t.index);
        } else if (!t.cleared) {
            if (t.type == TerrainType::BanditCamp) bandit_sources.push_back(t.index);
            else if (t.type == TerrainType::ForswornCamp) forsworn_sources.push_back(t.index);
            else if (t.type == TerrainType::VampireLair) vampire_sources.push_back(t.index);
            else if (t.type == TerrainType::DragonLair) dragon_sources.push_back(t.index);
        }
    }
    if (settled_targets.empty()) return;

    auto launch_raid = [&](const std::vector<uint32_t>& sources, const std::vector<uint32_t>& targets,
                           SquadType stype, const std::string& label, uint32_t count, uint8_t tier, uint16_t lvl) {
        if (sources.empty() || targets.empty()) return;
        uint32_t src_idx = rng_.pick(sources);
        const auto& src = terrains_[src_idx];
        uint32_t best_tgt = rng_.pick(targets);
        double best_d2 = std::numeric_limits<double>::max();
        for (int tries = 0; tries < 6; ++tries) {
            uint32_t cand = rng_.pick(targets);
            double d2 = (src.x - terrains_[cand].x) * (src.x - terrains_[cand].x) +
                        (src.y - terrains_[cand].y) * (src.y - terrains_[cand].y);
            if (d2 < best_d2) {
                best_d2 = d2;
                best_tgt = cand;
            }
        }
        uint32_t rid = spawn_squad(
            std::format("{} из «{}»", label, src.name_ru),
            src.owner_faction_idx,
            stype,
            src_idx,
            {},
            count,
            tier,
            lvl
        );
        dispatch_squad_to_terrain(rid, best_tgt, SquadState::Raiding);
    };

    if (rng_.chance(config_.bandit_raid_chance_per_check)) {
        const bool hit_fort = !fort_targets.empty() && rng_.chance(0.30);
        uint16_t blvl = static_cast<uint16_t>(rng_.range_int(config_.bandit_level_min, config_.bandit_level_max));
        launch_raid(bandit_sources, hit_fort ? fort_targets : settled_targets,
                    SquadType::BanditRaiders, "Шайка налётчиков", hit_fort ? 7U : 4U, 2, blvl);
    }
    if (rng_.chance(config_.forsworn_raid_chance_per_check)) {
        const bool hit_fort = !fort_targets.empty() && rng_.chance(0.25);
        uint16_t flvl = static_cast<uint16_t>(rng_.range_int(8, 16));
        launch_raid(forsworn_sources, hit_fort ? fort_targets : settled_targets,
                    SquadType::ForswornWarband, "Набег изгоев", hit_fort ? 7U : 4U, 2, flvl);
    }
    if (rng_.chance(config_.vampire_raid_chance_per_check)) {
        uint16_t vlvl = static_cast<uint16_t>(rng_.range_int(20, 34));
        launch_raid(vampire_sources, settled_targets, SquadType::VampireCoven, "Стая вампиров", 3, 3, vlvl);
    }

    // Rare seasonal dragon raid (~1 per season = every 90 days)
    const uint64_t dragon_interval_ticks = static_cast<uint64_t>(config_.dragon_raid_interval_days) * config_.calendar.ticks_per_day();
    if (dragon_interval_ticks > 0 && tick_ % dragon_interval_ticks == 0 && !dragon_sources.empty()) {
        uint32_t src_idx = rng_.pick(dragon_sources);
        uint32_t tgt_idx = rng_.pick(settled_targets);
        uint32_t did = spawn_squad(
            std::format("Дракон с вершины «{}»", terrains_[src_idx].name_ru),
            terrains_[src_idx].owner_faction_idx,
            SquadType::Dragon,
            src_idx,
            {},
            1,
            5,
            config_.dragon_level
        );
        dispatch_squad_to_terrain(did, tgt_idx, SquadState::Raiding);
        ++dragon_raids_;
        emit_rumor(
            tgt_idx,
            3,
            std::format("Крылатого дракона заметили в небе над «{}» — он держит путь на «{}»!",
                        terrains_[src_idx].name_ru, terrains_[tgt_idx].name_ru),
            EventKind::DragonAttack
        );
    }
}

void SkyLiveWorld::run_daily_cycle() {
    const uint32_t cur_day = last_processed_day_;
    const LocalServiceDir dir = build_local_service_dir();

    // 1. SmartTerrains daily economy, rumors pruning, ecological respawn & garrison recovery
    for (auto& t : terrains_) {
        t.prune_expired_rumors(tick_);

        const auto& prof = terrain_profiles_.get(t.type);
        t.food_stock = std::clamp(t.food_stock + prof.daily_food - 2, 0, 600);
        t.goods_stock = std::clamp(t.goods_stock + prof.daily_goods - 1, 0, 600);

        int32_t ext_mint = 0;
        if (t.type == TerrainType::City) ext_mint = std::max(4, (9 * t.prosperity) / 100);
        else if (t.type == TerrainType::Town) ext_mint = 3;
        else if (t.type == TerrainType::Village) ext_mint = 2;
        else if (t.type == TerrainType::Mine && !t.cleared) ext_mint = 2;
        else if (t.type == TerrainType::BorderPort) ext_mint = 2;
        t.treasury_gold = std::clamp(t.treasury_gold + ext_mint, 0, 50000);

        if (t.type == TerrainType::City && t.treasury_gold > 4800) {
            int32_t excess = (t.treasury_gold - 4800) / 20;
            t.treasury_gold -= excess;
            pay_service(t.index, t.index, 0U, excess / 2, {NpcRole::Blacksmith, NpcRole::Merchant}, &dir);
        }

        if (is_hostile_terrain_type(t.type) && t.cleared && t.respawn_ready_tick == 0) {
            mark_hostile_terrain_cleared(t);
        }
        if (t.cleared && t.respawn_ready_tick > 0 && tick_ >= t.respawn_ready_tick) {
            t.cleared = false;
            t.respawn_ready_tick = 0;
            t.threat_level = 0.75;
            if (is_hostile_terrain_type(t.type)) {
                t.treasury_gold = std::max(t.treasury_gold, prof.daily_tax_gold * 6);
            }
            if (Squad* gar = find_squad_mut(t.garrison_squad_id)) {
                gar->state = SquadState::Idle;
                gar->generic_troop_count = (t.type == TerrainType::DragonLair) ? 1U : t.garrison_cap;
                gar->generic_troop_tier = t.garrison_tier;
                if (t.type == TerrainType::DragonLair) {
                    gar->generic_troop_level = config_.dragon_level;
                } else if (t.type == TerrainType::BanditCamp) {
                    gar->generic_troop_level = static_cast<uint16_t>(rng_.range_int(config_.bandit_level_min, config_.bandit_level_max));
                } else if (t.type == TerrainType::ForswornCamp) {
                    gar->generic_troop_level = static_cast<uint16_t>(rng_.range_int(8, 16));
                } else if (t.type == TerrainType::NordicRuin) {
                    gar->generic_troop_level = static_cast<uint16_t>(rng_.range_int(14, 24));
                } else if (t.type == TerrainType::DwarvenRuin || t.type == TerrainType::VampireLair) {
                    gar->generic_troop_level = static_cast<uint16_t>(rng_.range_int(20, 34));
                }
                double per_hp = (t.type == TerrainType::DragonLair)
                                    ? (900.0 + static_cast<double>(gar->generic_troop_level) * 26.0)
                                    : (70.0 + static_cast<double>(gar->generic_troop_level) * 9.0 + static_cast<double>(gar->generic_troop_tier) * 18.0);
                gar->generic_max_hp = static_cast<double>(gar->generic_troop_count) * per_hp;
                gar->generic_hp = gar->generic_max_hp;
            }
        }

        if (is_settled_terrain_type(t.type) && config_.hold_garrison_regen_days > 0 &&
            (cur_day % config_.hold_garrison_regen_days == 0)) {
            if (Squad* gar = find_squad_mut(t.garrison_squad_id)) {
                if (gar->generic_troop_count < t.garrison_cap &&
                    t.treasury_gold >= config_.garrison_recruit_cost_gold + 60) {
                    t.treasury_gold -= config_.garrison_recruit_cost_gold;
                    const int32_t smith_cut = config_.garrison_recruit_cost_gold / 2 + (config_.garrison_recruit_cost_gold % 2);
                    const int32_t farm_cut = config_.garrison_recruit_cost_gold - smith_cut;
                    pay_service(t.index, t.index, 0U, smith_cut, {NpcRole::Blacksmith, NpcRole::Merchant}, &dir);
                    pay_service(t.index, t.index, 0U, farm_cut, {NpcRole::Farmer, NpcRole::Innkeeper, NpcRole::Merchant}, &dir);

                    ++gar->generic_troop_count;
                    double per_hp = 70.0 + static_cast<double>(gar->generic_troop_level) * 9.0 + static_cast<double>(gar->generic_troop_tier) * 18.0;
                    gar->generic_max_hp = static_cast<double>(gar->generic_troop_count) * per_hp;
                    gar->generic_hp = std::min(gar->generic_max_hp, gar->generic_hp + per_hp);
                }
            }
        }
    }

    // 2. NPC daily salaries, commerce, healing, debt/loans, role-appropriate gear upgrades & weekly wealth tax
    for (auto& n : npcs_) {
        if (!n.alive) continue;

        const uint32_t hub = resolve_economic_hub(n.current_terrain_idx, n.home_terrain_idx);
        const bool hub_settled = (hub < terrains_.size() && is_settled_terrain_type(terrains_[hub].type));
        const bool cur_settled = (n.current_terrain_idx < terrains_.size() && is_settled_terrain_type(terrains_[n.current_terrain_idx].type));

        // 2a. Hold salaries for officials & guards
        if (hub_settled && (n.role == NpcRole::Guard || n.role == NpcRole::GuardCaptain ||
                            n.role == NpcRole::CourtMage || n.role == NpcRole::Steward ||
                            n.role == NpcRole::JarlRuler)) {
            int32_t wage = config_.guard_daily_wage_gold;
            if (n.role == NpcRole::GuardCaptain || n.role == NpcRole::CourtMage || n.role == NpcRole::Steward) {
                wage += 1;
            } else if (n.role == NpcRole::JarlRuler) {
                wage += 2;
            }
            if (terrains_[hub].treasury_gold >= wage + 40) {
                terrains_[hub].treasury_gold -= wage;
                n.gold += wage;
            }
        }

        // 2b. Daily citizen/shop stall dues & food consumption
        if (hub_settled && n.role != NpcRole::Bandit && n.role != NpcRole::Necromancer) {
            const int32_t due_thresh = (n.role == NpcRole::Guard) ? 120 : 95;
            if (n.gold > due_thresh && n.role != NpcRole::JarlRuler) {
                int32_t fee = (n.gold > 350) ? 2 : 1;
                n.gold -= fee;
                terrains_[hub].treasury_gold = std::min(50000, terrains_[hub].treasury_gold + fee);
            }
            if (n.gold > 45 && n.role != NpcRole::Farmer && n.role != NpcRole::Miner && rng_.chance(0.40)) {
                n.gold -= 2;
                pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, 2,
                            {NpcRole::Farmer, NpcRole::Miner, NpcRole::Innkeeper, NpcRole::Merchant}, &dir);
            }
            if (cur_settled && (n.role == NpcRole::Farmer || n.role == NpcRole::Miner) && n.gold > 140 && rng_.chance(0.45)) {
                n.gold -= 4;
                pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, 4,
                            {NpcRole::Blacksmith, NpcRole::Merchant, NpcRole::Innkeeper}, &dir);
            }
            if (cur_settled && (n.role == NpcRole::Guard || n.role == NpcRole::GuardCaptain) && n.gold > 140 && rng_.chance(0.35)) {
                n.gold -= 5;
                pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, 5,
                            {NpcRole::Innkeeper, NpcRole::Bard}, &dir);
            }
            if (n.role == NpcRole::Innkeeper && n.gold > 90) {
                n.gold -= 3;
                pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, 3,
                            {NpcRole::Farmer, NpcRole::Merchant}, &dir);
            }
        }

        // 2c. Healing at local temple/inn/mage (or natural rest)
        if (n.hp < n.max_hp) {
            if (cur_settled && n.gold >= config_.inn_heal_cost_gold) {
                n.gold -= config_.inn_heal_cost_gold;
                pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, config_.inn_heal_cost_gold,
                            {NpcRole::Priest, NpcRole::Innkeeper, NpcRole::CourtMage, NpcRole::Merchant}, &dir);
                n.hp = std::min(n.max_hp, n.hp + config_.inn_heal_hp_per_day);
            } else {
                n.hp = std::min(n.max_hp, n.hp + 15.0);
            }
        }

        // 2d. Borrow gold if poor & active fighter/migrant
        if (n.gold < config_.borrow_threshold_gold && n.debt_gold == 0 &&
            (n.role == NpcRole::Mercenary || n.role == NpcRole::Adventurer || n.is_migrant) &&
            rng_.chance(0.15)) {
            uint32_t cred_uid = 0;
            if (n.current_terrain_idx < terrains_.size()) {
                for (const auto& rs : terrains_[n.current_terrain_idx].role_slots) {
                    if ((rs.role == NpcRole::Merchant || rs.role == NpcRole::Innkeeper) && !rs.holder_uids.empty()) {
                        cred_uid = rs.holder_uids[0];
                        break;
                    }
                }
            }
            if (cred_uid != 0 && cred_uid != n.uid && npcs_[cred_uid - 1].gold >= config_.loan_amount_gold) {
                npcs_[cred_uid - 1].gold -= config_.loan_amount_gold;
                n.gold += config_.loan_amount_gold;
                n.debt_gold = config_.loan_amount_gold + 15;
                n.creditor_uid = cred_uid;
                n.add_or_update_relationship(cred_uid, RelationshipKind::Debtor, 70);
                n.record_life_event(tick_, std::format("Занял(а) {} зол. у {}", n.debt_gold, npcs_[cred_uid - 1].name_ru));
            }
        }

        if (n.role == NpcRole::CarriageDriver) continue;  // Managed by run_carriage_daily_life_with_dir()

        // 2e. Role-appropriate gear upgrades in settled hubs (10% city excise + smith/merchant split)
        if (cur_settled) {
            uint8_t max_desired_tier = 2;
            if (n.role == NpcRole::Merchant || n.role == NpcRole::Steward || n.role == NpcRole::Blacksmith ||
                n.role == NpcRole::CourtMage || n.role == NpcRole::Guard) {
                max_desired_tier = 3;
            } else if (n.role == NpcRole::GuardCaptain || n.role == NpcRole::JarlRuler ||
                       n.role == NpcRole::Mercenary || n.role == NpcRole::Adventurer ||
                       n.role == NpcRole::Bandit || n.role == NpcRole::Necromancer) {
                max_desired_tier = (n.level >= 25) ? 5 : 4;
            }

            int32_t cost = 0;
            int32_t buffer = 0;
            if (n.gear_tier == 1 && max_desired_tier >= 2) {
                cost = config_.gear_upgrade_cost_t2;
                buffer = 30;
            } else if (n.gear_tier == 2 && max_desired_tier >= 3) {
                cost = config_.gear_upgrade_cost_t3;
                buffer = 40;
            } else if (n.gear_tier == 3 && max_desired_tier >= 4) {
                cost = config_.gear_upgrade_cost_t4;
                buffer = 50;
            } else if (n.gear_tier == 4 && max_desired_tier >= 5 && n.level >= 25) {
                cost = config_.gear_upgrade_cost_t5;
                buffer = 150;
            }

            if (cost > 0 && n.gold >= cost + buffer) {
                n.gold -= cost;
                ++n.gear_tier;
                const int32_t tax = cost / 10;
                const int32_t smith_cut = ((cost - tax) * 2) / 3;
                const int32_t merch_cut = cost - tax - smith_cut;
                terrains_[n.current_terrain_idx].treasury_gold =
                    std::min(50000, terrains_[n.current_terrain_idx].treasury_gold + tax);
                pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, smith_cut,
                            {NpcRole::Blacksmith, NpcRole::Merchant}, &dir);
                pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, merch_cut,
                            {NpcRole::Merchant, NpcRole::Blacksmith}, &dir);
            }
        }

        // 2f. Mercenary & Adventurer field upkeep, tavern carousing & alchemy restocks
        if (n.role == NpcRole::Mercenary || n.role == NpcRole::Adventurer) {
            if (n.gold > 95) {
                int32_t upk = std::min(n.gold - 85, 2 + std::max(0, static_cast<int32_t>(n.gear_tier) - 2));
                if (upk > 0) {
                    n.gold -= upk;
                    pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, upk,
                                {NpcRole::Merchant, NpcRole::Blacksmith, NpcRole::Innkeeper}, &dir);
                }
            }
            if (cur_settled && n.gold > 320 && rng_.chance(0.35)) {
                int32_t carouse = std::min(130, config_.mercenary_carouse_base_gold + (n.gold - 320) / 16);
                n.gold -= carouse;
                int32_t inn_cut = (carouse * 7) / 10;
                int32_t bard_cut = carouse - inn_cut;
                pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, inn_cut,
                            {NpcRole::Innkeeper, NpcRole::Merchant}, &dir);
                pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, bard_cut,
                            {NpcRole::Bard, NpcRole::Innkeeper}, &dir);
            }
            if (cur_settled && n.gold > 650 && rng_.chance(0.30)) {
                int32_t pot = std::min(110, 15 + (n.gold - 650) / 18);
                n.gold -= pot;
                pay_service(n.current_terrain_idx, n.home_terrain_idx, n.uid, pot,
                            {NpcRole::CourtMage, NpcRole::Priest, NpcRole::Merchant}, &dir);
            }
        }

        // 2g. Weekly progressive Hold wealth tax & Jarl/Steward civic patronage
        if (cur_day % 7 == 0 && hub < terrains_.size() && !is_hostile_terrain_type(terrains_[hub].type) &&
            n.role != NpcRole::Bandit && n.role != NpcRole::Necromancer) {
            if (n.gold > config_.wealth_tax_threshold_gold) {
                int32_t taxable = n.gold - config_.wealth_tax_threshold_gold;
                int32_t tax = static_cast<int32_t>(std::round(static_cast<double>(taxable) * config_.wealth_tax_rate));
                if (n.gold > 1200) {
                    tax += static_cast<int32_t>(std::round(static_cast<double>(n.gold - 1200) * 0.10));
                }
                tax = std::min(tax, n.gold - 150);
                if (tax > 0) {
                    n.gold -= tax;
                    int32_t treas_cut = (tax * 85) / 100;
                    int32_t jarl_cut = tax - treas_cut;
                    uint32_t tax_tidx = hub;
                    if (terrains_[hub].treasury_gold > 8000) {
                        uint32_t cap = find_hold_capital_index(terrains_[hub].hold_faction_idx);
                        if (cap != std::numeric_limits<uint32_t>::max()) tax_tidx = cap;
                    }
                    terrains_[tax_tidx].treasury_gold = std::min(50000, terrains_[tax_tidx].treasury_gold + treas_cut);
                    pay_service(hub, n.home_terrain_idx, n.uid, jarl_cut,
                                {NpcRole::JarlRuler, NpcRole::Steward}, &dir);
                }
            }
            if ((n.role == NpcRole::JarlRuler || n.role == NpcRole::Steward) && n.gold > 550) {
                int32_t invest = (n.gold - 550) / 4;
                int32_t feast = (n.gold - 550) / 8;
                n.gold -= (invest + feast);
                terrains_[hub].treasury_gold = std::min(50000, terrains_[hub].treasury_gold + invest);
                pay_service(hub, n.home_terrain_idx, n.uid, feast,
                            {NpcRole::Innkeeper, NpcRole::Bard, NpcRole::Blacksmith}, &dir);
            }
        }
    }

    run_carriage_daily_life_with_dir(&dir);

    // 3. Compact disbanded squads (except garrison/active task refs)
    cleanup_disbanded_squads();

    // 4. Monthly migration homeostasis check
    GameDate d = current_date();
    const uint32_t mkey = d.year * 100U + d.month;
    if (mkey != last_migration_month_key_ && d.day >= config_.migration_day_of_month) {
        last_migration_month_key_ = mkey;
        run_monthly_migration();
    }
}

void SkyLiveWorld::run_carriage_daily_life() {
    const LocalServiceDir dir = build_local_service_dir();
    run_carriage_daily_life_with_dir(&dir);
}

void SkyLiveWorld::run_carriage_daily_life_with_dir(const LocalServiceDir* dir) {
    for (size_t i = 0; i < npcs_.size(); ++i) {
        NpcRecord& n = npcs_[i];
        if (!n.alive || n.role != NpcRole::CarriageDriver) continue;

        const uint32_t tidx = n.current_terrain_idx;
        const bool in_town = (tidx < terrains_.size() && is_settled_terrain_type(terrains_[tidx].type));

        // 1. Base idle horse fodder & harness upkeep
        int32_t upkeep = std::min(n.gold, config_.carriage_daily_upkeep_gold);
        if (upkeep > 0) {
            n.gold -= upkeep;
            pay_service(tidx, n.home_terrain_idx, n.uid, upkeep,
                        {NpcRole::Farmer, NpcRole::Merchant, NpcRole::Blacksmith}, dir);
        }

        // 2. Tavern meal, ale & bed when resting in a settlement
        if (in_town && n.gold > 65 && rng_.chance(0.45)) {
            int32_t spend = std::min(n.gold - 30, config_.carriage_tavern_spend_gold);
            if (spend > 0) {
                n.gold -= spend;
                int32_t inn_cut = (spend * 3) / 4;
                int32_t bard_cut = spend - inn_cut;
                pay_service(tidx, n.home_terrain_idx, n.uid, inn_cut,
                            {NpcRole::Innkeeper, NpcRole::Merchant}, dir);
                pay_service(tidx, n.home_terrain_idx, n.uid, bard_cut,
                            {NpcRole::Bard, NpcRole::Innkeeper}, dir);
            }
        }

        // 3. Anti-hoarding life decisions when flush with coin
        if (n.gold > 240 && in_town) {
            if (n.gear_tier < 3) {
                n.gold -= 110;
                ++n.gear_tier;
                pay_service(tidx, n.home_terrain_idx, n.uid, 110,
                            {NpcRole::Blacksmith, NpcRole::Merchant}, dir);
                n.record_life_event(tick_, "Обновил(а) дорожную броню и оружие у кузнеца");
            } else {
                Squad* csq = find_squad_mut(n.squad_id);
                if (csq && csq->generic_troop_count == 0) {
                    n.gold -= 95;
                    pay_service(tidx, n.home_terrain_idx, n.uid, 95,
                                {NpcRole::Mercenary, NpcRole::GuardCaptain, NpcRole::Merchant}, dir);
                    csq->generic_troop_count = 1;
                    csq->generic_troop_tier = 2;
                    csq->generic_troop_level = 16;
                    csq->generic_max_hp = 250.0;
                    csq->generic_hp = 250.0;
                    n.record_life_event(tick_, "Нанял(а) охранника для повозки на случай разбойников");
                } else {
                    int32_t overhaul = std::min(n.gold - 90, rng_.range_int(60, 110));
                    if (overhaul > 0) {
                        n.gold -= overhaul;
                        int32_t half = overhaul / 2;
                        pay_service(tidx, n.home_terrain_idx, n.uid, half,
                                    {NpcRole::Blacksmith, NpcRole::Merchant}, dir);
                        pay_service(tidx, n.home_terrain_idx, n.uid, overhaul - half,
                                    {NpcRole::Innkeeper, NpcRole::Farmer}, dir);
                        n.record_life_event(tick_, "Потратился(лась) на ремонт повозки, свежих лошадей и отдых в таверне");
                    }
                }
            }
        }
    }
}

void SkyLiveWorld::run_monthly_migration() {
    const uint32_t deaths_this_month = migration_.monthly_named_deaths();
    auto plans = migration_.plan_monthly_wave(terrains_, entry_port_indices_, config_, rng_);
    migration_.consume_monthly_deaths(static_cast<uint32_t>(plans.size()));

    for (const auto& p : plans) {
        NpcRecord m;
        m.uid = static_cast<uint32_t>(npcs_.size() + 1);
        m.form_key = p.form_key;
        m.editor_id = p.editor_id;
        m.name_ru = p.name_ru;
        m.name_en = p.editor_id;
        m.race = p.race;
        m.gender = p.gender;
        m.is_migrant = true;
        m.migrant_slot_id = static_cast<int32_t>(p.slot_id);
        m.migrant_generation = p.generation;
        m.origin_province_ru = p.origin_province_ru;
        m.arrival_reason_ru = p.arrival_reason_ru;
        m.alive = true;
        m.level = p.level;
        m.max_hp = 85.0 + static_cast<double>(m.level) * 11.0;
        m.hp = m.max_hp;
        m.gear_tier = (p.archetype == CombatArchetype::Civilian) ? 1 : 2;
        m.gold = p.start_gold;
        m.bravery = (p.archetype == CombatArchetype::Civilian) ? 0.42 : 0.65;
        m.role = p.target_role;
        m.archetype = p.archetype;
        m.faction_idx = terrains_[p.dest_terrain_idx].hold_faction_idx;
        m.home_terrain_idx = p.dest_terrain_idx;
        m.current_terrain_idx = p.entry_port_idx;
        m.record_life_event(
            tick_,
            std::format("Прибыл(а) в Скайрим через «{}» из региона «{}» ({})",
                        terrains_[p.entry_port_idx].name_ru, p.origin_province_ru, p.arrival_reason_ru)
        );
        npcs_.push_back(std::move(m));
        NpcRecord& m_ref = npcs_.back();
        migration_.slots_mut()[p.slot_id].active_npc_uid = m_ref.uid;

        const auto& port = terrains_[p.entry_port_idx];
        const auto& dest = terrains_[p.dest_terrain_idx];
        if (p.generation >= 1) {
            reincarnation_queue_.push_back(MigrantReincarnationEvent{
                p.slot_id,
                p.generation,
                p.form_key,
                m_ref.uid,
                m_ref.name_ru,
                m_ref.role,
                m_ref.level,
                port.x,
                port.y,
                port.is_solstheim,
            });
        }

        // Try booking a Carriage ride from nearby City/Port hub to dest_terrain_idx
        Squad* booked_carriage = nullptr;
        if (port.is_solstheim == dest.is_solstheim) {
            double best_d2 = std::numeric_limits<double>::max();
            for (auto& sq : squads_) {
                if (sq.type != SquadType::Carriage || sq.sim_mode == SimMode::Online || sq.is_empty()) continue;
                if (sq.passenger_npc_uids.size() >= 4) continue;
                if (sq.current_terrain_idx >= terrains_.size()) continue;
                if (terrains_[sq.current_terrain_idx].is_solstheim != port.is_solstheim) continue;

                double d = std::hypot(sq.pos_x - port.x, sq.pos_y - port.y);
                bool can_board = (sq.state == SquadState::Idle && d <= 45000.0) ||
                                 (sq.state == SquadState::Traveling && sq.target_terrain_idx == p.dest_terrain_idx && d <= 25000.0);
                if (can_board && d * d < best_d2) {
                    best_d2 = d * d;
                    booked_carriage = &sq;
                }
            }
        }

        int32_t fare = std::clamp(
            config_.carriage_base_fare_gold + static_cast<int32_t>(std::hypot(port.x - dest.x, port.y - dest.y) / 40000.0) * 6,
            15, 42
        );
        if (booked_carriage != nullptr && !booked_carriage->member_npc_uids.empty() && m_ref.gold >= fare + 4) {
            m_ref.gold -= fare;
            NpcRecord& drv = npcs_[booked_carriage->member_npc_uids[0] - 1];
            drv.gold += fare;
            booked_carriage->passenger_npc_uids.push_back(m_ref.uid);
            m_ref.squad_id = booked_carriage->id;
            m_ref.record_life_event(
                tick_,
                std::format("Нанял(а) повозку извозчика {} до «{}» за {} зол.", drv.name_ru, dest.name_ru, fare)
            );
            if (booked_carriage->state == SquadState::Idle) {
                int32_t forage = std::min(drv.gold, config_.carriage_trip_forage_gold);
                if (forage > 0) {
                    drv.gold -= forage;
                    pay_service(booked_carriage->current_terrain_idx, drv.home_terrain_idx, drv.uid, forage,
                                {NpcRole::Farmer, NpcRole::Merchant, NpcRole::Blacksmith}, nullptr);
                }
                dispatch_squad_to_terrain(booked_carriage->id, p.dest_terrain_idx, SquadState::Traveling);
            }
            continue;
        }

        uint32_t mg_sq = spawn_squad(
            std::format("Приезжий: {}", p.name_ru),
            dest.hold_faction_idx,
            SquadType::MigrantGroup,
            p.entry_port_idx,
            {m_ref.uid},
            0,
            1,
            p.level
        );
        dispatch_squad_to_terrain(mg_sq, p.dest_terrain_idx, SquadState::Traveling);
    }

    uint32_t living_now = 0;
    for (const auto& n : npcs_) {
        if (n.alive) ++living_now;
    }
    GameDate d = current_date();
    migration_.record_wave(d.year, d.month, deaths_this_month, static_cast<uint32_t>(plans.size()), living_now);

    if (!plans.empty() && !entry_port_indices_.empty()) {
        emit_rumor(
            entry_port_indices_[0],
            2,
            std::format("Ежемесячный приток мигрантов: через границы и порты прибыло {} переселенцев (убыль за месяц: {}). Живых именных жителей: {}.",
                        plans.size(), deaths_this_month, living_now),
            EventKind::MigrationWave
        );
    }
}

void SkyLiveWorld::cleanup_disbanded_squads() {
    std::erase_if(squads_, [](const Squad& s) {
        return s.state == SquadState::Disbanded && s.type != SquadType::Garrison;
    });
}

void SkyLiveWorld::emit_rumor(
    uint32_t origin_terrain_idx,
    uint8_t importance,
    std::string summary_ru,
    EventKind kind,
    std::vector<uint32_t> uids
) {
    if (origin_terrain_idx >= terrains_.size()) origin_terrain_idx = 0;
    uint32_t ev_id = chronicle_.add(tick_, config_.calendar, kind, importance, origin_terrain_idx, summary_ru, std::move(uids));
    uint64_t exp = tick_ + static_cast<uint64_t>(config_.rumor_ttl_days) * config_.calendar.ticks_per_day();
    TerrainRumor r{ev_id, std::move(summary_ru), importance, origin_terrain_idx, tick_, exp};
    terrains_[origin_terrain_idx].add_rumor(r, config_.max_rumors_per_terrain);
}

void SkyLiveWorld::spread_rumors_from_squad(const Squad& sq, uint32_t terrain_idx) {
    if (terrain_idx >= terrains_.size() || sq.home_terrain_idx >= terrains_.size()) return;
    if (terrain_idx == sq.home_terrain_idx) return;
    const auto& src_rumors = terrains_[sq.home_terrain_idx].local_rumors;
    if (src_rumors.empty()) return;
    auto& dst = terrains_[terrain_idx];
    for (const auto& r : src_rumors) {
        if (r.importance >= 2) {
            dst.add_rumor(r, config_.max_rumors_per_terrain);
        }
    }
}

void SkyLiveWorld::set_player_focus(
    double player_x,
    double player_y,
    double online_radius,
    double offline_radius,
    bool player_on_solstheim
) {
    if (offline_radius <= online_radius) {
        offline_radius = online_radius * 1.25;
    }
    const double on_r2 = online_radius * online_radius;
    const double off_r2 = offline_radius * offline_radius;

    for (auto& t : terrains_) {
        if (t.is_solstheim != player_on_solstheim) {
            t.sim_mode = SimMode::Offline;
            continue;
        }
        double d2 = (t.x - player_x) * (t.x - player_x) + (t.y - player_y) * (t.y - player_y);
        if (t.sim_mode == SimMode::Offline && d2 <= on_r2) {
            t.sim_mode = SimMode::Online;
        } else if (t.sim_mode == SimMode::Online && d2 > off_r2) {
            t.sim_mode = SimMode::Offline;
        }
    }
    for (auto& s : squads_) {
        if (s.state == SquadState::Disbanded) continue;
        bool sq_solstheim = (s.current_terrain_idx < terrains_.size()) ? terrains_[s.current_terrain_idx].is_solstheim : false;
        double d2 = (s.pos_x - player_x) * (s.pos_x - player_x) + (s.pos_y - player_y) * (s.pos_y - player_y);
        SimMode target_mode = s.sim_mode;
        if (sq_solstheim != player_on_solstheim) {
            target_mode = SimMode::Offline;
        } else if (s.sim_mode == SimMode::Offline && d2 <= on_r2) {
            target_mode = SimMode::Online;
        } else if (s.sim_mode == SimMode::Online && d2 > off_r2) {
            target_mode = SimMode::Offline;
        }
        if (s.sim_mode != target_mode) {
            s.sim_mode = target_mode;
            materialize_queue_.push_back(MaterializeSquadEvent{s.id, target_mode, s.pos_x, s.pos_y});
        }
    }
}

std::vector<MaterializeSquadEvent> SkyLiveWorld::consume_materialize_events() {
    auto out = std::move(materialize_queue_);
    materialize_queue_.clear();
    return out;
}

std::vector<MigrantReincarnationEvent> SkyLiveWorld::consume_reincarnation_events() {
    auto out = std::move(reincarnation_queue_);
    reincarnation_queue_.clear();
    return out;
}

WorldGenStats SkyLiveWorld::compute_stats() const {
    WorldGenStats st;
    st.initial_living_named = initial_living_named_;
    st.battles_fought = battles_fought_;
    st.completed_tasks = task_board_.total_completed();
    st.failed_tasks = task_board_.total_failed();
    st.role_successions = role_successions_;
    st.terrain_captures = terrain_captures_;
    st.dragon_raids = dragon_raids_;
    st.expeditions_completed = expeditions_completed_;

    for (const auto& n : npcs_) {
        if (n.is_migrant) ++st.total_migrants_arrived;
        if (n.alive) {
            ++st.final_living_named;
        } else {
            if (n.is_migrant) ++st.migrant_deaths;
            else ++st.baseline_deaths;
        }
        if (n.alive && n.debt_gold > 0) ++st.active_debts;
        if (n.alive) {
            for (const auto& r : n.relationships) {
                if (r.kind == RelationshipKind::BloodFeud) ++st.active_blood_feuds;
            }
        }
    }
    for (const auto& t : terrains_) {
        st.active_rumors += static_cast<uint32_t>(t.local_rumors.size());
    }
    return st;
}

void SkyLiveWorld::export_chronicle_markdown(const std::string& path) const {
    WorldGenStats st = compute_stats();
    std::ostringstream oss;
    oss << "# Летопись мира SkyLive (World-Gen)\n\n";
    oss << "- **Текущая дата**: " << current_date().format_ru() << "\n";
    oss << "- **Стартовых живых именных NPC**: " << st.initial_living_named << "\n";
    oss << "- **Итого живых именных NPC**: " << st.final_living_named << "\n";
    oss << "- **Потери среди коренных жителей**: " << st.baseline_deaths << " ("
        << format_double(st.initial_living_named ? (100.0 * st.baseline_deaths / st.initial_living_named) : 0.0) << "%)\n";
    oss << "- **Прибыло мигрантов через границы и порты**: " << st.total_migrants_arrived
        << " (из них погибло: " << st.migrant_deaths << ")\n";
    oss << "- **Боёв обсчитано**: " << st.battles_fought << "\n";
    oss << "- **Контрактов выполнено / провалено**: " << st.completed_tasks << " / " << st.failed_tasks << "\n";
    oss << "- **Преемственность ролей**: " << st.role_successions << "\n";
    oss << "- **Захватов фортов/узлов**: " << st.terrain_captures << "\n";
    oss << "- **Налётов драконов**: " << st.dragon_raids << "\n";
    oss << "- **Свободных экспедиций в пещеры, руины и урочища**: " << st.expeditions_completed << "\n";
    oss << "- **Активных долгов / кровных вражд / слухов**: "
        << st.active_debts << " / " << st.active_blood_feuds << " / " << st.active_rumors << "\n";

    int64_t total_npc_gold = 0;
    for (const auto& n : npcs_) {
        if (n.alive) total_npc_gold += n.gold;
    }
    int64_t total_settled_treasury = 0;
    for (const auto& t : terrains_) {
        if (!is_hostile_terrain_type(t.type)) total_settled_treasury += t.treasury_gold;
    }
    oss << "- **Золота на руках у живых NPC**: " << total_npc_gold << "\n";
    oss << "- **Суммарная казна поселений и фортов**: " << total_settled_treasury << "\n\n";

    oss << "## Состояние столиц и крупных узлов\n\n";
    oss << "| Локация | Владелец | Процветание | Еда / Товары | Казна | Вакансий |\n";
    oss << "|---|---|---:|---:|---:|---:|\n";
    for (const auto& t : terrains_) {
        if (t.type == TerrainType::City || t.type == TerrainType::Fort) {
            if (t.type == TerrainType::Fort && t.owner_faction_idx == t.original_owner_faction_idx) continue;
            oss << "| " << t.name_ru << " | " << factions_.get(t.owner_faction_idx).name_ru << " | "
                << t.prosperity << " | " << t.food_stock << " / " << t.goods_stock << " | "
                << t.treasury_gold << " | " << t.total_vacancies() << " |\n";
        }
    }

    oss << "\n## Прославленные герои и контракторы (Top-12)\n\n";
    std::vector<const NpcRecord*> heroes;
    for (const auto& n : npcs_) {
        if (n.alive && (n.fame > 0 || n.completed_contracts > 0 || n.expeditions_completed > 0)) heroes.push_back(&n);
    }
    std::sort(heroes.begin(), heroes.end(), [](const NpcRecord* a, const NpcRecord* b) {
        if (a->fame != b->fame) return a->fame > b->fame;
        return a->uid < b->uid;
    });
    for (size_t i = 0; i < std::min<size_t>(12, heroes.size()); ++i) {
        const auto* h = heroes[i];
        oss << "- **" << h->name_ru << "** (`" << h->editor_id << "`, ур. " << h->level
            << ", " << to_ru_string(h->role) << "): слава " << h->fame
            << ", контрактов " << h->completed_contracts << ", экспедиций " << h->expeditions_completed
            << ", убийств " << h->kills << ", золото " << h->gold << "\n";
    }

    oss << "\n## Павшие заметные жители (до 20)\n\n";
    size_t dead_shown = 0;
    for (const auto& n : npcs_) {
        if (!n.alive && (n.role == NpcRole::JarlRuler || n.role == NpcRole::Blacksmith ||
                         n.role == NpcRole::Innkeeper || n.level >= 10 || n.fame > 0)) {
            oss << "- **" << n.name_ru << "** (" << to_ru_string(n.role) << ") — погиб(ла) "
                << GameDate::from_tick(n.death_info.death_tick, config_.calendar).format_short()
                << " от руки: " << n.death_info.killer_desc_ru << "\n";
            if (++dead_shown >= 20) break;
        }
    }

    oss << "\n## Помесячный баланс миграции\n\n";
    for (const auto& w : migration_.history()) {
        oss << "- **4Э " << w.year << ", мес. " << w.month << "**: убыль за месяц = " << w.deaths_in_month
            << ", прибыло переселенцев = " << w.arrivals_count
            << ", живых именных всего = " << w.living_named_after << "\n";
    }

    oss << "\n## Хронология ключевых событий (последние 60)\n\n";
    const auto& ents = chronicle_.entries();
    size_t start = ents.size() > 60 ? ents.size() - 60 : 0;
    for (size_t i = start; i < ents.size(); ++i) {
        oss << "- [" << ents[i].date_ru << "] " << ents[i].summary_ru << "\n";
    }

    std::ofstream ofs(path, std::ios::binary | std::ios::trunc);
    if (!ofs) throw std::runtime_error("Cannot write chronicle markdown: " + path);
    ofs << oss.str();
}

void SkyLiveWorld::export_snapshot_json(const std::string& path) const {
    JsonValue root = JsonValue::object();
    auto& ro = root.as_object_mut();
    ro["tick"] = JsonValue(tick_);
    ro["date_ru"] = JsonValue(current_date().format_ru());

    WorldGenStats st = compute_stats();
    JsonValue jst = JsonValue::object();
    jst.as_object_mut()["initial_living_named"] = JsonValue(st.initial_living_named);
    jst.as_object_mut()["final_living_named"] = JsonValue(st.final_living_named);
    jst.as_object_mut()["baseline_deaths"] = JsonValue(st.baseline_deaths);
    jst.as_object_mut()["total_migrants_arrived"] = JsonValue(st.total_migrants_arrived);
    jst.as_object_mut()["completed_tasks"] = JsonValue(st.completed_tasks);
    jst.as_object_mut()["battles_fought"] = JsonValue(st.battles_fought);
    jst.as_object_mut()["expeditions_completed"] = JsonValue(st.expeditions_completed);
    jst.as_object_mut()["dragon_raids"] = JsonValue(st.dragon_raids);
    jst.as_object_mut()["role_successions"] = JsonValue(st.role_successions);
    jst.as_object_mut()["terrain_captures"] = JsonValue(st.terrain_captures);
    ro["stats"] = std::move(jst);

    JsonObject jfac_ru;
    for (const auto& f : factions_.all()) {
        jfac_ru[f.id] = JsonValue(f.name_ru);
    }
    ro["faction_names_ru"] = JsonValue(std::move(jfac_ru));

    JsonArray jnpcs;
    jnpcs.reserve(npcs_.size());
    for (const auto& n : npcs_) {
        JsonObject o;
        o["uid"] = JsonValue(n.uid);
        o["form_key"] = JsonValue(n.form_key);
        o["editor_id"] = JsonValue(n.editor_id);
        o["name_ru"] = JsonValue(n.name_ru);
        o["name_en"] = JsonValue(n.name_en);
        o["race"] = JsonValue(n.race);
        o["gender"] = JsonValue(std::string(1, n.gender));
        o["alive"] = JsonValue(n.alive);
        o["is_migrant"] = JsonValue(n.is_migrant);
        o["migrant_slot_id"] = JsonValue(static_cast<int64_t>(n.migrant_slot_id));
        o["migrant_generation"] = JsonValue(n.migrant_generation);
        o["origin_province_ru"] = JsonValue(n.origin_province_ru);
        o["arrival_reason_ru"] = JsonValue(n.arrival_reason_ru);
        o["level"] = JsonValue(static_cast<uint32_t>(n.level));
        o["xp"] = JsonValue(n.xp);
        o["gear_tier"] = JsonValue(static_cast<uint32_t>(n.gear_tier));
        o["gold"] = JsonValue(static_cast<int64_t>(n.gold));
        o["debt_gold"] = JsonValue(static_cast<int64_t>(n.debt_gold));
        o["creditor_uid"] = JsonValue(n.creditor_uid);
        o["fame"] = JsonValue(static_cast<int64_t>(n.fame));
        o["kills"] = JsonValue(n.kills);
        o["completed_contracts"] = JsonValue(n.completed_contracts);
        o["expeditions_completed"] = JsonValue(n.expeditions_completed);
        o["role"] = JsonValue(std::string(to_string(n.role)));
        o["faction_id"] = JsonValue(factions_.get(n.faction_idx).id);
        o["home_terrain"] = JsonValue(n.home_terrain_idx < terrains_.size() ? terrains_[n.home_terrain_idx].id : "");
        o["current_terrain"] = JsonValue(n.current_terrain_idx < terrains_.size() ? terrains_[n.current_terrain_idx].id : "");

        JsonArray jrels;
        for (const auto& r : n.relationships) {
            JsonObject ro_rel;
            ro_rel["target_uid"] = JsonValue(r.target_uid);
            ro_rel["kind"] = JsonValue(std::string(to_string(r.kind)));
            jrels.emplace_back(std::move(ro_rel));
        }
        o["relationships"] = JsonValue(std::move(jrels));

        JsonArray jevs;
        for (const auto& le : n.life_events) {
            JsonObject lo;
            lo["date_ru"] = JsonValue(GameDate::from_tick(le.tick, config_.calendar).format_short());
            lo["text_ru"] = JsonValue(le.text_ru);
            jevs.emplace_back(std::move(lo));
        }
        o["life_events"] = JsonValue(std::move(jevs));

        if (!n.alive) {
            JsonObject dob;
            dob["death_date_ru"] = JsonValue(GameDate::from_tick(n.death_info.death_tick, config_.calendar).format_short());
            dob["killer_uid"] = JsonValue(n.death_info.killer_uid);
            dob["killer_desc_ru"] = JsonValue(n.death_info.killer_desc_ru);
            o["death_info"] = JsonValue(std::move(dob));
        }
        jnpcs.emplace_back(std::move(o));
    }
    ro["npcs"] = JsonValue(std::move(jnpcs));

    JsonArray jterrains;
    jterrains.reserve(terrains_.size());
    for (const auto& t : terrains_) {
        JsonObject to;
        to["id"] = JsonValue(t.id);
        to["name_ru"] = JsonValue(t.name_ru);
        to["type"] = JsonValue(std::string(to_string(t.type)));
        to["owner_faction_id"] = JsonValue(factions_.get(t.owner_faction_idx).id);
        to["prosperity"] = JsonValue(static_cast<int64_t>(t.prosperity));
        to["food_stock"] = JsonValue(static_cast<int64_t>(t.food_stock));
        to["goods_stock"] = JsonValue(static_cast<int64_t>(t.goods_stock));
        to["treasury_gold"] = JsonValue(static_cast<int64_t>(t.treasury_gold));
        to["threat_level"] = JsonValue(t.threat_level);
        to["cleared"] = JsonValue(t.cleared);
        jterrains.emplace_back(std::move(to));
    }
    ro["smart_terrains"] = JsonValue(std::move(jterrains));

    JsonArray jtasks;
    for (const auto& wt : task_board_.all()) {
        if (wt.status != TaskStatus::Open && wt.status != TaskStatus::Claimed) continue;
        JsonObject to;
        to["id"] = JsonValue(wt.id);
        to["type"] = JsonValue(std::string(to_string(wt.type)));
        to["status"] = JsonValue(std::string(to_string(wt.status)));
        to["title_ru"] = JsonValue(wt.title_ru);
        to["reward_gold"] = JsonValue(static_cast<int64_t>(wt.reward_gold));
        to["issuer_terrain"] = JsonValue(terrains_[wt.issuer_terrain_idx].id);
        to["target_terrain"] = JsonValue(terrains_[wt.target_terrain_idx].id);
        jtasks.emplace_back(std::move(to));
    }
    ro["active_tasks"] = JsonValue(std::move(jtasks));

    JsonArray jrumors;
    for (const auto& t : terrains_) {
        if (t.local_rumors.empty()) continue;
        JsonObject tro;
        tro["terrain_id"] = JsonValue(t.id);
        tro["terrain_name_ru"] = JsonValue(t.name_ru);
        JsonArray rarr;
        for (const auto& r : t.local_rumors) {
            rarr.emplace_back(r.summary_ru);
        }
        tro["rumors"] = JsonValue(std::move(rarr));
        jrumors.emplace_back(std::move(tro));
    }
    ro["terrain_rumors"] = JsonValue(std::move(jrumors));

    root.write_file(path, 2);
}

namespace {

bool ascii_iequals_ignore_underscore(std::string_view a, std::string_view b) {
    size_t ia = 0, ib = 0;
    while (ia < a.size() && ib < b.size()) {
        if (a[ia] == '_') { ++ia; continue; }
        if (b[ib] == '_') { ++ib; continue; }
        if (std::tolower(static_cast<unsigned char>(a[ia])) !=
            std::tolower(static_cast<unsigned char>(b[ib]))) {
            return false;
        }
        ++ia;
        ++ib;
    }
    while (ia < a.size() && a[ia] == '_') ++ia;
    while (ib < b.size() && b[ib] == '_') ++ib;
    return ia == a.size() && ib == b.size();
}

bool form_key_equals(std::string_view a, std::string_view b) {
    const size_t ca = a.find(':');
    const size_t cb = b.find(':');
    if (ca == std::string_view::npos || cb == std::string_view::npos) {
        return ascii_iequals_ignore_underscore(a, b);
    }
    if (!ascii_iequals_ignore_underscore(a.substr(0, ca), b.substr(0, cb))) {
        return false;
    }
    auto strip_zeros = [](std::string_view sv) {
        while (sv.size() > 1 && sv.front() == '0') sv.remove_prefix(1);
        return sv;
    };
    const auto ha = strip_zeros(a.substr(ca + 1));
    const auto hb = strip_zeros(b.substr(cb + 1));
    if (ha.size() != hb.size()) return false;
    for (size_t i = 0; i < ha.size(); ++i) {
        if (std::tolower(static_cast<unsigned char>(ha[i])) !=
            std::tolower(static_cast<unsigned char>(hb[i]))) {
            return false;
        }
    }
    return true;
}

}  // namespace

const NpcRecord* SkyLiveWorld::find_active_npc_by_form_key(std::string_view form_key) const {
    const NpcRecord* best = nullptr;
    for (const auto& n : npcs_) {
        if (!form_key_equals(n.form_key, form_key)) continue;
        if (!best || n.migrant_generation > best->migrant_generation ||
            (n.migrant_generation == best->migrant_generation && n.uid > best->uid)) {
            best = &n;
        }
    }
    return best;
}

NpcRecord* SkyLiveWorld::find_active_npc_by_form_key_mut(std::string_view form_key) {
    NpcRecord* best = nullptr;
    for (auto& n : npcs_) {
        if (!form_key_equals(n.form_key, form_key)) continue;
        if (!best || n.migrant_generation > best->migrant_generation ||
            (n.migrant_generation == best->migrant_generation && n.uid > best->uid)) {
            best = &n;
        }
    }
    return best;
}

uint32_t SkyLiveWorld::nearest_terrain_index(double x, double y, bool on_solstheim) const {
    if (terrains_.empty()) return 0;
    uint32_t best = 0;
    double best_d2 = std::numeric_limits<double>::max();
    bool found = false;
    for (const auto& t : terrains_) {
        if (t.is_solstheim != on_solstheim) continue;
        double d2 = (t.x - x) * (t.x - x) + (t.y - y) * (t.y - y);
        if (!found || d2 < best_d2) {
            best_d2 = d2;
            best = t.index;
            found = true;
        }
    }
    return found ? best : 0;
}

bool SkyLiveWorld::report_online_npc_death(
    std::string_view victim_form_key,
    std::string_view killer_form_key,
    std::string_view killer_desc_ru,
    double pos_x,
    double pos_y,
    bool on_solstheim
) {
    NpcRecord* victim = find_active_npc_by_form_key_mut(victim_form_key);
    if (!victim || !victim->alive) return false;

    const uint32_t v_uid = victim->uid;
    const std::string v_name = victim->name_ru;
    const auto v_rels = victim->relationships;
    const uint32_t site_idx = nearest_terrain_index(pos_x, pos_y, on_solstheim);

    NpcRecord* killer = killer_form_key.empty() ? nullptr : find_active_npc_by_form_key_mut(killer_form_key);
    const uint32_t killer_uid = (killer && killer->uid != v_uid) ? killer->uid : 0U;
    std::string kdesc = !killer_desc_ru.empty()
        ? std::string(killer_desc_ru)
        : (killer ? killer->name_ru : "схватка в живом мире");

    if (killer && killer_uid != 0) {
        ++killer->kills;
        killer->fame += 12;
        killer->record_life_event(tick_, std::format("Одолел(а) {} в бою рядом с игроком", v_name));
    }

    victim->record_life_event(
        tick_,
        std::format("Пал(а) в бою при «{}» (убийца: {})", terrains_[site_idx].name_ru, kdesc)
    );
    apply_npc_death(*victim, killer_uid, kdesc, site_idx);

    for (auto& sq : squads_) {
        std::erase(sq.member_npc_uids, v_uid);
        std::erase(sq.passenger_npc_uids, v_uid);
        if (sq.is_empty() && sq.type != SquadType::Garrison && sq.state != SquadState::Disbanded) {
            sq.state = SquadState::Disbanded;
            if (sq.active_task_id != 0) {
                if (WorldTask* task = task_board_.find_mut(sq.active_task_id); task && task->status == TaskStatus::Claimed) {
                    task->status = TaskStatus::Failed;
                    task_board_.increment_failed();
                    refund_task_escrow(*task);
                }
                sq.active_task_id = 0;
            }
        }
    }
    cleanup_disbanded_squads();

    emit_rumor(
        site_idx,
        2,
        std::format("{} пал(а) при «{}» от руки: {}", v_name, terrains_[site_idx].name_ru, kdesc),
        EventKind::NpcDeath,
        killer_uid ? std::vector<uint32_t>{v_uid, killer_uid} : std::vector<uint32_t>{v_uid}
    );

    if (killer_uid != 0) {
        for (const auto& rel : v_rels) {
            if (rel.kind != RelationshipKind::Friend && rel.kind != RelationshipKind::Family) continue;
            if (rel.target_uid == 0 || rel.target_uid > npcs_.size() || rel.target_uid == killer_uid) continue;
            NpcRecord& av = npcs_[rel.target_uid - 1];
            if (!av.alive) continue;
            av.add_or_update_relationship(killer_uid, RelationshipKind::BloodFeud, 100);
            emit_rumor(
                site_idx,
                2,
                std::format("{} поклялся(лась) отомстить за гибель {} (убийца: {})", av.name_ru, v_name, kdesc),
                EventKind::BloodFeudBorn,
                {av.uid, killer_uid}
            );
            break;
        }
    }
    return true;
}

bool SkyLiveWorld::report_online_actor_sync(
    std::string_view form_key,
    double pos_x,
    double pos_y,
    bool on_solstheim,
    double hp_ratio,
    int32_t gold_delta
) {
    NpcRecord* npc = find_active_npc_by_form_key_mut(form_key);
    if (!npc || !npc->alive) return false;

    const double clamped_ratio = std::clamp(hp_ratio, 0.01, 1.0);
    npc->hp = std::max(1.0, npc->max_hp * clamped_ratio);
    npc->gold = std::max(0, npc->gold + gold_delta);
    const uint32_t tidx = nearest_terrain_index(pos_x, pos_y, on_solstheim);
    npc->current_terrain_idx = tidx;

    if (npc->squad_id != 0) {
        if (Squad* sq = find_squad_mut(npc->squad_id)) {
            if (sq->member_npc_uids.empty() || sq->member_npc_uids.front() == npc->uid) {
                sq->pos_x = pos_x;
                sq->pos_y = pos_y;
                sq->current_terrain_idx = tidx;
            }
        }
    }
    return true;
}

bool SkyLiveWorld::report_online_squad_combat_loot(uint32_t squad_id, int32_t gold_delta, int32_t goods_delta) {
    Squad* sq = find_squad_mut(squad_id);
    if (!sq) return false;
    sq->loot_gold = std::max(0, sq->loot_gold + gold_delta);
    sq->loot_goods = std::max(0, sq->loot_goods + goods_delta);
    return true;
}

bool SkyLiveWorld::report_player_task_completion(uint32_t task_id, std::string_view completer_desc_ru) {
    WorldTask* task = task_board_.find_mut(task_id);
    if (!task || (task->status != TaskStatus::Open && task->status != TaskStatus::Claimed)) {
        return false;
    }
    if (task->claimed_by_squad_id != 0) {
        if (Squad* sq = find_squad_mut(task->claimed_by_squad_id)) {
            sq->active_task_id = 0;
            if (sq->state == SquadState::ExecutingTask) {
                sq->state = SquadState::Idle;
            }
        }
    }
    if ((task->type == TaskType::ClearCamp || task->type == TaskType::DragonHunt || task->type == TaskType::RetakeFort) &&
        task->target_terrain_idx < terrains_.size()) {
        SmartTerrain& target = terrains_[task->target_terrain_idx];
        if (is_hostile_terrain_type(target.type)) {
            mark_hostile_terrain_cleared(target);
        } else {
            target.cleared = true;
            target.threat_level = 0.05;
        }
    }
    task->status = TaskStatus::Completed;
    task->completed_tick = tick_;
    task->claimed_by_player = true;
    task->claimed_by_squad_id = 0;
    task->treasury_escrowed = false;
    task_board_.increment_completed();

    emit_rumor(
        task->issuer_terrain_idx,
        2,
        std::format("{} выполнил(а) контракт «{}» (награда {} зол.)", completer_desc_ru, task->title_ru, task->reward_gold),
        EventKind::ContractCompleted
    );
    return true;
}

PackageKind SkyLiveWorld::resolve_npc_package_kind(uint32_t npc_uid) const {
    const NpcRecord* n = find_npc_by_uid(npc_uid);
    if (!n || !n->alive) return PackageKind::Work;

    if (n->squad_id != 0) {
        if (const Squad* sq = find_squad(n->squad_id)) {
            if (sq->state == SquadState::Fleeing) return PackageKind::FleeToSafety;
            if (sq->state == SquadState::Raiding) return PackageKind::AttackTarget;
            if (sq->state == SquadState::Traveling || sq->state == SquadState::ExecutingTask ||
                sq->state == SquadState::Exploring) {
                return PackageKind::ContractTravel;
            }
            if (sq->state == SquadState::Resting) return PackageKind::TavernRest;
            if (sq->type == SquadType::HoldPatrol) return PackageKind::Patrol;
        }
    }

    const uint32_t hour = current_date().hour;
    if ((hour >= 21 || hour < 6) && is_civilian_role(n->role)) {
        return PackageKind::TavernRest;
    }
    if (n->role == NpcRole::Guard || n->role == NpcRole::GuardCaptain) {
        return PackageKind::Patrol;
    }
    return PackageKind::Work;
}

}  // namespace skylive
