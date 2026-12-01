#pragma once

#include "skylive/types.hpp"
#include "skylive_skse/engine_backend.hpp"

#include <array>
#include <cstdint>
#include <string>
#include <vector>

namespace skylive::skse {

struct BridgeConfig {
    std::string data_dir = "src/skylive/data";
    std::string config_dir = "src/skylive/configs";
    std::string worldgen_sklv_path = "src/skylive/output/worldgen_state.sklv";
    std::string sandbox_manifest_path = "src/skylive/output/stage3/skylive_sandbox_manifest.json";
    std::string runtime_event_log_path;
    std::string live_state_json_path;

    double online_radius = 8192.0;
    double offline_radius = 10240.0;
    double time_scale = 16.0;
    uint32_t max_materializations_per_pump = 6;
    uint32_t max_ticks_per_pump = 24;
    uint32_t worker_poll_ms = 250;
    uint32_t live_state_export_interval_ticks = 24;
    bool enable_hud_notifications = true;
    bool enable_statue_proximity = true;
    double statue_proximity_radius = 140.0;
    double statue_exit_radius = 175.0;
    std::string skyrimnet_entities_dir = "Data/SKSE/Plugins/SkyrimNet/overlay/entities";

    // [PatronVoice]
    bool enable_patron_voice = true;
    bool allow_init_on_existing_save = true;
    double patron_solitude_radius = 1600.0;
    double patron_interrupt_npc_radius = 850.0;
    uint32_t patron_whisper_min_minutes = 25;
    uint32_t patron_whisper_max_minutes = 45;
    uint32_t patron_anchor_cooldown_minutes = 12;
    uint32_t patron_dialog_window_seconds = 90;
    uint32_t patron_wintersun_grace_seconds = 20;
    bool patron_answer_solitude_speech = true;
    std::string patron_effect_normal = "player_thought_effect";
    std::string patron_effect_apostate = "ghost";
    std::string patron_hints_json_path;
    std::string patron_hints_auto_default_;

    std::string effective_patron_hints_json_path() const;
};

struct DlcQuestStopTarget {
    std::string edid;
    EngineFormKey form_key;
};

struct ResidentReplacementSpec {
    uint32_t resident_index = 0;
    EngineFormKey stock_npc;
    EngineFormKey stock_achr;
    EngineFormKey new_npc;
    EngineFormKey new_achr;
    std::string new_name_ru;
    bool is_child = false;
};

struct SandboxManifestData {
    std::string plugin_name = "SkyLiveSandbox.esp";
    uint32_t holding_cell_local_id = 0x000950U;
    uint32_t package_target_kw_local_id = 0x000971U;
    std::array<uint32_t, 6> package_local_ids = {
        0x000980U,
        0x000981U,
        0x000982U,
        0x000983U,
        0x000984U,
        0x000985U,
    };
    std::vector<uint32_t> migrant_ref_local_ids;
    std::vector<DlcQuestStopTarget> runtime_dlc_quests_to_stop;
    std::vector<std::string> runtime_unlock_doors;
    std::vector<ResidentReplacementSpec> resident_replacements;
    std::vector<EngineFormKey> banish_stock_refs;

    uint32_t package_for(PackageKind pk) const {
        size_t idx = static_cast<size_t>(pk);
        return idx < package_local_ids.size() ? package_local_ids[idx] : package_local_ids[0];
    }
};

BridgeConfig load_bridge_config_ini(const std::string& ini_path);
bool apply_skyrimnet_skylive_settings_yaml(const std::string& settings_yaml_path, BridgeConfig& cfg);
std::string derive_skyrimnet_skylive_settings_yaml_path(const BridgeConfig& cfg);
SandboxManifestData load_sandbox_manifest_json(const std::string& json_path);

}  // namespace skylive::skse
