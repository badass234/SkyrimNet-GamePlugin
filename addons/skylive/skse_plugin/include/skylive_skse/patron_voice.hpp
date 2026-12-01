#pragma once

#include "skylive_skse/bridge_config.hpp"
#include "skylive_skse/cosave_codec.hpp"
#include "skylive_skse/engine_backend.hpp"

#include <chrono>
#include <cstdint>
#include <filesystem>
#include <functional>
#include <string>
#include <string_view>
#include <unordered_map>
#include <vector>

namespace skylive::skse {

inline constexpr uint32_t kWintersunInitialPickGlobalId = 0x26AC2AU;
inline constexpr uint32_t kWintersunIsCommittedGlobalId = 0x065BFEU;
inline constexpr uint32_t kWintersunFavorGlobalId = 0x00F93DU;
inline constexpr uint32_t kWintersunTrackerQuestId = 0x005901U;
inline constexpr std::string_view kWintersunEspName = "Wintersun - Faiths of Skyrim.esp";
inline constexpr std::string_view kLalPrisonCellEdid = "AbandonedPrison01";
inline constexpr uint32_t kLalPrisonCellLocalId = 0x021594U;

enum class PatronOrigin : uint8_t {
    None = 0,
    WintersunChosen = 1,
    RandomUnaligned = 2,
};

enum class PatronFaithState : uint8_t {
    Unaligned = 0,
    Faithful = 1,
    Abandoned = 2,
    Apostate = 3,
};

enum class PatronFavorTier : uint8_t {
    Low = 0,       // < 25.0
    Moderate = 1,  // 25.0 <= favor < 100.0
    Devoted = 2,   // >= 100.0
};

struct DeityInfo {
    std::string deity_key;
    std::string entity_name;
    std::string display_name_ru;
    std::string default_voice_id;
    bool is_rare_wintersun_deity = false;
};

struct PatronRuntimeHints {
    bool loaded = false;
    std::string destiny_save_id;
    std::string patron_deity_key;
    std::string patron_entity_name;
    std::string patron_display_name_ru;
    std::string patron_voice_id;
    uint32_t current_chapter_index = 1;
    bool dossier_ready = false;
    std::vector<std::string> anchor_location_edids;
    std::vector<std::string> anchor_location_names_ru;
    std::vector<std::string> anchor_terrain_ids;
    std::string cue_faithful_ru;
    std::string cue_unaligned_ru;
    std::string cue_abandoned_ru;
    std::string cue_apostate_ru;
};

const std::vector<DeityInfo>& canonical_deity_registry();
const std::vector<DeityInfo>& base_deity_registry();
const DeityInfo* find_deity_info(std::string_view key_or_alias);
std::string normalize_deity_key(std::string_view raw);
bool is_rare_wintersun_deity_key(std::string_view deity_key);
std::string_view patron_origin_to_string(uint8_t origin);
std::string_view faith_state_to_string(uint8_t faith_state);
PatronFavorTier classify_favor_tier(double favor_pct);
bool is_lal_prison_context(const PlayerContextSnapshot& ctx);

bool load_patron_runtime_hints_json(
    const std::string& path,
    PatronRuntimeHints& out,
    std::string* out_error = nullptr
);

using PatronClockFn = std::function<std::chrono::steady_clock::time_point()>;

struct PatronStepInput {
    PlayerContextSnapshot player;
    WintersunStateSnapshot wintersun;
    SkyrimNetSpeechSnapshot speech;
    std::string resolved_terrain_id;
    double current_game_days = 0.0;
    uint64_t worldgen_seed = 2026ULL;
    bool allow_init = true;
    bool allow_wake = true;
    bool patron_already_active_in_tracker = false;
    std::string nearest_live_event_ru;
};

struct PatronPendingEvent {
    enum class Kind {
        DestinyInit,
        StateUpdate,
        LocationProbe,
        WhisperFired,
    };

    Kind kind = Kind::LocationProbe;
    std::string trigger_kind;
    double favor_pct = 0.0;
    bool is_rare_wintersun_deity = false;
    PlayerContextSnapshot player_snapshot;
    std::string resolved_terrain_id;
};

struct PatronStepOutput {
    bool need_ensure_statue_mapping = false;
    std::string ensure_deity_key;
    std::string ensure_entity_name;

    bool need_register_rare_npc = false;
    VirtualNpcRegisterSpec register_spec;

    bool hold_changed = false;
    bool hold_value = false;
    std::string hold_deity_key;

    bool need_enable_patron_entity = false;
    std::string enable_entity_name;

    bool need_disable_patron_entity = false;
    std::string disable_entity_name;

    bool need_clear_voice_effect = false;
    std::string clear_voice_effect_entity_name;

    bool fire_narration = false;
    std::string narration_entity_name;
    std::string narration_voice_effect_id;
    std::string narration_cue_ru;

    std::vector<PatronPendingEvent> events;
};

class PatronVoiceController {
public:
    void configure(
        const BridgeConfig& cfg,
        std::unordered_map<std::string, std::string> overlay_deity_to_entity,
        std::string hints_json_path
    );
    void set_overlay_entities(std::unordered_map<std::string, std::string> overlay_deity_to_entity);
    void update_config(const BridgeConfig& cfg);

    void reset(bool is_loaded_save = false);
    void restore_state(const PatronPersistState& state, bool is_loaded_save = true);
    void mark_rare_npc_registered(bool registered) { rare_npc_registered_ = registered; }

    PatronStepOutput step(const PatronStepInput& in);

    const PatronPersistState& persist_state() const { return state_; }
    const PatronRuntimeHints& hints() const { return hints_; }
    bool is_window_open() const { return window_open_; }
    bool is_loaded_save() const { return is_loaded_save_; }

    void set_clock_for_testing(PatronClockFn fn);
    void set_synthetic_now_for_testing(std::chrono::steady_clock::time_point tp);
    void advance_test_clock_seconds(uint64_t seconds);
    std::chrono::steady_clock::time_point now() const;

private:
    BridgeConfig config_{};
    std::unordered_map<std::string, std::string> overlay_deity_to_entity_;
    std::string hints_path_;

    PatronPersistState state_{};
    PatronRuntimeHints hints_{};
    bool hints_loaded_ = false;
    bool hints_has_stat_ = false;
    std::filesystem::file_time_type hints_last_mtime_{};
    std::uintmax_t hints_last_size_ = 0;

    bool is_loaded_save_ = false;
    bool rare_npc_registered_ = false;
    bool window_open_ = false;
    bool has_grace_start_ = false;
    bool prev_paused_ = false;
    bool has_last_step_tp_ = false;
    std::chrono::steady_clock::time_point last_step_tp_{};
    double window_idle_sec_ = 0.0;
    std::chrono::steady_clock::time_point grace_start_tp_{};
    std::chrono::steady_clock::time_point last_whisper_tp_{};
    bool has_anchor_triggered_ = false;
    std::chrono::steady_clock::time_point last_anchor_trigger_tp_{};
    std::chrono::steady_clock::time_point window_opened_tp_{};
    std::chrono::steady_clock::time_point window_last_activity_tp_{};

    bool prev_in_dungeon_ = false;
    std::string last_probed_cell_edid_;
    std::string last_probed_location_edid_;
    std::string last_anchor_match_sig_;
    bool pending_anchor_trigger_ = false;

    bool prev_is_recording_input_ = false;
    uint32_t prev_speech_queue_size_ = 0;
    uint64_t prev_ms_since_last_audio_ended_ = 0;
    PatronFavorTier last_emitted_favor_tier_ = PatronFavorTier::Low;

    bool has_synthetic_clock_ = false;
    std::chrono::steady_clock::time_point synthetic_now_{};
    PatronClockFn custom_clock_fn_;

    void reload_hints_if_changed();
    bool hints_match_current_patron() const;
    std::string compute_matching_anchor_sig(
        const PlayerContextSnapshot& player,
        std::string_view resolved_terrain_id
    ) const;
    uint64_t sample_whisper_delay_sec() const;
    std::string select_cue_ru(
        std::string_view trigger_kind,
        const PlayerContextSnapshot& player,
        std::string_view nearest_live_event_ru
    ) const;
};

}  // namespace skylive::skse
