#pragma once

#include "skylive_skse/statue_proximity.hpp"

#include <cstdint>
#include <string>
#include <string_view>
#include <vector>

namespace skylive::skse {

struct EngineFormKey {
    std::string plugin;
    uint32_t local_id = 0;

    bool empty() const { return plugin.empty() || local_id == 0; }
    std::string to_string() const;

    bool operator==(const EngineFormKey& other) const;

    static EngineFormKey parse(std::string_view text, std::string_view sandbox_plugin = "SkyLiveSandbox.esp");
};

struct PlayerFocusState {
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;
    bool on_solstheim = false;
    double game_days_passed = 0.0;
    bool valid = false;
};

struct EngineActorState {
    bool exists = false;
    bool alive = false;
    bool enabled = false;
    double x = 0.0;
    double y = 0.0;
    double z = 0.0;
    bool on_solstheim = false;
    double hp_ratio = 1.0;
    int32_t gold = 0;
};

struct MaterializeNpcCommand {
    uint32_t squad_id = 0;
    uint32_t npc_uid = 0;
    EngineFormKey actor_key;
    EngineFormKey ref_key;
    bool is_migrant = false;
    int32_t slot_id = -1;
    std::string display_name_ru;
    uint16_t level = 1;
    int32_t initial_gold = 0;
    uint32_t package_local_id = 0;
    double x = 0.0;
    double y = 0.0;
    bool on_solstheim = false;
    uint32_t retry_count = 0;
};

struct DematerializeNpcCommand {
    uint32_t squad_id = 0;
    uint32_t npc_uid = 0;
    EngineFormKey actor_key;
    EngineFormKey ref_key;
    bool is_migrant = false;
    uint32_t holding_cell_local_id = 0;
};

struct MigrantReincarnationCommand {
    uint32_t slot_id = 0;
    uint32_t generation = 0;
    EngineFormKey ref_key;
    EngineFormKey actor_key;
    std::string new_name_ru;
    uint16_t level = 1;
    double entry_x = 0.0;
    double entry_y = 0.0;
    bool on_solstheim = false;
};

struct PreDeceasedSyncCommand {
    uint32_t npc_uid = 0;
    EngineFormKey actor_key;
};

struct ResidentSwapCommand {
    uint32_t resident_index = 0;
    EngineFormKey stock_achr;
    EngineFormKey new_achr;
    std::string new_name_ru;
};

struct PlayerContextSnapshot {
    bool valid = false;
    std::string player_name;
    std::string player_race_edid;
    std::string player_race_ru;
    bool is_female = false;
    uint16_t level = 1;
    std::string cell_edid;
    std::string worldspace_edid;
    std::string location_edid;
    std::string location_ru;
    bool in_interior = false;
    bool in_dungeon = false;
    bool in_lal_prison = false;
    bool in_combat = false;
    bool blocking_menu_open = false;
    bool dialogue_menu_open = false;
    bool race_menu_open = false;
    bool message_box_open = false;
    uint32_t nearby_npcs_solitude = 0;
    uint32_t nearby_npcs_interrupt = 0;
    std::vector<std::string> equipped_items;
};

struct WintersunStateSnapshot {
    bool mod_loaded = false;
    bool initial_pick_in_progress = false;
    bool is_committed = false;
    std::string current_deity_key;
    double favor_pct = 0.0;
};

struct SkyrimNetSpeechSnapshot {
    bool valid = false;
    uint32_t speech_queue_size = 0;
    uint64_t ms_since_last_audio_ended = 0;
    bool is_recording_input = false;
};

struct VirtualNpcRegisterSpec {
    std::string name;
    std::string display_name;
    std::string voice_id;
    std::string conversation_mode = "private";
    std::string language = "ru";
};

class IEngineBackend {
public:
    virtual ~IEngineBackend() = default;

    virtual PlayerFocusState query_player_focus() = 0;
    virtual bool stop_quest(const EngineFormKey& quest_key) = 0;
    virtual uint32_t unlock_sandbox_doors(const std::vector<std::string>& stage4_targets) = 0;
    virtual bool apply_pre_deceased(const PreDeceasedSyncCommand& cmd) = 0;
    virtual bool apply_migrant_reincarnation(const MigrantReincarnationCommand& cmd) = 0;
    virtual bool materialize_npc(const MaterializeNpcCommand& cmd) = 0;
    virtual bool dematerialize_npc(const DematerializeNpcCommand& cmd) = 0;
    virtual EngineActorState query_actor_state(
        const EngineFormKey& actor_key,
        const EngineFormKey& ref_key,
        bool is_migrant
    ) = 0;
    virtual void notify_hud(const std::string& msg_ru) = 0;
    virtual bool set_time_scale(double time_scale) {
        (void)time_scale;
        return false;
    }
    virtual std::vector<NearbyStatueSample> query_nearby_non_activatable_statues(double max_search_radius) {
        (void)max_search_radius;
        return {};
    }
    virtual bool set_virtual_npc_enabled(const std::string& entity_name, bool enabled) {
        (void)entity_name;
        (void)enabled;
        return false;
    }
    virtual bool has_async_virtual_npc_toggle_outcomes() const {
        return false;
    }
    virtual std::vector<VirtualNpcToggleOutcome> consume_virtual_npc_toggle_outcomes() {
        return {};
    }
    virtual void reset_virtual_npc_toggle_outcomes() {}
    virtual bool supports_virtual_npc_list_query() const {
        return false;
    }
    virtual bool request_virtual_npc_active_list() {
        return false;
    }
    virtual bool consume_virtual_npc_active_list(VirtualNpcActiveListSnapshot& out) {
        (void)out;
        return false;
    }
    virtual bool swap_stock_resident(const ResidentSwapCommand& cmd) {
        (void)cmd;
        return false;
    }
    virtual bool banish_stock_actor(const EngineFormKey& stock_achr) {
        (void)stock_achr;
        return false;
    }
    virtual std::vector<EngineFormKey> query_loaded_stock_actors() {
        return {};
    }
    virtual uint32_t repair_loaded_swapped_actors(const std::vector<ResidentSwapCommand>& active_swaps) {
        (void)active_swaps;
        return 0;
    }
    virtual uint32_t sanitize_world_and_holding_actors(
        const std::vector<ResidentSwapCommand>& active_swaps,
        const std::vector<EngineFormKey>& active_migrant_refs,
        bool force_full_sweep
    ) {
        (void)active_swaps;
        (void)active_migrant_refs;
        (void)force_full_sweep;
        return 0;
    }
    virtual void configure_patron_radii(double solitude_radius, double interrupt_radius) {
        (void)solitude_radius;
        (void)interrupt_radius;
    }
    virtual PlayerContextSnapshot query_player_context() {
        return {};
    }
    virtual WintersunStateSnapshot query_wintersun_state() {
        return {};
    }
    virtual SkyrimNetSpeechSnapshot poll_skyrimnet_speech_state() {
        return {};
    }
    virtual bool register_virtual_npc(const VirtualNpcRegisterSpec& spec) {
        (void)spec;
        return false;
    }
    virtual bool trigger_patron_narration(
        const std::string& entity_name,
        const std::string& voice_effect_id,
        const std::string& cue_ru
    ) {
        (void)entity_name;
        (void)voice_effect_id;
        (void)cue_ru;
        return false;
    }
    virtual bool rescue_player_from_holding_cell() {
        return false;
    }
    virtual bool clear_virtual_npc_voice_effect(const std::string& entity_name) {
        (void)entity_name;
        return false;
    }
    virtual uint32_t process_deferred_pre_deceased() {
        return 0;
    }
};

}  // namespace skylive::skse
