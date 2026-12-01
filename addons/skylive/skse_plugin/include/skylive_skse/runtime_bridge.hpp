#pragma once

#include "skylive/simulation.hpp"
#include "skylive_skse/bridge_config.hpp"
#include "skylive_skse/cosave_codec.hpp"
#include "skylive_skse/engine_backend.hpp"
#include "skylive_skse/patron_voice.hpp"
#include "skylive_skse/statue_proximity.hpp"

#include <condition_variable>
#include <cstdint>
#include <deque>
#include <filesystem>
#include <mutex>
#include <string>
#include <string_view>
#include <thread>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace skylive::skse {

struct BridgeTelemetry {
    uint64_t ticks_processed = 0;
    uint32_t online_squads = 0;
    uint32_t online_npcs = 0;
    uint32_t materialized_total = 0;
    uint32_t dematerialized_total = 0;
    uint32_t online_deaths_synced = 0;
    uint32_t reincarnations_applied = 0;
    uint32_t pre_deceased_applied = 0;
    uint32_t pending_materializations = 0;
    uint32_t pending_dematerializations = 0;
    uint32_t cosave_bytes_last = 0;
    uint64_t runtime_events_emitted = 0;
    uint32_t residents_swapped = 0;
};

class SkyLiveRuntimeBridge {
public:
    explicit SkyLiveRuntimeBridge(IEngineBackend& backend);
    ~SkyLiveRuntimeBridge();

    SkyLiveRuntimeBridge(const SkyLiveRuntimeBridge&) = delete;
    SkyLiveRuntimeBridge& operator=(const SkyLiveRuntimeBridge&) = delete;

    void initialize(BridgeConfig cfg, SandboxManifestData manifest);

    // SKSE Messaging lifecycle callbacks (main thread)
    bool on_new_game(double current_game_days = 0.0);
    CosaveResult on_save(ICosaveWriter& writer);
    CosaveResult on_load(ICosaveReader& reader);
    void on_revert();

    // Background worker lifecycle
    void start_worker();
    void stop_worker();
    bool is_worker_running() const;

    // Periodic main-thread sync (runs sim inline when worker isn't started)
    void pump_main_thread();

    // Swap any loaded stock residents into unscripted SkyLive replacements
    uint32_t sync_loaded_resident_replacements();

    // Deterministic step helper (primarily for synchronous tests)
    void step_simulation_ticks(uint32_t ticks);

    // Skyrim event sinks -> SkyLiveWorld
    bool on_engine_npc_death(
        const EngineFormKey& victim_key,
        const EngineFormKey& killer_key,
        std::string_view killer_desc_ru,
        double x,
        double y,
        bool on_solstheim
    );
    bool on_engine_squad_loot(uint32_t squad_id, int32_t gold_delta, int32_t goods_delta);
    bool on_player_complete_task(uint32_t task_id, std::string_view completer_desc_ru = "Путник (Игрок)");

    // Diagnostics / thread-safe inspection
    BridgeTelemetry telemetry() const;
    uint64_t current_sim_tick() const;
    bool is_world_initialized() const;
    void flush_live_exports();
    const BridgeConfig& config() const { return config_; }
    const SandboxManifestData& manifest() const { return manifest_; }

    // Patron voice diagnostics & test helpers
    PatronPersistState patron_state() const;
    PatronRuntimeHints patron_hints() const;
    bool is_patron_dialog_window_open() const;
    bool is_deity_externally_held(const std::string& deity_key) const;
    void set_patron_clock_for_testing(PatronClockFn fn);
    void set_patron_synthetic_now_for_testing(std::chrono::steady_clock::time_point tp);
    void advance_patron_test_clock_seconds(uint64_t seconds);

    template <typename Fn>
    auto with_world_read(Fn&& fn) const -> decltype(fn(std::declval<const SkyLiveWorld&>())) {
        std::lock_guard<std::mutex> lk(state_mutex_);
        return fn(world_);
    }

    template <typename Fn>
    auto with_world_write(Fn&& fn) -> decltype(fn(std::declval<SkyLiveWorld&>())) {
        std::lock_guard<std::mutex> lk(state_mutex_);
        return fn(world_);
    }

private:
    struct TrackedOnlineActor {
        uint32_t uid = 0;
        uint32_t squad_id = 0;
        EngineFormKey actor_key;
        EngineFormKey ref_key;
        bool is_migrant = false;
        int32_t last_synced_gold = 0;
    };

    IEngineBackend& backend_;
    BridgeConfig config_{};
    SandboxManifestData manifest_{};

    mutable std::mutex state_mutex_;
    mutable std::mutex journal_mutex_;
    std::condition_variable cv_;
    std::thread worker_;
    bool worker_running_ = false;
    bool stop_requested_ = false;
    bool paused_ = false;

    SkyLiveWorld world_;
    BridgePersistState persist_state_{};
    BridgeTelemetry telemetry_{};

    double pending_focus_x_ = 0.0;
    double pending_focus_y_ = 0.0;
    bool pending_focus_solstheim_ = false;
    bool focus_dirty_ = false;
    bool pending_time_scale_apply_ = false;
    uint32_t pending_sim_ticks_ = 0;

    std::deque<MigrantReincarnationCommand> pending_reincarnations_;
    std::deque<MaterializeNpcCommand> pending_materializations_;
    std::deque<DematerializeNpcCommand> pending_dematerializations_;
    std::unordered_map<uint32_t, TrackedOnlineActor> materialized_actors_;
    std::unordered_set<uint32_t> online_terrain_indices_;

    std::vector<std::string> pending_journal_lines_;
    uint64_t event_seq_ = 0;
    uint32_t last_emitted_chronicle_id_ = 0;
    uint64_t last_live_export_tick_ = 0;
    StatueProximityTracker statue_tracker_;
    PatronVoiceController patron_controller_;
    bool statue_startup_probe_pending_ = false;
    bool statue_startup_probe_in_flight_ = false;
    uint32_t statue_startup_probe_attempts_ = 0;
    uint32_t statue_startup_probe_wait_pumps_ = 0;

    std::string skyrimnet_settings_yaml_path_;
    std::filesystem::file_time_type settings_yaml_last_mtime_{};
    std::uintmax_t settings_yaml_last_size_ = 0;
    bool settings_yaml_has_stat_ = false;
    bool settings_yaml_missing_logged_ = false;

    bool pending_reload_migrant_check_ = false;
    bool last_player_in_interior_ = false;
    std::string last_exterior_terrain_id_;
    uint32_t boot_chronicle_id_ = 0;

    bool has_pending_rare_deity_enable_ = false;
    std::string pending_rare_enable_deity_key_;
    std::string pending_rare_enable_entity_name_;
    bool pending_rare_need_enable_ = false;
    bool has_pending_rare_narration_ = false;
    std::string pending_rare_narr_entity_name_;
    std::string pending_rare_narr_voice_effect_id_;
    std::string pending_rare_narr_cue_ru_;

    std::unordered_map<std::string, uint32_t> stock_achr_to_resident_idx_;
    std::unordered_map<std::string, uint32_t> stock_npc_to_resident_idx_;
    std::unordered_map<std::string, EngineFormKey> new_npc_to_stock_npc_;
    std::unordered_set<std::string> banish_stock_achr_set_;
    std::unordered_set<uint32_t> swapped_resident_set_;
    uint32_t resident_sync_pump_counter_ = 0;
    bool pending_full_actor_sanitize_ = true;

    void rebuild_resident_indexes_locked();
    void sync_swapped_residents_to_persist_locked();
    void worker_loop();
    void run_worker_iteration_locked();
    void enqueue_sim_events_locked();
    void enqueue_terrain_residents_locked();
    void refresh_online_metrics_locked();
    void queue_chronicle_events_locked();
    void queue_patron_events_locked(const std::vector<PatronPendingEvent>& events);
    std::string resolve_player_terrain_id_locked(
        const PlayerContextSnapshot& player_ctx,
        const PlayerFocusState& focus
    ) const;
    void queue_reincarnation_journal_locked(const MigrantReincarnationEvent& rev);
    void queue_npc_death_journal_locked(
        const NpcRecord& victim,
        const std::string& killer_fk,
        const std::string& killer_desc_ru,
        uint32_t terrain_idx,
        const std::vector<uint32_t>& prior_friends
    );
    void flush_journal_buffer();
    void write_live_world_state_if_due(bool force = false);
    std::string build_live_world_state_json_locked() const;
    EngineFormKey resolve_migrant_ref_key(int32_t slot_id) const;
};

}  // namespace skylive::skse
