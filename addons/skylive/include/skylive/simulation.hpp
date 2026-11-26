#pragma once

#include "skylive/chronicle.hpp"
#include "skylive/factions.hpp"
#include "skylive/migration.hpp"
#include "skylive/npc.hpp"
#include "skylive/offline_combat.hpp"
#include "skylive/rng.hpp"
#include "skylive/road_graph.hpp"
#include "skylive/serialization.hpp"
#include "skylive/smart_terrain.hpp"
#include "skylive/squad.hpp"
#include "skylive/types.hpp"
#include "skylive/world_tasks.hpp"

#include <cstdint>
#include <initializer_list>
#include <string>
#include <unordered_map>
#include <vector>

namespace skylive {

struct WorldGenStats {
    uint32_t initial_living_named = 0;
    uint32_t final_living_named = 0;
    uint32_t baseline_deaths = 0;
    uint32_t migrant_deaths = 0;
    uint32_t total_migrants_arrived = 0;
    uint32_t battles_fought = 0;
    uint32_t completed_tasks = 0;
    uint32_t failed_tasks = 0;
    uint32_t role_successions = 0;
    uint32_t terrain_captures = 0;
    uint32_t dragon_raids = 0;
    uint32_t expeditions_completed = 0;
    uint32_t active_debts = 0;
    uint32_t active_blood_feuds = 0;
    uint32_t active_rumors = 0;
};

class SkyLiveWorld {
public:
    SkyLiveWorld() = default;

    void load_from_files(const std::string& data_dir, const std::string& config_dir, uint64_t seed = 42ULL);
    void reseed(uint64_t seed) { rng_.reseed(seed); }

    void step_tick();
    void step_days(uint32_t days);
    void run_worldgen(uint32_t years, uint64_t seed);

    // Online / Offline player radius boundary & engine sync (Stage 4 SKSE integration)
    void set_player_focus(
        double player_x,
        double player_y,
        double online_radius,
        double offline_radius = 0.0,
        bool player_on_solstheim = false
    );
    std::vector<MaterializeSquadEvent> consume_materialize_events();
    std::vector<MigrantReincarnationEvent> consume_reincarnation_events();

    const NpcRecord* find_active_npc_by_form_key(std::string_view form_key) const;
    NpcRecord* find_active_npc_by_form_key_mut(std::string_view form_key);
    bool report_online_npc_death(
        std::string_view victim_form_key,
        std::string_view killer_form_key,
        std::string_view killer_desc_ru,
        double pos_x,
        double pos_y,
        bool on_solstheim = false
    );
    bool report_online_actor_sync(
        std::string_view form_key,
        double pos_x,
        double pos_y,
        bool on_solstheim,
        double hp_ratio,
        int32_t gold_delta = 0
    );
    bool report_online_squad_combat_loot(uint32_t squad_id, int32_t gold_delta, int32_t goods_delta);
    bool report_player_task_completion(uint32_t task_id, std::string_view completer_desc_ru = "Путник (Игрок)");
    PackageKind resolve_npc_package_kind(uint32_t npc_uid) const;
    uint32_t nearest_terrain_index(double x, double y, bool on_solstheim) const;

    // Exporters
    void export_chronicle_markdown(const std::string& path) const;
    void export_snapshot_json(const std::string& path) const;
    void save_binary(const std::string& path) const { BinarySerializer::save_to_file(*this, path); }
    void load_binary(const std::string& path) { BinarySerializer::load_from_file(*this, path); }

    // Read/inspect helpers
    uint64_t current_tick() const { return tick_; }
    GameDate current_date() const { return GameDate::from_tick(tick_, config_.calendar); }
    const SimConfig& config() const { return config_; }
    const RoadGraph& road_graph() const { return road_graph_; }
    const FactionRegistry& factions() const { return factions_; }
    const std::vector<SmartTerrain>& terrains() const { return terrains_; }
    const std::vector<NpcRecord>& npcs() const { return npcs_; }
    const std::vector<Squad>& squads() const { return squads_; }
    const WorldTaskBoard& task_board() const { return task_board_; }
    WorldTaskBoard& task_board_mut() { return task_board_; }
    const MigrationManager& migration() const { return migration_; }
    const ChronicleLog& chronicle() const { return chronicle_; }
    DeterministicRng& rng() { return rng_; }

    int32_t find_terrain_index(std::string_view id_or_edid) const;
    const NpcRecord* find_npc_by_uid(uint32_t uid) const;
    const NpcRecord* find_npc_by_edid_or_name(std::string_view query) const;
    Squad* find_squad_mut(uint32_t squad_id);
    const Squad* find_squad(uint32_t squad_id) const;

    WorldGenStats compute_stats() const;

    // Direct helper for tests/runtime
    uint32_t spawn_squad(
        std::string name_ru,
        uint16_t faction_idx,
        SquadType type,
        uint32_t terrain_idx,
        std::vector<uint32_t> member_uids,
        uint32_t generic_count,
        uint8_t generic_tier,
        uint16_t generic_level
    );
    bool dispatch_squad_to_terrain(uint32_t squad_id, uint32_t dst_terrain_idx, SquadState new_state);

private:
    friend class BinarySerializer;

    SimConfig config_{};
    DeterministicRng rng_{42ULL};
    uint64_t tick_ = 0;
    uint32_t next_squad_id_ = 1;
    uint32_t initial_living_named_ = 0;

    uint32_t last_processed_day_ = 0;
    uint32_t last_migration_month_key_ = 0;
    uint32_t battles_fought_ = 0;
    uint32_t role_successions_ = 0;
    uint32_t terrain_captures_ = 0;
    uint32_t dragon_raids_ = 0;
    uint32_t expeditions_completed_ = 0;

    RoadGraph road_graph_;
    FactionRegistry factions_;
    TerrainProfileCatalog terrain_profiles_;
    std::vector<SmartTerrain> terrains_;
    std::unordered_map<std::string, uint32_t> terrain_id_to_idx_;
    std::vector<uint32_t> entry_port_indices_;

    std::vector<NpcRecord> npcs_;
    std::vector<Squad> squads_;
    WorldTaskBoard task_board_;
    MigrationManager migration_;
    ChronicleLog chronicle_;
    std::vector<MaterializeSquadEvent> materialize_queue_;
    std::vector<MigrantReincarnationEvent> reincarnation_queue_;

    struct LocalServiceDir;

    void load_config_yaml(const std::string& path);
    void load_world_graph(const std::string& path);
    void load_npcs(const std::string& path);
    void initialize_garrisons_and_initial_parties();
    void assign_initial_slots();

    void advance_squads();
    void handle_squad_arrival(Squad& sq);
    void check_road_encounters();
    void check_terrain_encounters();
    void process_battle_outcome(Squad& attacker, Squad& defender, SmartTerrain* site, const CombatOutcome& out);

    void run_hourly_task_bidding();
    void run_task_generation();
    void run_ecology_and_raids();
    void run_daily_cycle();
    void run_carriage_daily_life();
    void run_carriage_daily_life_with_dir(const LocalServiceDir* dir);
    void run_monthly_migration();
    void settle_migrant_at_terrain(uint32_t npc_uid, uint32_t terrain_idx);
    void handle_role_succession(SmartTerrain& terrain, NpcRole lost_role, uint32_t deceased_uid);
    void emit_rumor(uint32_t origin_terrain_idx, uint8_t importance, std::string summary_ru, EventKind kind, std::vector<uint32_t> uids = {});
    void spread_rumors_from_squad(const Squad& sq, uint32_t terrain_idx);

    void refund_task_escrow(WorldTask& task);
    void mark_hostile_terrain_cleared(SmartTerrain& site);
    bool is_adventurer_squad(const Squad& sq) const;
    bool try_launch_adventurer_expedition(Squad& sq, double my_power);
    int32_t sell_expedition_haul_at_terrain(SmartTerrain& market, int32_t goods_units, uint32_t seller_uid);
    uint32_t find_hold_capital_index(uint16_t hold_faction_idx) const;
    uint32_t resolve_economic_hub(uint32_t terrain_idx, uint32_t home_terrain_idx) const;
    LocalServiceDir build_local_service_dir() const;
    void pay_service(
        uint32_t cur_tidx,
        uint32_t home_tidx,
        uint32_t buyer_uid,
        int32_t amount,
        std::initializer_list<NpcRole> roles,
        const LocalServiceDir* dir = nullptr
    );

    double squad_speed_for(const Squad& sq, uint32_t node_a, uint32_t node_b) const;
    uint32_t nearest_friendly_terrain(uint16_t faction_idx, double x, double y, bool prefer_settled) const;
    void apply_npc_death(NpcRecord& npc, uint32_t killer_uid, const std::string& killer_desc_ru, uint32_t terrain_idx);
    void cleanup_disbanded_squads();
};

}  // namespace skylive
