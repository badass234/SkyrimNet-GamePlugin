#include "skylive_skse/runtime_bridge.hpp"

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <filesystem>
#include <format>
#include <fstream>
#include <unordered_set>
#include <utility>

namespace skylive::skse {

namespace {

std::string json_escape(std::string_view sv) {
    std::string out;
    out.reserve(sv.size() + 8);
    for (unsigned char c : sv) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20U) {
                    out += std::format("\\u{:04x}", static_cast<unsigned>(c));
                } else {
                    out.push_back(static_cast<char>(c));
                }
                break;
        }
    }
    return out;
}

std::string json_str(std::string_view sv) {
    return "\"" + json_escape(sv) + "\"";
}

std::string gender_char_to_str(char g) {
    if (g == 'F' || g == 'f') return "F";
    if (g == 'M' || g == 'm') return "M";
    return "U";
}

std::string canonical_form_key_lower(const EngineFormKey& fk) {
    if (fk.empty()) return {};
    std::string out;
    out.reserve(fk.plugin.size() + 8);
    for (unsigned char ch : fk.plugin) {
        out.push_back(static_cast<char>(std::tolower(ch)));
    }
    out += std::format(":{:06X}", fk.local_id & 0x00FFFFFFU);
    return out;
}

bool ascii_icase_eq(std::string_view a, std::string_view b) {
    if (a.size() != b.size()) return false;
    for (size_t i = 0; i < a.size(); ++i) {
        if (std::tolower(static_cast<unsigned char>(a[i])) !=
            std::tolower(static_cast<unsigned char>(b[i]))) {
            return false;
        }
    }
    return true;
}

bool ascii_icase_contains(std::string_view hay, std::string_view needle) {
    if (needle.empty() || hay.size() < needle.size()) return false;
    for (size_t i = 0; i + needle.size() <= hay.size(); ++i) {
        bool ok = true;
        for (size_t j = 0; j < needle.size(); ++j) {
            if (std::tolower(static_cast<unsigned char>(hay[i + j])) !=
                std::tolower(static_cast<unsigned char>(needle[j]))) {
                ok = false;
                break;
            }
        }
        if (ok) return true;
    }
    return false;
}

uint64_t scan_max_seq_from_jsonl(const std::string& path) {
    if (path.empty()) return 0;
    std::error_code ec;
    if (!std::filesystem::exists(path, ec) || !std::filesystem::is_regular_file(path, ec)) {
        return 0;
    }
    std::ifstream ifs(path, std::ios::binary);
    if (!ifs) return 0;
    uint64_t max_seq = 0;
    std::string line;
    while (std::getline(ifs, line)) {
        const size_t pos = line.find("\"seq\":");
        if (pos == std::string::npos) continue;
        size_t i = pos + 6U;
        while (i < line.size() && (line[i] == ' ' || line[i] == '\t')) ++i;
        uint64_t val = 0;
        bool any = false;
        while (i < line.size() && line[i] >= '0' && line[i] <= '9') {
            any = true;
            val = val * 10ULL + static_cast<uint64_t>(line[i] - '0');
            ++i;
        }
        if (any && val > max_seq) {
            max_seq = val;
        }
    }
    return max_seq;
}

}  // namespace

SkyLiveRuntimeBridge::SkyLiveRuntimeBridge(IEngineBackend& backend)
    : backend_(backend) {}

SkyLiveRuntimeBridge::~SkyLiveRuntimeBridge() {
    stop_worker();
}

void SkyLiveRuntimeBridge::initialize(BridgeConfig cfg, SandboxManifestData manifest) {
    stop_worker();
    cfg.patron_hints_json_path = cfg.effective_patron_hints_json_path();
    const std::string settings_yaml_path = derive_skyrimnet_skylive_settings_yaml_path(cfg);
    std::error_code yaml_ec;
    bool yaml_has_stat = false;
    std::filesystem::file_time_type yaml_mtime{};
    std::uintmax_t yaml_size = 0;
    if (!settings_yaml_path.empty() &&
        std::filesystem::exists(settings_yaml_path, yaml_ec) &&
        std::filesystem::is_regular_file(settings_yaml_path, yaml_ec)) {
        const auto mtime = std::filesystem::last_write_time(settings_yaml_path, yaml_ec);
        const auto sz = std::filesystem::file_size(settings_yaml_path, yaml_ec);
        if (!yaml_ec) {
            yaml_has_stat = true;
            yaml_mtime = mtime;
            yaml_size = sz;
        }
        (void)apply_skyrimnet_skylive_settings_yaml(settings_yaml_path, cfg);
    }
    const uint64_t recovered_seq = scan_max_seq_from_jsonl(cfg.runtime_event_log_path);
    auto entity_map = scan_skyrimnet_virtual_entities(cfg.skyrimnet_entities_dir);
    double solitude_r = 1600.0;
    double interrupt_r = 850.0;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        config_ = std::move(cfg);
        manifest_ = std::move(manifest);
        event_seq_ = std::max(event_seq_, recovered_seq);
        skyrimnet_settings_yaml_path_ = settings_yaml_path;
        settings_yaml_has_stat_ = yaml_has_stat;
        settings_yaml_last_mtime_ = yaml_mtime;
        settings_yaml_last_size_ = yaml_size;
        settings_yaml_missing_logged_ = false;
        pending_reload_migrant_check_ = false;
        last_player_in_interior_ = false;
        last_exterior_terrain_id_.clear();
        boot_chronicle_id_ = 0;
        has_pending_rare_deity_enable_ = false;
        pending_rare_need_enable_ = false;
        has_pending_rare_narration_ = false;
        solitude_r = config_.patron_solitude_radius;
        interrupt_r = config_.patron_interrupt_npc_radius;
        swapped_resident_set_.clear();
        resident_sync_pump_counter_ = 0;
        pending_full_actor_sanitize_ = true;
        rebuild_resident_indexes_locked();
        patron_controller_.configure(config_, entity_map, config_.patron_hints_json_path);
        patron_controller_.reset(false);
        statue_tracker_.configure(
            config_.statue_proximity_radius,
            config_.statue_exit_radius,
            std::move(entity_map)
        );
        statue_tracker_.set_async_outcomes_enabled(backend_.has_async_virtual_npc_toggle_outcomes());
        statue_startup_probe_pending_ = false;
        statue_startup_probe_in_flight_ = false;
        statue_startup_probe_attempts_ = 0;
        statue_startup_probe_wait_pumps_ = 0;
    }
    backend_.configure_patron_radii(solitude_r, interrupt_r);
}

void SkyLiveRuntimeBridge::rebuild_resident_indexes_locked() {
    stock_achr_to_resident_idx_.clear();
    stock_npc_to_resident_idx_.clear();
    new_npc_to_stock_npc_.clear();
    banish_stock_achr_set_.clear();

    for (size_t i = 0; i < manifest_.resident_replacements.size(); ++i) {
        const auto& spec = manifest_.resident_replacements[i];
        const uint32_t vec_idx = static_cast<uint32_t>(i);
        if (auto k = canonical_form_key_lower(spec.stock_achr); !k.empty()) {
            stock_achr_to_resident_idx_[k] = vec_idx;
        }
        if (auto k = canonical_form_key_lower(spec.stock_npc); !k.empty()) {
            stock_npc_to_resident_idx_[k] = vec_idx;
            if (auto nk = canonical_form_key_lower(spec.new_npc); !nk.empty()) {
                new_npc_to_stock_npc_[nk] = spec.stock_npc;
            }
        }
    }
    for (const auto& b : manifest_.banish_stock_refs) {
        if (auto k = canonical_form_key_lower(b); !k.empty()) {
            banish_stock_achr_set_.insert(std::move(k));
        }
    }
}

void SkyLiveRuntimeBridge::sync_swapped_residents_to_persist_locked() {
    persist_state_.swapped_resident_indices.assign(
        swapped_resident_set_.begin(),
        swapped_resident_set_.end()
    );
    std::sort(
        persist_state_.swapped_resident_indices.begin(),
        persist_state_.swapped_resident_indices.end()
    );
}

EngineFormKey SkyLiveRuntimeBridge::resolve_migrant_ref_key(int32_t slot_id) const {
    if (slot_id >= 0 && static_cast<size_t>(slot_id) < manifest_.migrant_ref_local_ids.size()) {
        uint32_t local_fid = manifest_.migrant_ref_local_ids[static_cast<size_t>(slot_id)];
        if (local_fid != 0) {
            return EngineFormKey{manifest_.plugin_name, local_fid};
        }
    }
    return {};
}

bool SkyLiveRuntimeBridge::on_new_game(double current_game_days) {
    std::vector<PreDeceasedSyncCommand> pre_deceased;
    std::vector<DlcQuestStopTarget> dlc_stops;
    std::vector<std::string> doors_to_unlock;
    std::vector<VirtualNpcToggleCommand> statue_disables;
    bool statue_enabled = false;
    const bool use_active_list_probe = backend_.supports_virtual_npc_list_query();
    const bool async_statue_toggles = backend_.has_async_virtual_npc_toggle_outcomes();
    double statue_enter_radius = 140.0;
    double statue_search_radius = 315.0;
    double time_scale_to_apply = 0.0;

    std::string extra_patron_disable;
    std::string entities_dir;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        entities_dir = config_.skyrimnet_entities_dir;
    }
    auto refreshed_entities = scan_skyrimnet_virtual_entities(entities_dir);

    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        paused_ = true;

        pending_reincarnations_.clear();
        pending_materializations_.clear();
        pending_dematerializations_.clear();
        materialized_actors_.clear();
        online_terrain_indices_.clear();
        pending_journal_lines_.clear();
        pending_sim_ticks_ = 0;
        focus_dirty_ = false;
        pending_time_scale_apply_ = (config_.time_scale > 0.0);
        time_scale_to_apply = config_.time_scale;
        statue_enabled = config_.enable_statue_proximity;
        statue_enter_radius = config_.statue_proximity_radius;
        statue_search_radius = config_.statue_exit_radius + 140.0;
        if (!statue_enabled && patron_controller_.is_window_open()) {
            extra_patron_disable = patron_controller_.persist_state().patron_entity_name;
        }
        patron_controller_.set_overlay_entities(refreshed_entities);
        patron_controller_.reset(false);
        auto prev_active = statue_tracker_.reset();
        statue_tracker_.set_entity_map(std::move(refreshed_entities));
        statue_tracker_.set_async_outcomes_enabled(async_statue_toggles);
        statue_startup_probe_in_flight_ = false;
        statue_startup_probe_attempts_ = 0;
        statue_startup_probe_wait_pumps_ = 0;
        if (statue_enabled && use_active_list_probe) {
            statue_startup_probe_pending_ = true;
            statue_disables.clear();
        } else if (statue_enabled) {
            statue_startup_probe_pending_ = false;
            statue_disables = statue_tracker_.disable_all_known();
            std::unordered_set<std::string> seen_keys;
            seen_keys.reserve(statue_disables.size());
            for (const auto& cmd : statue_disables) {
                seen_keys.insert(cmd.deity_key);
            }
            for (auto& cmd : prev_active) {
                if (seen_keys.insert(cmd.deity_key).second) {
                    statue_disables.push_back(std::move(cmd));
                }
            }
        } else {
            statue_startup_probe_pending_ = false;
            statue_disables = std::move(prev_active);
        }
        swapped_resident_set_.clear();
        resident_sync_pump_counter_ = 0;
        pending_full_actor_sanitize_ = true;
        telemetry_ = {};
        persist_state_ = {};

        world_ = SkyLiveWorld{};
        if (!config_.worldgen_sklv_path.empty() && std::filesystem::exists(config_.worldgen_sklv_path)) {
            world_.load_binary(config_.worldgen_sklv_path);
        } else {
            world_.load_from_files(config_.data_dir, config_.config_dir, persist_state_.worldgen_seed);
        }
        (void)world_.consume_materialize_events();
        (void)world_.consume_reincarnation_events();
        last_emitted_chronicle_id_ = world_.chronicle().next_id() > 0 ? (world_.chronicle().next_id() - 1U) : 0U;
        boot_chronicle_id_ = last_emitted_chronicle_id_;
        pending_reload_migrant_check_ = false;
        last_player_in_interior_ = false;
        last_exterior_terrain_id_.clear();
        has_pending_rare_deity_enable_ = false;
        pending_rare_need_enable_ = false;
        has_pending_rare_narration_ = false;
        last_live_export_tick_ = world_.current_tick();

        for (const auto& n : world_.npcs()) {
            if (!n.is_migrant && !n.alive && !n.form_key.empty()) {
                EngineFormKey akey = EngineFormKey::parse(n.form_key, manifest_.plugin_name);
                if (!akey.empty()) {
                    pre_deceased.push_back(PreDeceasedSyncCommand{n.uid, std::move(akey)});
                }
            }
        }

        dlc_stops = manifest_.runtime_dlc_quests_to_stop;
        doors_to_unlock = manifest_.runtime_unlock_doors;
        persist_state_.last_game_days_passed = current_game_days;
        persist_state_.world_initialized = true;
        paused_ = false;
    }

    // Apply initial clean-world state on engine thread without holding state_mutex_
    backend_.reset_virtual_npc_toggle_outcomes();
    if (!extra_patron_disable.empty()) {
        (void)backend_.set_virtual_npc_enabled(extra_patron_disable, false);
    }
    if (!statue_disables.empty()) {
        std::unordered_set<std::string> nearby_enter_keys;
        if (statue_enabled && !use_active_list_probe) {
            for (const auto& sample : backend_.query_nearby_non_activatable_statues(statue_search_radius)) {
                if (!sample.deity_key.empty() && sample.surface_distance <= statue_enter_radius) {
                    nearby_enter_keys.insert(sample.deity_key);
                }
            }
        }
        std::vector<std::string> deferred_statue_disables;
        std::vector<std::string> dispatched_statue_disables;
        for (const auto& cmd : statue_disables) {
            if (!cmd.enable && nearby_enter_keys.contains(cmd.deity_key)) {
                continue;
            }
            if (!backend_.set_virtual_npc_enabled(cmd.entity_name, cmd.enable)) {
                if (statue_enabled) {
                    deferred_statue_disables.push_back(cmd.deity_key);
                }
            } else if (async_statue_toggles && statue_enabled) {
                dispatched_statue_disables.push_back(cmd.deity_key);
            }
        }
        if (!deferred_statue_disables.empty() || !dispatched_statue_disables.empty()) {
            std::lock_guard<std::mutex> lk(state_mutex_);
            for (const auto& key : deferred_statue_disables) {
                statue_tracker_.mark_pending_disable(key);
            }
            for (const auto& key : dispatched_statue_disables) {
                statue_tracker_.mark_toggle_dispatched(key, false);
            }
        }
    }
    if (time_scale_to_apply > 0.0) {
        (void)backend_.set_time_scale(time_scale_to_apply);
    }
    for (const auto& dq : dlc_stops) {
        (void)backend_.stop_quest(dq.form_key);
    }
    if (!doors_to_unlock.empty()) {
        (void)backend_.unlock_sandbox_doors(doors_to_unlock);
    }
    uint32_t pre_applied = 0;
    for (const auto& cmd : pre_deceased) {
        if (backend_.apply_pre_deceased(cmd)) {
            ++pre_applied;
        }
    }

    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        telemetry_.pre_deceased_applied = pre_applied;
        if (!config_.runtime_event_log_path.empty()) {
            const auto st = world_.compute_stats();
            ++event_seq_;
            pending_journal_lines_.push_back(std::format(
                "{{\"seq\":{},\"event\":\"world_boot\",\"mode\":\"new_game\",\"tick\":{},\"date_ru\":{},\"living_named\":{},\"pre_deceased_count\":{}}}",
                event_seq_,
                world_.current_tick(),
                json_str(world_.current_date().format_ru()),
                st.final_living_named,
                pre_applied
            ));
            ++telemetry_.runtime_events_emitted;
        }
    }
    cv_.notify_all();
    (void)sync_loaded_resident_replacements();
    flush_journal_buffer();
    write_live_world_state_if_due(true);
    return true;
}

CosaveResult SkyLiveRuntimeBridge::on_save(ICosaveWriter& writer) {
    CosaveResult res{};
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        paused_ = true;
        refresh_online_metrics_locked();
        sync_swapped_residents_to_persist_locked();
        const PatronPersistState patron_persist = patron_controller_.persist_state();
        res = CosaveCodec::save(world_, persist_state_, patron_persist, writer);
        if (res.ok) {
            telemetry_.cosave_bytes_last = res.bytes_written;
        }
        paused_ = false;
    }
    cv_.notify_all();
    flush_journal_buffer();
    write_live_world_state_if_due(true);
    return res;
}

CosaveResult SkyLiveRuntimeBridge::on_load(ICosaveReader& reader) {
    CosaveResult res{};
    std::vector<VirtualNpcToggleCommand> statue_disables;
    std::string extra_patron_disable;
    bool statue_enabled = false;
    const bool use_active_list_probe = backend_.supports_virtual_npc_list_query();
    const bool async_statue_toggles = backend_.has_async_virtual_npc_toggle_outcomes();
    double statue_enter_radius = 140.0;
    double statue_search_radius = 315.0;
    std::string entities_dir;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        entities_dir = config_.skyrimnet_entities_dir;
    }
    auto refreshed_entities = scan_skyrimnet_virtual_entities(entities_dir);

    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        paused_ = true;
        pending_reincarnations_.clear();
        pending_materializations_.clear();
        pending_dematerializations_.clear();
        materialized_actors_.clear();
        online_terrain_indices_.clear();
        pending_journal_lines_.clear();
        pending_sim_ticks_ = 0;
        pending_time_scale_apply_ = false;
        statue_enabled = config_.enable_statue_proximity;
        statue_enter_radius = config_.statue_proximity_radius;
        statue_search_radius = config_.statue_exit_radius + 140.0;
        if (!statue_enabled && patron_controller_.is_window_open()) {
            extra_patron_disable = patron_controller_.persist_state().patron_entity_name;
        }
        auto prev_active = statue_tracker_.reset();
        statue_startup_probe_pending_ = false;
        statue_startup_probe_in_flight_ = false;
        statue_startup_probe_attempts_ = 0;
        statue_startup_probe_wait_pumps_ = 0;

        PatronPersistState loaded_patron{};
        res = CosaveCodec::load(world_, persist_state_, loaded_patron, reader);
        if (res.ok) {
            patron_controller_.set_overlay_entities(refreshed_entities);
            patron_controller_.restore_state(loaded_patron, true);
            statue_tracker_.set_entity_map(std::move(refreshed_entities));
            if (loaded_patron.initialized && !loaded_patron.patron_deity_key.empty()) {
                statue_tracker_.ensure_entity_mapping(
                    loaded_patron.patron_deity_key,
                    loaded_patron.patron_entity_name
                );
            }
            statue_tracker_.set_async_outcomes_enabled(async_statue_toggles);
            if (statue_enabled && use_active_list_probe) {
                statue_startup_probe_pending_ = true;
                statue_disables.clear();
            } else if (statue_enabled) {
                statue_disables = statue_tracker_.disable_all_known();
                std::unordered_set<std::string> seen_keys;
                seen_keys.reserve(statue_disables.size());
                for (const auto& cmd : statue_disables) {
                    seen_keys.insert(cmd.deity_key);
                }
                for (auto& cmd : prev_active) {
                    if (seen_keys.insert(cmd.deity_key).second) {
                        statue_disables.push_back(std::move(cmd));
                    }
                }
            } else {
                statue_disables = std::move(prev_active);
            }
            swapped_resident_set_.clear();
            for (uint32_t ridx : persist_state_.swapped_resident_indices) {
                swapped_resident_set_.insert(ridx);
            }
            resident_sync_pump_counter_ = 0;
            pending_full_actor_sanitize_ = true;

            for (const auto& t : world_.terrains()) {
                if (t.sim_mode == SimMode::Online) {
                    online_terrain_indices_.insert(t.index);
                }
            }
            for (const auto& sq : world_.squads()) {
                if (sq.state == SquadState::Disbanded || sq.sim_mode != SimMode::Online) {
                    continue;
                }
                std::vector<uint32_t> uids;
                uids.reserve(sq.member_npc_uids.size() + sq.passenger_npc_uids.size());
                for (uint32_t u : sq.member_npc_uids) uids.push_back(u);
                for (uint32_t u : sq.passenger_npc_uids) {
                    if (std::find(uids.begin(), uids.end(), u) == uids.end()) uids.push_back(u);
                }
                for (uint32_t uid : uids) {
                    const NpcRecord* n = world_.find_npc_by_uid(uid);
                    if (!n || !n->alive) continue;
                    EngineFormKey actor_key = EngineFormKey::parse(n->form_key, manifest_.plugin_name);
                    EngineFormKey ref_key = n->is_migrant ? resolve_migrant_ref_key(n->migrant_slot_id) : EngineFormKey{};
                    if (!n->is_migrant) {
                        if (auto it = stock_npc_to_resident_idx_.find(canonical_form_key_lower(actor_key));
                            it != stock_npc_to_resident_idx_.end()) {
                            const auto& spec = manifest_.resident_replacements[it->second];
                            if (swapped_resident_set_.contains(spec.resident_index)) {
                                actor_key = spec.new_npc;
                                ref_key = spec.new_achr;
                            }
                        }
                    }
                    materialized_actors_[uid] = TrackedOnlineActor{
                        uid,
                        sq.id,
                        std::move(actor_key),
                        std::move(ref_key),
                        n->is_migrant,
                        n->gold,
                    };
                }
            }
            for (const auto& n : world_.npcs()) {
                if (!n.alive || !n.is_migrant || n.squad_id != 0) continue;
                if (!online_terrain_indices_.contains(n.current_terrain_idx)) continue;
                if (materialized_actors_.contains(n.uid)) continue;
                materialized_actors_[n.uid] = TrackedOnlineActor{
                    n.uid,
                    0U,
                    EngineFormKey::parse(n.form_key, manifest_.plugin_name),
                    resolve_migrant_ref_key(n.migrant_slot_id),
                    true,
                    n.gold,
                };
            }

            telemetry_.cosave_bytes_last = res.bytes_read;
            telemetry_.residents_swapped = static_cast<uint32_t>(swapped_resident_set_.size());
            (void)world_.consume_materialize_events();
            (void)world_.consume_reincarnation_events();
            last_emitted_chronicle_id_ = world_.chronicle().next_id() > 0 ? (world_.chronicle().next_id() - 1U) : 0U;
            boot_chronicle_id_ = last_emitted_chronicle_id_;
            pending_reload_migrant_check_ = true;
            last_player_in_interior_ = false;
            last_exterior_terrain_id_.clear();
            has_pending_rare_deity_enable_ = false;
            pending_rare_need_enable_ = false;
            has_pending_rare_narration_ = false;
            last_live_export_tick_ = world_.current_tick();
            focus_dirty_ = true;
            pending_time_scale_apply_ = (config_.time_scale > 0.0);
            refresh_online_metrics_locked();
            if (!config_.runtime_event_log_path.empty()) {
                const auto st = world_.compute_stats();
                ++event_seq_;
                pending_journal_lines_.push_back(std::format(
                    "{{\"seq\":{},\"event\":\"world_boot\",\"mode\":\"load\",\"tick\":{},\"date_ru\":{},\"living_named\":{},\"pre_deceased_count\":0}}",
                    event_seq_,
                    world_.current_tick(),
                    json_str(world_.current_date().format_ru()),
                    st.final_living_named
                ));
                ++telemetry_.runtime_events_emitted;
            }
        } else {
            statue_disables = std::move(prev_active);
        }
        paused_ = false;
    }
    cv_.notify_all();
    backend_.reset_virtual_npc_toggle_outcomes();
    if (!extra_patron_disable.empty()) {
        (void)backend_.set_virtual_npc_enabled(extra_patron_disable, false);
    }
    if (!statue_disables.empty()) {
        std::unordered_set<std::string> nearby_enter_keys;
        if (res.ok && statue_enabled && !use_active_list_probe) {
            for (const auto& sample : backend_.query_nearby_non_activatable_statues(statue_search_radius)) {
                if (!sample.deity_key.empty() && sample.surface_distance <= statue_enter_radius) {
                    nearby_enter_keys.insert(sample.deity_key);
                }
            }
        }
        std::vector<std::string> deferred_statue_disables;
        std::vector<std::string> dispatched_statue_disables;
        for (const auto& cmd : statue_disables) {
            if (!cmd.enable && nearby_enter_keys.contains(cmd.deity_key)) {
                continue;
            }
            if (!backend_.set_virtual_npc_enabled(cmd.entity_name, cmd.enable)) {
                if (res.ok && statue_enabled) {
                    deferred_statue_disables.push_back(cmd.deity_key);
                }
            } else if (async_statue_toggles && res.ok && statue_enabled) {
                dispatched_statue_disables.push_back(cmd.deity_key);
            }
        }
        if (!deferred_statue_disables.empty() || !dispatched_statue_disables.empty()) {
            std::lock_guard<std::mutex> lk(state_mutex_);
            for (const auto& key : deferred_statue_disables) {
                statue_tracker_.mark_pending_disable(key);
            }
            for (const auto& key : dispatched_statue_disables) {
                statue_tracker_.mark_toggle_dispatched(key, false);
            }
        }
    }
    if (res.ok) {
        (void)sync_loaded_resident_replacements();
        flush_journal_buffer();
        write_live_world_state_if_due(true);
    }
    return res;
}

void SkyLiveRuntimeBridge::on_revert() {
    std::vector<VirtualNpcToggleCommand> statue_disables;
    std::string extra_patron_disable;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        pending_reincarnations_.clear();
        pending_materializations_.clear();
        pending_dematerializations_.clear();
        materialized_actors_.clear();
        online_terrain_indices_.clear();
        pending_journal_lines_.clear();
        pending_sim_ticks_ = 0;
        pending_reload_migrant_check_ = false;
        last_player_in_interior_ = false;
        last_exterior_terrain_id_.clear();
        has_pending_rare_deity_enable_ = false;
        pending_rare_need_enable_ = false;
        has_pending_rare_narration_ = false;
        boot_chronicle_id_ = 0;
        last_emitted_chronicle_id_ = 0;
        last_live_export_tick_ = 0;
        focus_dirty_ = false;
        pending_time_scale_apply_ = false;
        if (!config_.enable_statue_proximity && patron_controller_.is_window_open()) {
            extra_patron_disable = patron_controller_.persist_state().patron_entity_name;
        }
        patron_controller_.reset(false);
        statue_disables = statue_tracker_.reset();
        statue_startup_probe_pending_ = false;
        statue_startup_probe_in_flight_ = false;
        statue_startup_probe_attempts_ = 0;
        statue_startup_probe_wait_pumps_ = 0;
        swapped_resident_set_.clear();
        resident_sync_pump_counter_ = 0;
        pending_full_actor_sanitize_ = true;
        telemetry_ = {};
        persist_state_ = {};
        world_ = SkyLiveWorld{};
    }
    backend_.reset_virtual_npc_toggle_outcomes();
    if (!extra_patron_disable.empty()) {
        (void)backend_.set_virtual_npc_enabled(extra_patron_disable, false);
    }
    for (const auto& cmd : statue_disables) {
        (void)backend_.set_virtual_npc_enabled(cmd.entity_name, cmd.enable);
    }
}

void SkyLiveRuntimeBridge::start_worker() {
    std::lock_guard<std::mutex> lk(state_mutex_);
    if (worker_running_) return;
    stop_requested_ = false;
    worker_running_ = true;
    worker_ = std::thread(&SkyLiveRuntimeBridge::worker_loop, this);
}

void SkyLiveRuntimeBridge::stop_worker() {
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (!worker_running_) return;
        stop_requested_ = true;
    }
    cv_.notify_all();
    if (worker_.joinable()) {
        worker_.join();
    }
    std::lock_guard<std::mutex> lk(state_mutex_);
    worker_running_ = false;
    stop_requested_ = false;
}

bool SkyLiveRuntimeBridge::is_worker_running() const {
    std::lock_guard<std::mutex> lk(state_mutex_);
    return worker_running_;
}

void SkyLiveRuntimeBridge::worker_loop() {
    std::unique_lock<std::mutex> lk(state_mutex_);
    while (!stop_requested_) {
        cv_.wait_for(lk, std::chrono::milliseconds(std::max<uint32_t>(10U, config_.worker_poll_ms)), [&] {
            return stop_requested_ || (!paused_ && (pending_sim_ticks_ > 0 || focus_dirty_));
        });
        if (stop_requested_) break;
        if (!paused_ && persist_state_.world_initialized && (pending_sim_ticks_ > 0 || focus_dirty_)) {
            run_worker_iteration_locked();
        }
    }
}

void SkyLiveRuntimeBridge::run_worker_iteration_locked() {
    if (!persist_state_.world_initialized) return;

    const uint32_t batch_ticks = std::min(pending_sim_ticks_, config_.max_ticks_per_pump);
    for (uint32_t i = 0; i < batch_ticks; ++i) {
        world_.step_tick();
        ++telemetry_.ticks_processed;
    }
    pending_sim_ticks_ -= batch_ticks;

    if (focus_dirty_ || batch_ticks > 0) {
        world_.set_player_focus(
            pending_focus_x_,
            pending_focus_y_,
            config_.online_radius,
            config_.offline_radius,
            pending_focus_solstheim_
        );
        focus_dirty_ = false;
    }

    enqueue_sim_events_locked();
    enqueue_terrain_residents_locked();
    refresh_online_metrics_locked();
}

void SkyLiveRuntimeBridge::enqueue_terrain_residents_locked() {
    auto is_queued_mat = [&](uint32_t uid) {
        for (const auto& mc : pending_materializations_) {
            if (mc.npc_uid == uid) return true;
        }
        return false;
    };

    for (const auto& t : world_.terrains()) {
        const bool was_online = online_terrain_indices_.contains(t.index);
        if (t.sim_mode == SimMode::Online && !was_online) {
            online_terrain_indices_.insert(t.index);
            for (const auto& n : world_.npcs()) {
                if (!n.alive || !n.is_migrant || n.squad_id != 0 || n.current_terrain_idx != t.index) continue;
                if (materialized_actors_.contains(n.uid) || is_queued_mat(n.uid)) continue;
                MaterializeNpcCommand cmd;
                cmd.squad_id = 0;
                cmd.npc_uid = n.uid;
                cmd.actor_key = EngineFormKey::parse(n.form_key, manifest_.plugin_name);
                cmd.ref_key = resolve_migrant_ref_key(n.migrant_slot_id);
                cmd.is_migrant = true;
                cmd.slot_id = n.migrant_slot_id;
                cmd.display_name_ru = n.name_ru;
                cmd.level = n.level;
                cmd.initial_gold = n.gold;
                cmd.package_local_id = manifest_.package_for(world_.resolve_npc_package_kind(n.uid));
                cmd.x = t.x;
                cmd.y = t.y;
                cmd.on_solstheim = t.is_solstheim;
                pending_materializations_.push_front(std::move(cmd));
            }
        } else if (t.sim_mode == SimMode::Offline && was_online) {
            online_terrain_indices_.erase(t.index);
            for (const auto& [uid, tr] : materialized_actors_) {
                if (tr.squad_id != 0) continue;
                const NpcRecord* n = world_.find_npc_by_uid(uid);
                if (!n || n->current_terrain_idx != t.index) continue;
                DematerializeNpcCommand dcmd;
                dcmd.squad_id = 0;
                dcmd.npc_uid = uid;
                dcmd.actor_key = tr.actor_key;
                dcmd.ref_key = tr.ref_key;
                dcmd.is_migrant = tr.is_migrant;
                dcmd.holding_cell_local_id = manifest_.holding_cell_local_id;
                pending_dematerializations_.push_back(std::move(dcmd));
            }
        }
    }
}

void SkyLiveRuntimeBridge::queue_reincarnation_journal_locked(const MigrantReincarnationEvent& rev) {
    if (config_.runtime_event_log_path.empty()) return;

    const NpcRecord* new_npc = world_.find_npc_by_uid(rev.new_uid);
    const NpcRecord* prev_npc = nullptr;
    for (const auto& n : world_.npcs()) {
        if (!n.is_migrant || n.migrant_slot_id != static_cast<int32_t>(rev.slot_id)) continue;
        if (n.uid == rev.new_uid || n.migrant_generation >= rev.generation) continue;
        if (!prev_npc || n.migrant_generation > prev_npc->migrant_generation ||
            (n.migrant_generation == prev_npc->migrant_generation && n.uid > prev_npc->uid)) {
            prev_npc = &n;
        }
    }

    const EngineFormKey ref_key = resolve_migrant_ref_key(static_cast<int32_t>(rev.slot_id));
    std::string faction_id;
    std::string home_tid;
    std::string home_ru;
    std::string race = "Nord";
    std::string gender = "M";
    std::string origin_prov;
    std::string arrival_reason;
    int32_t gold = 30;
    std::string fk = rev.form_key;

    if (new_npc) {
        if (!new_npc->form_key.empty()) fk = new_npc->form_key;
        race = new_npc->race;
        gender = gender_char_to_str(new_npc->gender);
        gold = new_npc->gold;
        origin_prov = new_npc->origin_province_ru;
        arrival_reason = new_npc->arrival_reason_ru;
        faction_id = world_.factions().get(new_npc->faction_idx).id;
        if (new_npc->home_terrain_idx < world_.terrains().size()) {
            const auto& ht = world_.terrains()[new_npc->home_terrain_idx];
            home_tid = ht.id;
            home_ru = ht.name_ru;
        }
    }

    ++event_seq_;
    pending_journal_lines_.push_back(std::format(
        "{{\"seq\":{},\"event\":\"migrant_reincarnation\",\"tick\":{},\"date_ru\":{},"
        "\"slot_id\":{},\"generation\":{},\"form_key\":{},\"ref_form_key\":{},"
        "\"new_uid\":{},\"new_name_ru\":{},\"race\":{},\"gender\":{},\"role\":{},"
        "\"level\":{},\"gold\":{},\"faction_id\":{},\"origin_province_ru\":{},\"arrival_reason_ru\":{},"
        "\"home_terrain_id\":{},\"home_terrain_ru\":{},\"prev_uid\":{},\"prev_generation\":{},\"prev_name_ru\":{}}}",
        event_seq_,
        world_.current_tick(),
        json_str(world_.current_date().format_ru()),
        rev.slot_id,
        rev.generation,
        json_str(fk),
        json_str(ref_key.to_string()),
        rev.new_uid,
        json_str(rev.new_name_ru),
        json_str(race),
        json_str(gender),
        json_str(to_string(rev.role)),
        rev.level,
        gold,
        json_str(faction_id),
        json_str(origin_prov),
        json_str(arrival_reason),
        json_str(home_tid),
        json_str(home_ru),
        prev_npc ? prev_npc->uid : 0U,
        prev_npc ? prev_npc->migrant_generation : 0U,
        json_str(prev_npc ? std::string_view(prev_npc->name_ru) : std::string_view{})
    ));
    ++telemetry_.runtime_events_emitted;
}

void SkyLiveRuntimeBridge::queue_chronicle_events_locked() {
    if (config_.runtime_event_log_path.empty()) return;

    for (const auto& ce : world_.chronicle().entries()) {
        if (ce.id <= last_emitted_chronicle_id_) continue;
        last_emitted_chronicle_id_ = ce.id;

        std::string tid;
        std::string tru;
        if (ce.terrain_idx < world_.terrains().size()) {
            const auto& t = world_.terrains()[ce.terrain_idx];
            tid = t.id;
            tru = t.name_ru;
        }

        std::string fks_json = "[";
        bool first_fk = true;
        for (uint32_t uid : ce.involved_npc_uids) {
            const NpcRecord* n = world_.find_npc_by_uid(uid);
            if (!n || n->form_key.empty()) continue;
            if (!first_fk) fks_json += ',';
            first_fk = false;
            fks_json += json_str(n->form_key);
        }
        fks_json += ']';

        ++event_seq_;
        pending_journal_lines_.push_back(std::format(
            "{{\"seq\":{},\"event\":\"chronicle_entry\",\"chronicle_id\":{},\"tick\":{},\"date_ru\":{},"
            "\"kind\":{},\"importance\":{},\"terrain_id\":{},\"terrain_ru\":{},\"summary_ru\":{},\"involved_form_keys\":{}}}",
            event_seq_,
            ce.id,
            ce.tick,
            json_str(ce.date_ru),
            json_str(to_string(ce.kind)),
            static_cast<unsigned>(ce.importance),
            json_str(tid),
            json_str(tru),
            json_str(ce.summary_ru),
            fks_json
        ));
        ++telemetry_.runtime_events_emitted;
    }
}

std::string SkyLiveRuntimeBridge::resolve_player_terrain_id_locked(
    const PlayerContextSnapshot& player_ctx,
    const PlayerFocusState& focus
) const {
    if (ascii_icase_contains(player_ctx.cell_edid, "SkyLive_HoldingCell")) {
        if (!last_exterior_terrain_id_.empty()) {
            return last_exterior_terrain_id_;
        }
        return {};
    }
    if (!player_ctx.location_edid.empty()) {
        const int32_t idx = world_.find_terrain_index(player_ctx.location_edid);
        if (idx >= 0 && static_cast<size_t>(idx) < world_.terrains().size()) {
            return world_.terrains()[static_cast<size_t>(idx)].id;
        }
    }

    // AE 1.6.1170 fallback when BGSLocation::GetFormEditorID() is empty: match cell/worldspace/location_ru
    auto match_terrain_hint = [&](std::string_view needle) -> std::string {
        if (needle.empty()) return {};
        for (const auto& t : world_.terrains()) {
            if (!t.name_ru.empty() && ascii_icase_eq(t.name_ru, needle)) {
                return t.id;
            }
            if (!t.id.empty() && ascii_icase_eq(t.id, needle)) {
                return t.id;
            }
        }
        for (const auto& t : world_.terrains()) {
            if (!t.name_ru.empty() && needle.size() >= 6U && ascii_icase_contains(t.name_ru, needle)) {
                return t.id;
            }
            if (!t.id.empty() && needle.size() >= 6U && ascii_icase_contains(t.id, needle)) {
                return t.id;
            }
        }
        return {};
    };

    if (!player_ctx.location_ru.empty()) {
        if (auto matched = match_terrain_hint(player_ctx.location_ru); !matched.empty()) {
            return matched;
        }
    }

    struct CityHint {
        std::string_view pat;
        std::string_view terrain_pat;
    };
    static constexpr CityHint kCityHints[] = {
        {"Solitude", "Solitude"},
        {"BluePalace", "Solitude"},
        {"Dour", "Solitude"},
        {"Солитьюд", "Solitude"},
        {"Синий дворец", "Solitude"},
        {"Whiterun", "Whiterun"},
        {"Dragonsreach", "Whiterun"},
        {"Вайтран", "Whiterun"},
        {"Драконий Предел", "Whiterun"},
        {"Windhelm", "Windhelm"},
        {"Виндхельм", "Windhelm"},
        {"Riften", "Riften"},
        {"Mistveil", "Riften"},
        {"Рифтен", "Riften"},
        {"Markarth", "Markarth"},
        {"Understone", "Markarth"},
        {"Маркарт", "Markarth"},
        {"Falkreath", "Falkreath"},
        {"Фолкрит", "Falkreath"},
        {"Morthal", "Morthal"},
        {"Морфал", "Morthal"},
        {"Dawnstar", "Dawnstar"},
        {"Данстар", "Dawnstar"},
        {"Winterhold", "Winterhold"},
        {"Винтерхолд", "Winterhold"},
        {"RavenRock", "RavenRock"},
        {"Solstheim", "RavenRock"},
        {"Воронья Скала", "RavenRock"},
        {"Солстхейм", "RavenRock"},
    };
    for (const auto& ch : kCityHints) {
        if (ascii_icase_contains(player_ctx.cell_edid, ch.pat) ||
            ascii_icase_contains(player_ctx.worldspace_edid, ch.pat) ||
            ascii_icase_contains(player_ctx.location_ru, ch.pat)) {
            for (const auto& t : world_.terrains()) {
                if (ascii_icase_contains(t.id, ch.terrain_pat)) {
                    return t.id;
                }
            }
        }
    }

    if (player_ctx.in_interior && !last_exterior_terrain_id_.empty()) {
        return last_exterior_terrain_id_;
    }

    if (focus.valid && !world_.terrains().empty()) {
        const uint32_t nidx = world_.nearest_terrain_index(focus.x, focus.y, focus.on_solstheim);
        if (nidx < world_.terrains().size()) {
            return world_.terrains()[nidx].id;
        }
    }
    if (!world_.terrains().empty() && (pending_focus_x_ != 0.0 || pending_focus_y_ != 0.0)) {
        const uint32_t nidx = world_.nearest_terrain_index(pending_focus_x_, pending_focus_y_, pending_focus_solstheim_);
        if (nidx < world_.terrains().size()) {
            return world_.terrains()[nidx].id;
        }
    }
    return {};
}

void SkyLiveRuntimeBridge::queue_patron_events_locked(const std::vector<PatronPendingEvent>& events) {
    if (config_.runtime_event_log_path.empty() || events.empty()) {
        return;
    }
    const auto& ps = patron_controller_.persist_state();
    const uint64_t tick = world_.current_tick();
    const std::string date_ru = world_.current_date().format_ru();

    for (const auto& ev : events) {
        const double safe_favor = std::isfinite(ev.favor_pct) ? ev.favor_pct : 0.0;
        switch (ev.kind) {
            case PatronPendingEvent::Kind::DestinyInit: {
                std::string eq_json = "[";
                for (size_t i = 0; i < ev.player_snapshot.equipped_items.size(); ++i) {
                    if (i > 0) eq_json += ',';
                    eq_json += json_str(ev.player_snapshot.equipped_items[i]);
                }
                eq_json += ']';
                ++event_seq_;
                pending_journal_lines_.push_back(std::format(
                    "{{\"seq\":{},\"event\":\"player_destiny_init\",\"destiny_save_id\":{},"
                    "\"player_name\":{},\"player_race_edid\":{},\"player_race_ru\":{},\"player_gender\":{},"
                    "\"start_cell_edid\":{},\"start_location_edid\":{},\"start_location_ru\":{},"
                    "\"equipped_items\":{},\"patron_deity_key\":{},\"patron_entity_name\":{},\"patron_display_name_ru\":{},"
                    "\"patron_origin\":{},\"faith_state\":{},\"favor_pct\":{:.2f},\"is_rare_wintersun_deity\":{},"
                    "\"tick\":{},\"date_ru\":{}}}",
                    event_seq_,
                    json_str(ps.destiny_save_id),
                    json_str(ev.player_snapshot.player_name),
                    json_str(ev.player_snapshot.player_race_edid),
                    json_str(ev.player_snapshot.player_race_ru),
                    json_str(ev.player_snapshot.is_female ? "female" : "male"),
                    json_str(ev.player_snapshot.cell_edid),
                    json_str(ev.player_snapshot.location_edid),
                    json_str(ev.player_snapshot.location_ru),
                    eq_json,
                    json_str(ps.patron_deity_key),
                    json_str(ps.patron_entity_name),
                    json_str(ps.patron_display_name_ru),
                    json_str(patron_origin_to_string(ps.origin)),
                    json_str(faith_state_to_string(ps.faith_state)),
                    safe_favor,
                    ev.is_rare_wintersun_deity ? "true" : "false",
                    tick,
                    json_str(date_ru)
                ));
                ++telemetry_.runtime_events_emitted;
                break;
            }
            case PatronPendingEvent::Kind::StateUpdate: {
                std::string rival_ru;
                if (!ps.rival_deity_key.empty()) {
                    if (const DeityInfo* rinfo = find_deity_info(ps.rival_deity_key)) {
                        rival_ru = rinfo->display_name_ru;
                    } else {
                        rival_ru = ps.rival_deity_key;
                    }
                }
                ++event_seq_;
                pending_journal_lines_.push_back(std::format(
                    "{{\"seq\":{},\"event\":\"patron_state_update\",\"destiny_save_id\":{},"
                    "\"patron_deity_key\":{},\"patron_entity_name\":{},\"patron_display_name_ru\":{},"
                    "\"faith_state\":{},\"rival_deity_key\":{},\"rival_display_name_ru\":{},"
                    "\"ever_betrayed\":{},\"favor_pct\":{:.2f},\"tick\":{},\"date_ru\":{}}}",
                    event_seq_,
                    json_str(ps.destiny_save_id),
                    json_str(ps.patron_deity_key),
                    json_str(ps.patron_entity_name),
                    json_str(ps.patron_display_name_ru),
                    json_str(faith_state_to_string(ps.faith_state)),
                    json_str(ps.rival_deity_key),
                    json_str(rival_ru),
                    ps.ever_betrayed ? "true" : "false",
                    safe_favor,
                    tick,
                    json_str(date_ru)
                ));
                ++telemetry_.runtime_events_emitted;
                break;
            }
            case PatronPendingEvent::Kind::LocationProbe: {
                ++event_seq_;
                pending_journal_lines_.push_back(std::format(
                    "{{\"seq\":{},\"event\":\"player_location_probe\",\"destiny_save_id\":{},"
                    "\"cell_edid\":{},\"location_edid\":{},\"location_ru\":{},\"terrain_id\":{},"
                    "\"is_interior\":{},\"is_dungeon\":{},\"player_level\":{},\"tick\":{}}}",
                    event_seq_,
                    json_str(ps.destiny_save_id),
                    json_str(ev.player_snapshot.cell_edid),
                    json_str(ev.player_snapshot.location_edid),
                    json_str(ev.player_snapshot.location_ru),
                    json_str(ev.resolved_terrain_id),
                    ev.player_snapshot.in_interior ? "true" : "false",
                    ev.player_snapshot.in_dungeon ? "true" : "false",
                    ev.player_snapshot.level,
                    tick
                ));
                ++telemetry_.runtime_events_emitted;
                break;
            }
            case PatronPendingEvent::Kind::WhisperFired: {
                const std::string& loc_ru = !ev.player_snapshot.location_ru.empty()
                    ? ev.player_snapshot.location_ru
                    : ev.player_snapshot.cell_edid;
                ++event_seq_;
                pending_journal_lines_.push_back(std::format(
                    "{{\"seq\":{},\"event\":\"patron_whisper_fired\",\"destiny_save_id\":{},"
                    "\"patron_deity_key\":{},\"trigger_kind\":{},\"faith_state\":{},"
                    "\"location_ru\":{},\"tick\":{}}}",
                    event_seq_,
                    json_str(ps.destiny_save_id),
                    json_str(ps.patron_deity_key),
                    json_str(ev.trigger_kind),
                    json_str(faith_state_to_string(ps.faith_state)),
                    json_str(loc_ru),
                    tick
                ));
                ++telemetry_.runtime_events_emitted;
                break;
            }
        }
    }
}

void SkyLiveRuntimeBridge::queue_npc_death_journal_locked(
    const NpcRecord& victim,
    const std::string& killer_fk,
    const std::string& killer_desc_ru,
    uint32_t terrain_idx,
    const std::vector<uint32_t>& prior_friends
) {
    if (config_.runtime_event_log_path.empty()) return;

    std::string tid;
    std::string tru;
    if (terrain_idx < world_.terrains().size()) {
        const auto& t = world_.terrains()[terrain_idx];
        tid = t.id;
        tru = t.name_ru;
    }

    const uint32_t killer_uid = victim.death_info.killer_uid;
    std::string resolved_killer_fk = killer_fk;
    std::string killer_name_ru;
    if (killer_uid != 0) {
        if (const NpcRecord* kn = world_.find_npc_by_uid(killer_uid)) {
            if (resolved_killer_fk.empty()) resolved_killer_fk = kn->form_key;
            killer_name_ru = kn->name_ru;
        }
    }

    std::string feuds_json = "[";
    bool first_feud = true;
    if (killer_uid != 0) {
        for (uint32_t fuid : prior_friends) {
            const NpcRecord* fn = world_.find_npc_by_uid(fuid);
            if (!fn || !fn->alive) continue;
            bool has_feud = false;
            for (const auto& rel : fn->relationships) {
                if (rel.target_uid == killer_uid && rel.kind == RelationshipKind::BloodFeud) {
                    has_feud = true;
                    break;
                }
            }
            if (!has_feud) continue;
            if (!first_feud) feuds_json += ',';
            first_feud = false;
            feuds_json += std::format(
                "{{\"uid\":{},\"form_key\":{},\"name_ru\":{}}}",
                fn->uid,
                json_str(fn->form_key),
                json_str(fn->name_ru)
            );
        }
    }
    feuds_json += ']';

    ++event_seq_;
    pending_journal_lines_.push_back(std::format(
        "{{\"seq\":{},\"event\":\"npc_death\",\"tick\":{},\"date_ru\":{},"
        "\"victim_uid\":{},\"victim_form_key\":{},\"victim_name_ru\":{},\"victim_role\":{},"
        "\"is_migrant\":{},\"migrant_slot_id\":{},\"killer_form_key\":{},\"killer_name_ru\":{},\"killer_desc_ru\":{},"
        "\"terrain_id\":{},\"terrain_ru\":{},\"blood_feud_holders\":{}}}",
        event_seq_,
        world_.current_tick(),
        json_str(world_.current_date().format_ru()),
        victim.uid,
        json_str(victim.form_key),
        json_str(victim.name_ru),
        json_str(to_string(victim.role)),
        victim.is_migrant ? "true" : "false",
        victim.migrant_slot_id,
        json_str(resolved_killer_fk),
        json_str(killer_name_ru),
        json_str(killer_desc_ru),
        json_str(tid),
        json_str(tru),
        feuds_json
    ));
    ++telemetry_.runtime_events_emitted;
}

void SkyLiveRuntimeBridge::flush_journal_buffer() {
    std::string log_path;
    std::vector<std::string> lines;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (config_.runtime_event_log_path.empty() || pending_journal_lines_.empty()) {
            return;
        }
        log_path = config_.runtime_event_log_path;
        lines.swap(pending_journal_lines_);
    }

    std::lock_guard<std::mutex> jlk(journal_mutex_);
    std::filesystem::path p(log_path);
    if (p.has_parent_path()) {
        std::error_code ec;
        std::filesystem::create_directories(p.parent_path(), ec);
    }
    std::ofstream ofs(p, std::ios::app | std::ios::binary);
    if (!ofs) {
        std::lock_guard<std::mutex> lk(state_mutex_);
        pending_journal_lines_.insert(
            pending_journal_lines_.begin(),
            std::make_move_iterator(lines.begin()),
            std::make_move_iterator(lines.end())
        );
        return;
    }
    for (const auto& ln : lines) {
        ofs.write(ln.data(), static_cast<std::streamsize>(ln.size()));
        ofs.put('\n');
    }
    ofs.flush();
    if (!ofs) {
        std::lock_guard<std::mutex> lk(state_mutex_);
        pending_journal_lines_.insert(
            pending_journal_lines_.begin(),
            std::make_move_iterator(lines.begin()),
            std::make_move_iterator(lines.end())
        );
    }
}

std::string SkyLiveRuntimeBridge::build_live_world_state_json_locked() const {
    const auto st = world_.compute_stats();
    const std::string date_ru = world_.current_date().format_ru();

    std::vector<const NpcRecord*> living_npcs;
    living_npcs.reserve(world_.npcs().size());
    for (const auto& n : world_.npcs()) {
        if (n.alive) living_npcs.push_back(&n);
    }
    std::sort(living_npcs.begin(), living_npcs.end(), [](const NpcRecord* a, const NpcRecord* b) {
        if (a->fame != b->fame) return a->fame > b->fame;
        if (a->completed_contracts != b->completed_contracts) {
            return a->completed_contracts > b->completed_contracts;
        }
        return a->uid < b->uid;
    });

    std::string heroes_json = "[";
    const size_t max_heroes = std::min<size_t>(8U, living_npcs.size());
    for (size_t i = 0; i < max_heroes; ++i) {
        const NpcRecord* h = living_npcs[i];
        std::string htid;
        std::string htru;
        if (h->home_terrain_idx < world_.terrains().size()) {
            htid = world_.terrains()[h->home_terrain_idx].id;
            htru = world_.terrains()[h->home_terrain_idx].name_ru;
        }
        if (i > 0) heroes_json += ',';
        heroes_json += std::format(
            "{{\"uid\":{},\"form_key\":{},\"name_ru\":{},\"role\":{},\"level\":{},\"fame\":{},\"completed_contracts\":{},\"home_terrain_id\":{},\"home_terrain_ru\":{}}}",
            h->uid,
            json_str(h->form_key),
            json_str(h->name_ru),
            json_str(to_string(h->role)),
            h->level,
            h->fame,
            h->completed_contracts,
            json_str(htid),
            json_str(htru)
        );
    }
    heroes_json += ']';

    std::vector<const SmartTerrain*> econ_terrains;
    for (const auto& t : world_.terrains()) {
        if ((t.type == TerrainType::City || t.type == TerrainType::Town) && t.treasury_gold > 0) {
            econ_terrains.push_back(&t);
        }
    }
    std::sort(econ_terrains.begin(), econ_terrains.end(), [](const SmartTerrain* a, const SmartTerrain* b) {
        if (a->treasury_gold != b->treasury_gold) return a->treasury_gold > b->treasury_gold;
        return a->index < b->index;
    });
    std::string econ_json = "[";
    const size_t max_econ = std::min<size_t>(8U, econ_terrains.size());
    for (size_t i = 0; i < max_econ; ++i) {
        const SmartTerrain* t = econ_terrains[i];
        const auto& owner = world_.factions().get(t->owner_faction_idx);
        if (i > 0) econ_json += ',';
        econ_json += std::format(
            "{{\"terrain_id\":{},\"name_ru\":{},\"treasury_gold\":{},\"prosperity\":{},\"owner_ru\":{}}}",
            json_str(t->id),
            json_str(t->name_ru),
            t->treasury_gold,
            t->prosperity,
            json_str(owner.name_ru)
        );
    }
    econ_json += ']';

    std::string contracts_json = "[";
    size_t contract_count = 0;
    std::unordered_map<uint32_t, std::vector<const WorldTask*>> open_tasks_by_terrain;
    for (const auto& wt : world_.task_board().all()) {
        if (wt.status != TaskStatus::Open && wt.status != TaskStatus::Claimed) continue;
        open_tasks_by_terrain[wt.issuer_terrain_idx].push_back(&wt);
        if (wt.target_terrain_idx != wt.issuer_terrain_idx) {
            open_tasks_by_terrain[wt.target_terrain_idx].push_back(&wt);
        }
        if (contract_count >= 30) continue;
        std::string itid, itru, ttid, ttru;
        if (wt.issuer_terrain_idx < world_.terrains().size()) {
            itid = world_.terrains()[wt.issuer_terrain_idx].id;
            itru = world_.terrains()[wt.issuer_terrain_idx].name_ru;
        }
        if (wt.target_terrain_idx < world_.terrains().size()) {
            ttid = world_.terrains()[wt.target_terrain_idx].id;
            ttru = world_.terrains()[wt.target_terrain_idx].name_ru;
        }
        if (contract_count > 0) contracts_json += ',';
        contracts_json += std::format(
            "{{\"id\":{},\"type\":{},\"status\":{},\"title_ru\":{},\"reward_gold\":{},\"issuer_terrain_id\":{},\"issuer_terrain_ru\":{},\"target_terrain_id\":{},\"target_terrain_ru\":{}}}",
            wt.id,
            json_str(to_string(wt.type)),
            json_str(to_string(wt.status)),
            json_str(wt.title_ru),
            wt.reward_gold,
            json_str(itid),
            json_str(itru),
            json_str(ttid),
            json_str(ttru)
        );
        ++contract_count;
    }
    contracts_json += ']';

    std::string rumors_json = "[";
    const auto& entries = world_.chronicle().entries();
    const size_t rumor_take = std::min<size_t>(20U, entries.size());
    for (size_t i = 0; i < rumor_take; ++i) {
        const auto& ce = entries[entries.size() - 1U - i];
        std::string tid, tru;
        if (ce.terrain_idx < world_.terrains().size()) {
            tid = world_.terrains()[ce.terrain_idx].id;
            tru = world_.terrains()[ce.terrain_idx].name_ru;
        }
        if (i > 0) rumors_json += ',';
        rumors_json += std::format(
            "{{\"id\":{},\"tick\":{},\"date_ru\":{},\"kind\":{},\"importance\":{},\"terrain_id\":{},\"terrain_ru\":{},\"summary_ru\":{}}}",
            ce.id,
            ce.tick,
            json_str(ce.date_ru),
            json_str(to_string(ce.kind)),
            static_cast<unsigned>(ce.importance),
            json_str(tid),
            json_str(tru),
            json_str(ce.summary_ru)
        );
    }
    rumors_json += ']';

    std::string tr_map_json = "{";
    bool first_tr = true;
    for (const auto& t : world_.terrains()) {
        const auto it_ot = open_tasks_by_terrain.find(t.index);
        const bool has_tasks = (it_ot != open_tasks_by_terrain.end() && !it_ot->second.empty());
        if (!is_settled_terrain_type(t.type) && t.local_rumors.empty() && !has_tasks) {
            continue;
        }
        const auto& owner = world_.factions().get(t.owner_faction_idx);
        std::string tr_rumors = "[";
        const size_t rmax = std::min<size_t>(5U, t.local_rumors.size());
        for (size_t i = 0; i < rmax; ++i) {
            const auto& r = t.local_rumors[t.local_rumors.size() - 1U - i];
            if (i > 0) tr_rumors += ',';
            tr_rumors += json_str(r.summary_ru);
        }
        tr_rumors += ']';

        std::string tr_tasks = "[";
        if (has_tasks) {
            const size_t tmax = std::min<size_t>(4U, it_ot->second.size());
            for (size_t i = 0; i < tmax; ++i) {
                const WorldTask* wt = it_ot->second[i];
                if (i > 0) tr_tasks += ',';
                tr_tasks += std::format(
                    "{{\"id\":{},\"title_ru\":{},\"reward_gold\":{}}}",
                    wt->id,
                    json_str(wt->title_ru),
                    wt->reward_gold
                );
            }
        }
        tr_tasks += ']';

        if (!first_tr) tr_map_json += ',';
        first_tr = false;
        tr_map_json += std::format(
            "{}:{{\"name_ru\":{},\"name_en\":{},\"treasury_gold\":{},\"prosperity\":{},\"owner_ru\":{},\"recent_rumors\":{},\"open_contracts\":{}}}",
            json_str(t.id),
            json_str(t.name_ru),
            json_str(t.name_en),
            t.treasury_gold,
            t.prosperity,
            json_str(owner.name_ru),
            tr_rumors,
            tr_tasks
        );
    }
    tr_map_json += '}';

    return std::format(
        "{{\n"
        "  \"tick\": {},\n"
        "  \"date_ru\": {},\n"
        "  \"stats\": {{\n"
        "    \"living_named\": {},\n"
        "    \"baseline_deaths\": {},\n"
        "    \"migrant_deaths\": {},\n"
        "    \"total_migrants_arrived\": {},\n"
        "    \"battles_fought\": {},\n"
        "    \"dragon_raids\": {},\n"
        "    \"expeditions_completed\": {},\n"
        "    \"completed_tasks\": {}\n"
        "  }},\n"
        "  \"top_fame_npcs\": {},\n"
        "  \"top_economic_terrains\": {},\n"
        "  \"open_contracts\": {},\n"
        "  \"recent_rumors\": {},\n"
        "  \"terrain_rumors\": {}\n"
        "}}\n",
        world_.current_tick(),
        json_str(date_ru),
        st.final_living_named,
        st.baseline_deaths,
        st.migrant_deaths,
        st.total_migrants_arrived,
        st.battles_fought,
        st.dragon_raids,
        st.expeditions_completed,
        st.completed_tasks,
        heroes_json,
        econ_json,
        contracts_json,
        rumors_json,
        tr_map_json
    );
}

void SkyLiveRuntimeBridge::write_live_world_state_if_due(bool force) {
    std::string out_path;
    std::string payload;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (config_.live_state_json_path.empty() || !persist_state_.world_initialized) {
            return;
        }
        const uint64_t now_tick = world_.current_tick();
        const uint64_t interval = std::max<uint64_t>(1ULL, config_.live_state_export_interval_ticks);
        const bool due = force || now_tick < last_live_export_tick_ || (now_tick - last_live_export_tick_) >= interval;
        if (!due) return;
        last_live_export_tick_ = now_tick;
        out_path = config_.live_state_json_path;
        payload = build_live_world_state_json_locked();
    }

    std::lock_guard<std::mutex> jlk(journal_mutex_);
    std::filesystem::path dst(out_path);
    if (dst.has_parent_path()) {
        std::error_code ec;
        std::filesystem::create_directories(dst.parent_path(), ec);
    }
    std::filesystem::path tmp = out_path + ".tmp";
    {
        std::ofstream ofs(tmp, std::ios::binary | std::ios::trunc);
        if (!ofs) return;
        ofs.write(payload.data(), static_cast<std::streamsize>(payload.size()));
        ofs.flush();
        if (!ofs) return;
    }
    std::error_code ec;
    std::filesystem::rename(tmp, dst, ec);
    if (ec) {
        std::error_code copy_ec;
        std::filesystem::copy_file(
            tmp, dst, std::filesystem::copy_options::overwrite_existing, copy_ec);
        std::error_code rm_ec;
        std::filesystem::remove(tmp, rm_ec);
    }
}

void SkyLiveRuntimeBridge::flush_live_exports() {
    flush_journal_buffer();
    write_live_world_state_if_due(true);
}

void SkyLiveRuntimeBridge::enqueue_sim_events_locked() {
    auto reinc = world_.consume_reincarnation_events();
    for (const auto& rev : reinc) {
        ++persist_state_.reincarnation_epoch;
        queue_reincarnation_journal_locked(rev);
        MigrantReincarnationCommand cmd;
        cmd.slot_id = rev.slot_id;
        cmd.generation = rev.generation;
        cmd.actor_key = EngineFormKey::parse(rev.form_key, manifest_.plugin_name);
        cmd.ref_key = resolve_migrant_ref_key(static_cast<int32_t>(rev.slot_id));
        cmd.new_name_ru = rev.new_name_ru;
        cmd.level = rev.level;
        cmd.entry_x = rev.entry_x;
        cmd.entry_y = rev.entry_y;
        cmd.on_solstheim = rev.entry_on_solstheim;
        pending_reincarnations_.push_back(std::move(cmd));
    }

    queue_chronicle_events_locked();

    auto mats = world_.consume_materialize_events();
    for (const auto& mev : mats) {
        const Squad* sq = world_.find_squad(mev.squad_id);
        if (!sq || sq->state == SquadState::Disbanded) continue;

        bool sq_solstheim = false;
        if (sq->current_terrain_idx < world_.terrains().size()) {
            sq_solstheim = world_.terrains()[sq->current_terrain_idx].is_solstheim;
        }

        std::vector<uint32_t> uids;
        uids.reserve(sq->member_npc_uids.size() + sq->passenger_npc_uids.size());
        for (uint32_t u : sq->member_npc_uids) uids.push_back(u);
        for (uint32_t u : sq->passenger_npc_uids) {
            if (std::find(uids.begin(), uids.end(), u) == uids.end()) uids.push_back(u);
        }

        for (uint32_t uid : uids) {
            const NpcRecord* n = world_.find_npc_by_uid(uid);
            if (!n) continue;
            EngineFormKey actor_key = EngineFormKey::parse(n->form_key, manifest_.plugin_name);
            EngineFormKey ref_key = n->is_migrant ? resolve_migrant_ref_key(n->migrant_slot_id) : EngineFormKey{};
            std::string display_name = n->name_ru;
            if (!n->is_migrant) {
                if (auto it = stock_npc_to_resident_idx_.find(canonical_form_key_lower(actor_key));
                    it != stock_npc_to_resident_idx_.end()) {
                    const auto& spec = manifest_.resident_replacements[it->second];
                    if (swapped_resident_set_.contains(spec.resident_index)) {
                        actor_key = spec.new_npc;
                        ref_key = spec.new_achr;
                        display_name = spec.new_name_ru;
                    }
                }
            }

            if (mev.new_mode == SimMode::Online) {
                if (!n->alive) continue;
                if (materialized_actors_.contains(uid)) continue;
                PackageKind pk = world_.resolve_npc_package_kind(uid);
                MaterializeNpcCommand cmd;
                cmd.squad_id = sq->id;
                cmd.npc_uid = uid;
                cmd.actor_key = actor_key;
                cmd.ref_key = ref_key;
                cmd.is_migrant = n->is_migrant;
                cmd.slot_id = n->migrant_slot_id;
                cmd.display_name_ru = std::move(display_name);
                cmd.level = n->level;
                cmd.initial_gold = n->gold;
                cmd.package_local_id = manifest_.package_for(pk);
                cmd.x = sq->pos_x;
                cmd.y = sq->pos_y;
                cmd.on_solstheim = sq_solstheim;
                if (cmd.is_migrant) {
                    pending_materializations_.push_front(std::move(cmd));
                } else {
                    pending_materializations_.push_back(std::move(cmd));
                }
            } else {
                DematerializeNpcCommand dcmd;
                dcmd.squad_id = sq->id;
                dcmd.npc_uid = uid;
                dcmd.actor_key = actor_key;
                dcmd.ref_key = ref_key;
                dcmd.is_migrant = n->is_migrant;
                dcmd.holding_cell_local_id = manifest_.holding_cell_local_id;
                pending_dematerializations_.push_back(std::move(dcmd));
            }
        }
    }
}

void SkyLiveRuntimeBridge::refresh_online_metrics_locked() {
    persist_state_.online_squad_ids.clear();
    for (const auto& sq : world_.squads()) {
        if (sq.state != SquadState::Disbanded && sq.sim_mode == SimMode::Online) {
            persist_state_.online_squad_ids.push_back(sq.id);
        }
    }
    telemetry_.online_squads = static_cast<uint32_t>(persist_state_.online_squad_ids.size());
    telemetry_.online_npcs = static_cast<uint32_t>(materialized_actors_.size());
    telemetry_.pending_materializations = static_cast<uint32_t>(pending_materializations_.size());
    telemetry_.pending_dematerializations = static_cast<uint32_t>(pending_dematerializations_.size());
}

void SkyLiveRuntimeBridge::step_simulation_ticks(uint32_t ticks) {
    bool sync_done = false;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        pending_sim_ticks_ += ticks;
        if (!worker_running_) {
            while (pending_sim_ticks_ > 0) {
                run_worker_iteration_locked();
            }
            sync_done = true;
        }
    }
    if (sync_done) {
        flush_journal_buffer();
        write_live_world_state_if_due(false);
        return;
    }
    cv_.notify_one();
}

void SkyLiveRuntimeBridge::pump_main_thread() {
    (void)backend_.rescue_player_from_holding_cell();
    (void)backend_.process_deferred_pre_deceased();

    const PlayerFocusState focus = backend_.query_player_focus();

    std::vector<MigrantReincarnationCommand> reinc_batch;
    std::vector<MaterializeNpcCommand> mat_batch;
    std::vector<DematerializeNpcCommand> demat_batch;
    std::vector<TrackedOnlineActor> sync_targets;
    bool hud_enabled = true;
    bool statue_enabled = false;
    bool patron_enabled = false;
    bool run_resident_sync = false;
    bool reload_migrant_check = false;
    double statue_search_radius = 0.0;
    double time_scale_to_apply = 0.0;

    bool dispatch_deferred_rare_enable = false;
    std::string deferred_rare_enable_key;
    std::string deferred_rare_enable_entity;
    bool deferred_rare_need_enable = false;
    bool dispatch_deferred_rare_narr = false;
    std::string deferred_rare_narr_entity;
    std::string deferred_rare_narr_effect;
    std::string deferred_rare_narr_cue;

    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (!persist_state_.world_initialized) return;

        // Hot-reload SkyrimNet plugin settings YAML if present and modified
        if (!skyrimnet_settings_yaml_path_.empty()) {
            std::error_code yec;
            if (std::filesystem::exists(skyrimnet_settings_yaml_path_, yec) &&
                std::filesystem::is_regular_file(skyrimnet_settings_yaml_path_, yec)) {
                const auto ymtime = std::filesystem::last_write_time(skyrimnet_settings_yaml_path_, yec);
                const auto ysize = std::filesystem::file_size(skyrimnet_settings_yaml_path_, yec);
                if (!yec && (!settings_yaml_has_stat_ || ymtime != settings_yaml_last_mtime_ ||
                             ysize != settings_yaml_last_size_)) {
                    if (apply_skyrimnet_skylive_settings_yaml(skyrimnet_settings_yaml_path_, config_)) {
                        patron_controller_.update_config(config_);
                    }
                    settings_yaml_has_stat_ = true;
                    settings_yaml_last_mtime_ = ymtime;
                    settings_yaml_last_size_ = ysize;
                }
            }
        }

        hud_enabled = config_.enable_hud_notifications;
        statue_enabled = config_.enable_statue_proximity;
        patron_enabled = config_.enable_patron_voice;
        statue_search_radius = config_.statue_exit_radius + 140.0;
        reload_migrant_check = std::exchange(pending_reload_migrant_check_, false);
        if (has_pending_rare_deity_enable_) {
            dispatch_deferred_rare_enable = true;
            deferred_rare_enable_key = std::move(pending_rare_enable_deity_key_);
            deferred_rare_enable_entity = std::move(pending_rare_enable_entity_name_);
            deferred_rare_need_enable = pending_rare_need_enable_;
            has_pending_rare_deity_enable_ = false;
            pending_rare_need_enable_ = false;
        }
        if (has_pending_rare_narration_) {
            dispatch_deferred_rare_narr = true;
            deferred_rare_narr_entity = std::move(pending_rare_narr_entity_name_);
            deferred_rare_narr_effect = std::move(pending_rare_narr_voice_effect_id_);
            deferred_rare_narr_cue = std::move(pending_rare_narr_cue_ru_);
            has_pending_rare_narration_ = false;
        }
        if (!manifest_.resident_replacements.empty() || !manifest_.banish_stock_refs.empty()) {
            run_resident_sync = ((resident_sync_pump_counter_++ % 4U) == 0U);
        }

        if (focus.valid) {
            if (pending_time_scale_apply_ && config_.time_scale > 0.0) {
                time_scale_to_apply = config_.time_scale;
            }
            const double tpd = static_cast<double>(world_.config().calendar.ticks_per_day());
            const double delta_days = focus.game_days_passed - persist_state_.last_game_days_passed;
            if (delta_days > 0.0) {
                uint64_t ticks_to_add = static_cast<uint64_t>(std::floor(delta_days * tpd + 1e-6));
                if (ticks_to_add > 0) {
                    persist_state_.last_game_days_passed += static_cast<double>(ticks_to_add) / tpd;
                    const uint64_t cap = static_cast<uint64_t>(config_.max_ticks_per_pump) * 4ULL;
                    pending_sim_ticks_ = static_cast<uint32_t>(
                        std::min<uint64_t>(cap, static_cast<uint64_t>(pending_sim_ticks_) + ticks_to_add)
                    );
                }
            }
            pending_focus_x_ = focus.x;
            pending_focus_y_ = focus.y;
            pending_focus_solstheim_ = focus.on_solstheim;
            focus_dirty_ = true;
        }

        if (!worker_running_) {
            run_worker_iteration_locked();
        } else {
            cv_.notify_one();
        }

        while (!pending_reincarnations_.empty()) {
            reinc_batch.push_back(std::move(pending_reincarnations_.front()));
            pending_reincarnations_.pop_front();
        }

        const uint32_t demat_limit = std::max<uint32_t>(1U, config_.max_materializations_per_pump * 2U);
        while (!pending_dematerializations_.empty() && demat_batch.size() < demat_limit) {
            demat_batch.push_back(std::move(pending_dematerializations_.front()));
            pending_dematerializations_.pop_front();
        }

        const uint32_t mat_limit = std::max<uint32_t>(1U, config_.max_materializations_per_pump);
        while (!pending_materializations_.empty() && mat_batch.size() < mat_limit) {
            mat_batch.push_back(std::move(pending_materializations_.front()));
            pending_materializations_.pop_front();
        }

        std::unordered_set<uint32_t> unloading_uids;
        for (const auto& d : demat_batch) unloading_uids.insert(d.npc_uid);
        for (const auto& [uid, tracked] : materialized_actors_) {
            if (!unloading_uids.contains(uid)) {
                sync_targets.push_back(tracked);
            }
        }
    }

    // Execute engine operations outside lock
    bool time_scale_applied = false;
    if (time_scale_to_apply > 0.0) {
        time_scale_applied = backend_.set_time_scale(time_scale_to_apply);
    }
    uint32_t applied_reinc = 0;
    for (const auto& rc : reinc_batch) {
        if (backend_.apply_migrant_reincarnation(rc)) {
            ++applied_reinc;
            if (hud_enabled) {
                backend_.notify_hud(std::format("В Скайрим прибыл(а) {}", rc.new_name_ru));
            }
        }
    }

    std::vector<uint32_t> demat_ok_uids;
    for (const auto& dc : demat_batch) {
        if (backend_.dematerialize_npc(dc)) {
            demat_ok_uids.push_back(dc.npc_uid);
        }
    }

    if (dispatch_deferred_rare_enable && deferred_rare_need_enable && !deferred_rare_enable_entity.empty()) {
        const bool en_ok = backend_.set_virtual_npc_enabled(deferred_rare_enable_entity, true);
        if (statue_enabled && (backend_.has_async_virtual_npc_toggle_outcomes() || !en_ok)) {
            std::lock_guard<std::mutex> lk(state_mutex_);
            if (!en_ok) {
                statue_tracker_.mark_toggle_failed(deferred_rare_enable_key, true);
            } else {
                statue_tracker_.mark_toggle_dispatched(deferred_rare_enable_key, true);
            }
        }
    }
    if (dispatch_deferred_rare_narr && !deferred_rare_narr_entity.empty()) {
        (void)backend_.trigger_patron_narration(
            deferred_rare_narr_entity,
            deferred_rare_narr_effect,
            deferred_rare_narr_cue
        );
    }

    std::vector<MaterializeNpcCommand> mat_ok;
    std::vector<MaterializeNpcCommand> mat_retry;
    for (const auto& mc : mat_batch) {
        if (backend_.materialize_npc(mc)) {
            mat_ok.push_back(mc);
        } else if (mc.retry_count < 30U) {
            MaterializeNpcCommand next_mc = mc;
            ++next_mc.retry_count;
            mat_retry.push_back(std::move(next_mc));
        }
    }

    struct ActorSyncSample {
        TrackedOnlineActor tracked;
        EngineActorState state;
    };
    std::vector<ActorSyncSample> samples;
    samples.reserve(sync_targets.size());
    for (const auto& tr : sync_targets) {
        EngineActorState st = backend_.query_actor_state(tr.actor_key, tr.ref_key, tr.is_migrant);
        if (st.exists) {
            samples.push_back(ActorSyncSample{tr, st});
        }
    }

    std::vector<VirtualNpcToggleOutcome> statue_outcomes;
    std::vector<NearbyStatueSample> nearby_statues;
    VirtualNpcActiveListSnapshot probe_snap{};
    bool has_probe_snap = false;
    const bool async_statue_toggles = backend_.has_async_virtual_npc_toggle_outcomes();
    if (statue_enabled) {
        statue_outcomes = backend_.consume_virtual_npc_toggle_outcomes();
        if (backend_.supports_virtual_npc_list_query()) {
            has_probe_snap = backend_.consume_virtual_npc_active_list(probe_snap);
        }
        nearby_statues = backend_.query_nearby_non_activatable_statues(statue_search_radius);
    }

    PlayerContextSnapshot player_ctx{};
    WintersunStateSnapshot wintersun_state{};
    SkyrimNetSpeechSnapshot speech_state{};
    if (patron_enabled) {
        player_ctx = backend_.query_player_context();
        wintersun_state = backend_.query_wintersun_state();
        speech_state = backend_.poll_skyrimnet_speech_state();
    }

    constexpr uint32_t kMaxStatueStartupProbeAttempts = 12U;
    constexpr uint32_t kStatueStartupProbeTimeoutPumps = 8U;
    constexpr size_t kMaxAsyncStatueDisablesPerPump = 8U;

    bool need_dispatch_statue_probe = false;
    std::vector<VirtualNpcToggleCommand> statue_toggles;
    PatronStepOutput patron_out;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (statue_enabled) {
            for (const auto& outcome : statue_outcomes) {
                statue_tracker_.record_toggle_outcome(outcome);
            }

            auto fallback_queue_all_known = [&]() {
                statue_startup_probe_pending_ = false;
                statue_startup_probe_in_flight_ = false;
                statue_startup_probe_wait_pumps_ = 0;
                for (const auto& cmd : statue_tracker_.disable_all_known()) {
                    statue_tracker_.mark_pending_disable(cmd.deity_key);
                }
            };

            if (statue_startup_probe_pending_) {
                if (has_probe_snap) {
                    statue_startup_probe_in_flight_ = false;
                    statue_startup_probe_wait_pumps_ = 0;
                    if (probe_snap.ready && probe_snap.valid) {
                        statue_startup_probe_pending_ = false;
                        statue_tracker_.reconcile_startup_active_entities(
                            probe_snap.active_entity_names,
                            nearby_statues
                        );
                    } else if (statue_startup_probe_attempts_ >= kMaxStatueStartupProbeAttempts) {
                        fallback_queue_all_known();
                    }
                }
                if (statue_startup_probe_pending_) {
                    if (statue_startup_probe_in_flight_) {
                        if (++statue_startup_probe_wait_pumps_ >= kStatueStartupProbeTimeoutPumps) {
                            statue_startup_probe_in_flight_ = false;
                            statue_startup_probe_wait_pumps_ = 0;
                            if (statue_startup_probe_attempts_ >= kMaxStatueStartupProbeAttempts) {
                                fallback_queue_all_known();
                            }
                        }
                    }
                    if (statue_startup_probe_pending_ && !statue_startup_probe_in_flight_) {
                        need_dispatch_statue_probe = true;
                        ++statue_startup_probe_attempts_;
                    }
                }
            }
        }

        if (patron_enabled) {
            PatronStepInput pin;
            pin.player = player_ctx;
            pin.wintersun = wintersun_state;
            pin.speech = speech_state;
            pin.resolved_terrain_id = resolve_player_terrain_id_locked(player_ctx, focus);
            if (!player_ctx.in_interior &&
                !ascii_icase_contains(player_ctx.cell_edid, "SkyLive_HoldingCell") &&
                !pin.resolved_terrain_id.empty()) {
                last_exterior_terrain_id_ = pin.resolved_terrain_id;
            }
            last_player_in_interior_ = player_ctx.in_interior;

            // Find newest live SkyLive event after boot, preferring the player's current terrain
            const auto& chron = world_.chronicle().entries();
            const int32_t cur_tidx = pin.resolved_terrain_id.empty()
                ? -1
                : world_.find_terrain_index(pin.resolved_terrain_id);
            std::string fallback_live_event;
            for (auto it = chron.rbegin(); it != chron.rend(); ++it) {
                if (it->id <= boot_chronicle_id_ || it->summary_ru.empty()) {
                    continue;
                }
                if (fallback_live_event.empty()) {
                    fallback_live_event = it->summary_ru;
                }
                if (cur_tidx >= 0 && it->terrain_idx == static_cast<uint32_t>(cur_tidx)) {
                    pin.nearest_live_event_ru = it->summary_ru;
                    break;
                }
            }
            if (pin.nearest_live_event_ru.empty()) {
                pin.nearest_live_event_ru = std::move(fallback_live_event);
            }

            pin.current_game_days = focus.valid ? focus.game_days_passed : persist_state_.last_game_days_passed;
            pin.worldgen_seed = persist_state_.worldgen_seed;
            pin.allow_init = !patron_controller_.is_loaded_save() || config_.allow_init_on_existing_save;
            pin.allow_wake = !(statue_enabled && statue_startup_probe_pending_);
            const auto& cur_ps = patron_controller_.persist_state();
            pin.patron_already_active_in_tracker =
                statue_enabled && cur_ps.initialized && statue_tracker_.is_active(cur_ps.patron_deity_key);

            patron_out = patron_controller_.step(pin);
            if (patron_out.need_ensure_statue_mapping) {
                statue_tracker_.ensure_entity_mapping(
                    patron_out.ensure_deity_key,
                    patron_out.ensure_entity_name
                );
            }
            if (patron_out.hold_changed) {
                statue_tracker_.set_external_hold_deity(patron_out.hold_deity_key, patron_out.hold_value);
            }
            if (!patron_out.events.empty()) {
                queue_patron_events_locked(patron_out.events);
            }
        }

        if (statue_enabled && !statue_startup_probe_pending_) {
            const size_t disable_cap = async_statue_toggles ? kMaxAsyncStatueDisablesPerPump : 0U;
            if (!patron_enabled) {
                player_ctx = backend_.query_player_context();
            }
            if (player_ctx.valid && (player_ctx.in_combat || player_ctx.dialogue_menu_open)) {
                nearby_statues.clear();
            }
            statue_toggles = statue_tracker_.update(nearby_statues, disable_cap);
        }
        if (time_scale_applied) {
            pending_time_scale_apply_ = false;
        }
        telemetry_.reincarnations_applied += applied_reinc;
        for (uint32_t uid : demat_ok_uids) {
            if (materialized_actors_.erase(uid) > 0) {
                ++telemetry_.dematerialized_total;
            }
        }
        for (const auto& mc : mat_ok) {
            int32_t start_gold = 0;
            if (const NpcRecord* n = world_.find_npc_by_uid(mc.npc_uid)) {
                start_gold = n->gold;
            }
            materialized_actors_[mc.npc_uid] = TrackedOnlineActor{
                mc.npc_uid,
                mc.squad_id,
                mc.actor_key,
                mc.ref_key,
                mc.is_migrant,
                start_gold,
            };
            ++telemetry_.materialized_total;
        }
        if (!mat_retry.empty()) {
            std::unordered_set<uint32_t> queued_uids;
            for (const auto& q : pending_materializations_) {
                queued_uids.insert(q.npc_uid);
            }
            for (auto& rc : mat_retry) {
                if (queued_uids.insert(rc.npc_uid).second) {
                    pending_materializations_.push_back(std::move(rc));
                }
            }
        }
        if (reload_migrant_check) {
            std::unordered_set<uint32_t> queued_uids;
            for (const auto& q : pending_materializations_) {
                queued_uids.insert(q.npc_uid);
            }
            for (const auto& smp : samples) {
                if (!smp.tracked.is_migrant || !smp.state.alive || smp.state.enabled) {
                    continue;
                }
                if (queued_uids.contains(smp.tracked.uid)) {
                    continue;
                }
                if (const NpcRecord* n = world_.find_npc_by_uid(smp.tracked.uid)) {
                    if (n->current_terrain_idx < world_.terrains().size()) {
                        const auto& trn = world_.terrains()[n->current_terrain_idx];
                        MaterializeNpcCommand cmd;
                        cmd.squad_id = smp.tracked.squad_id;
                        cmd.npc_uid = smp.tracked.uid;
                        cmd.actor_key = smp.tracked.actor_key;
                        cmd.ref_key = smp.tracked.ref_key;
                        cmd.is_migrant = true;
                        cmd.slot_id = n->migrant_slot_id;
                        cmd.display_name_ru = n->name_ru;
                        cmd.level = n->level;
                        cmd.initial_gold = n->gold;
                        cmd.package_local_id = manifest_.package_for(PackageKind::Work);
                        cmd.x = trn.x;
                        cmd.y = trn.y;
                        cmd.on_solstheim = trn.is_solstheim;
                        pending_materializations_.push_back(std::move(cmd));
                        queued_uids.insert(smp.tracked.uid);
                    }
                }
            }
        }

        bool saw_online_death = false;
        for (const auto& smp : samples) {
            const std::string fk = smp.tracked.actor_key.to_string();
            if (!smp.state.alive) {
                const NpcRecord* pre_v = world_.find_active_npc_by_form_key(fk);
                const uint32_t v_uid = pre_v ? pre_v->uid : 0U;
                std::vector<uint32_t> prior_friends;
                if (pre_v) {
                    for (const auto& rel : pre_v->relationships) {
                        if (rel.kind == RelationshipKind::Friend || rel.kind == RelationshipKind::Family) {
                            prior_friends.push_back(rel.target_uid);
                        }
                    }
                }
                const uint32_t site_idx = world_.nearest_terrain_index(smp.state.x, smp.state.y, smp.state.on_solstheim);
                if (world_.report_online_npc_death(
                        fk, "", "Гибель в реальном мире", smp.state.x, smp.state.y, smp.state.on_solstheim)) {
                    ++telemetry_.online_deaths_synced;
                    saw_online_death = true;
                    if (v_uid != 0) {
                        if (const NpcRecord* post_v = world_.find_npc_by_uid(v_uid)) {
                            queue_npc_death_journal_locked(*post_v, "", "Гибель в реальном мире", site_idx, prior_friends);
                        }
                    }
                }
                materialized_actors_.erase(smp.tracked.uid);
                continue;
            }
            const int32_t delta_gold = smp.state.gold - smp.tracked.last_synced_gold;
            world_.report_online_actor_sync(
                fk,
                smp.state.x,
                smp.state.y,
                smp.state.on_solstheim,
                smp.state.hp_ratio,
                delta_gold
            );
            if (auto it = materialized_actors_.find(smp.tracked.uid); it != materialized_actors_.end()) {
                it->second.last_synced_gold = smp.state.gold;
            }
        }
        if (saw_online_death) {
            enqueue_sim_events_locked();
        }
        refresh_online_metrics_locked();
    }
    if (need_dispatch_statue_probe) {
        const bool probe_dispatched = backend_.request_virtual_npc_active_list();
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (statue_startup_probe_pending_) {
            if (probe_dispatched) {
                statue_startup_probe_in_flight_ = true;
                statue_startup_probe_wait_pumps_ = 0;
            } else if (statue_startup_probe_attempts_ >= kMaxStatueStartupProbeAttempts) {
                statue_startup_probe_pending_ = false;
                statue_startup_probe_in_flight_ = false;
                statue_startup_probe_wait_pumps_ = 0;
                for (const auto& cmd : statue_tracker_.disable_all_known()) {
                    statue_tracker_.mark_pending_disable(cmd.deity_key);
                }
            }
        }
    }
    std::vector<VirtualNpcToggleCommand> dispatched_statue_toggles;
    std::vector<VirtualNpcToggleCommand> failed_statue_toggles;
    for (const auto& cmd : statue_toggles) {
        if (!backend_.set_virtual_npc_enabled(cmd.entity_name, cmd.enable)) {
            failed_statue_toggles.push_back(cmd);
        } else if (async_statue_toggles) {
            dispatched_statue_toggles.push_back(cmd);
        }
    }
    if (!dispatched_statue_toggles.empty() || !failed_statue_toggles.empty()) {
        std::lock_guard<std::mutex> lk(state_mutex_);
        for (const auto& cmd : dispatched_statue_toggles) {
            statue_tracker_.mark_toggle_dispatched(cmd.deity_key, cmd.enable);
        }
        for (const auto& cmd : failed_statue_toggles) {
            statue_tracker_.mark_toggle_failed(cmd.deity_key, cmd.enable);
        }
    }
    bool rare_reg_ok = false;
    if (patron_out.need_register_rare_npc) {
        rare_reg_ok = backend_.register_virtual_npc(patron_out.register_spec);
        if (!rare_reg_ok) {
            std::lock_guard<std::mutex> lk(state_mutex_);
            patron_controller_.mark_rare_npc_registered(false);
        }
    }
    const bool defer_rare_actions = patron_out.need_register_rare_npc && rare_reg_ok && async_statue_toggles;
    if (defer_rare_actions) {
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (patron_out.need_enable_patron_entity) {
            has_pending_rare_deity_enable_ = true;
            pending_rare_enable_deity_key_ = patron_out.hold_deity_key;
            pending_rare_enable_entity_name_ = patron_out.enable_entity_name;
            pending_rare_need_enable_ = true;
        }
        if (patron_out.fire_narration) {
            has_pending_rare_narration_ = true;
            pending_rare_narr_entity_name_ = patron_out.narration_entity_name;
            pending_rare_narr_voice_effect_id_ = patron_out.narration_voice_effect_id;
            pending_rare_narr_cue_ru_ = patron_out.narration_cue_ru;
        }
    } else {
        if (patron_out.need_enable_patron_entity) {
            const bool en_ok = backend_.set_virtual_npc_enabled(patron_out.enable_entity_name, true);
            if (statue_enabled && (async_statue_toggles || !en_ok)) {
                std::lock_guard<std::mutex> lk(state_mutex_);
                if (!en_ok) {
                    statue_tracker_.mark_toggle_failed(patron_out.hold_deity_key, true);
                } else if (async_statue_toggles) {
                    statue_tracker_.mark_toggle_dispatched(patron_out.hold_deity_key, true);
                }
            }
        }
        if (patron_out.fire_narration) {
            (void)backend_.trigger_patron_narration(
                patron_out.narration_entity_name,
                patron_out.narration_voice_effect_id,
                patron_out.narration_cue_ru
            );
        }
    }
    if (!statue_enabled && patron_out.need_disable_patron_entity) {
        (void)backend_.set_virtual_npc_enabled(patron_out.disable_entity_name, false);
    }
    if (patron_out.need_clear_voice_effect && !patron_out.clear_voice_effect_entity_name.empty()) {
        (void)backend_.clear_virtual_npc_voice_effect(patron_out.clear_voice_effect_entity_name);
    }
    if (run_resident_sync) {
        (void)sync_loaded_resident_replacements();
    }
    flush_journal_buffer();
    write_live_world_state_if_due(false);
}

uint32_t SkyLiveRuntimeBridge::sync_loaded_resident_replacements() {
    std::vector<ResidentSwapCommand> pending_swaps;
    std::vector<ResidentSwapCommand> active_swapped_cmds;
    std::vector<EngineFormKey> rebanish_refs;
    std::vector<EngineFormKey> active_migrant_refs;
    bool full_sweep = false;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (!persist_state_.world_initialized) {
            return 0;
        }
        full_sweep = std::exchange(pending_full_actor_sanitize_, false);
        active_migrant_refs.reserve(materialized_actors_.size());
        for (const auto& [uid, tr] : materialized_actors_) {
            (void)uid;
            if (tr.is_migrant && !tr.ref_key.empty()) {
                active_migrant_refs.push_back(tr.ref_key);
            }
        }
    }

    const std::vector<EngineFormKey> loaded_refs = backend_.query_loaded_stock_actors();

    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (!swapped_resident_set_.empty()) {
            active_swapped_cmds.reserve(swapped_resident_set_.size());
            for (const auto& spec : manifest_.resident_replacements) {
                if (swapped_resident_set_.contains(spec.resident_index)) {
                    ResidentSwapCommand cmd;
                    cmd.resident_index = spec.resident_index;
                    cmd.stock_achr = spec.stock_achr;
                    cmd.new_achr = spec.new_achr;
                    cmd.new_name_ru = spec.new_name_ru;
                    active_swapped_cmds.push_back(std::move(cmd));
                }
            }
        }

        constexpr size_t kMaxSwapsPerPump = 8U;
        std::unordered_set<uint32_t> seen_resident_indices;
        for (const auto& rk : loaded_refs) {
            const std::string key_low = canonical_form_key_lower(rk);
            if (key_low.empty()) continue;

            if (auto it = stock_achr_to_resident_idx_.find(key_low);
                it != stock_achr_to_resident_idx_.end()) {
                const auto& spec = manifest_.resident_replacements[it->second];
                if (swapped_resident_set_.contains(spec.resident_index)) {
                    rebanish_refs.push_back(spec.stock_achr);
                } else if (pending_swaps.size() < kMaxSwapsPerPump &&
                           seen_resident_indices.insert(spec.resident_index).second) {
                    ResidentSwapCommand cmd;
                    cmd.resident_index = spec.resident_index;
                    cmd.stock_achr = spec.stock_achr;
                    cmd.new_achr = spec.new_achr;
                    cmd.new_name_ru = spec.new_name_ru;
                    pending_swaps.push_back(std::move(cmd));
                }
            } else if (banish_stock_achr_set_.contains(key_low)) {
                rebanish_refs.push_back(rk);
            }
        }
    }

    if (pending_swaps.empty() && rebanish_refs.empty() && active_swapped_cmds.empty() &&
        active_migrant_refs.empty() && !full_sweep) {
        return 0;
    }

    std::vector<uint32_t> newly_swapped;
    newly_swapped.reserve(pending_swaps.size());
    std::vector<ResidentSwapCommand> newly_swapped_cmds;
    newly_swapped_cmds.reserve(pending_swaps.size());
    for (const auto& cmd : pending_swaps) {
        if (backend_.swap_stock_resident(cmd)) {
            newly_swapped.push_back(cmd.resident_index);
            newly_swapped_cmds.push_back(cmd);
        }
    }
    for (const auto& rk : rebanish_refs) {
        (void)backend_.banish_stock_actor(rk);
    }
    (void)backend_.repair_loaded_swapped_actors(active_swapped_cmds);
    for (auto& cmd : newly_swapped_cmds) {
        active_swapped_cmds.push_back(std::move(cmd));
    }
    (void)backend_.sanitize_world_and_holding_actors(active_swapped_cmds, active_migrant_refs, full_sweep);

    if (!newly_swapped.empty()) {
        std::lock_guard<std::mutex> lk(state_mutex_);
        for (uint32_t ridx : newly_swapped) {
            swapped_resident_set_.insert(ridx);
        }
        sync_swapped_residents_to_persist_locked();
        telemetry_.residents_swapped = static_cast<uint32_t>(swapped_resident_set_.size());
    }
    return static_cast<uint32_t>(newly_swapped.size());
}

bool SkyLiveRuntimeBridge::on_engine_npc_death(
    const EngineFormKey& victim_key,
    const EngineFormKey& killer_key,
    std::string_view killer_desc_ru,
    double x,
    double y,
    bool on_solstheim
) {
    bool ok = false;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (!persist_state_.world_initialized) return false;

        EngineFormKey effective_victim = victim_key;
        if (auto it = new_npc_to_stock_npc_.find(canonical_form_key_lower(victim_key));
            it != new_npc_to_stock_npc_.end()) {
            effective_victim = it->second;
        }
        const std::string eff_vstr = effective_victim.to_string();

        const NpcRecord* pre_v = world_.find_active_npc_by_form_key(eff_vstr);
        const uint32_t pre_uid = pre_v ? pre_v->uid : 0U;
        std::vector<uint32_t> prior_friends;
        if (pre_v) {
            for (const auto& rel : pre_v->relationships) {
                if (rel.kind == RelationshipKind::Friend || rel.kind == RelationshipKind::Family) {
                    prior_friends.push_back(rel.target_uid);
                }
            }
        }
        const uint32_t site_idx = world_.nearest_terrain_index(x, y, on_solstheim);

        ok = world_.report_online_npc_death(
            eff_vstr,
            killer_key.empty() ? std::string_view{} : std::string_view(killer_key.to_string()),
            killer_desc_ru,
            x,
            y,
            on_solstheim
        );
        if (ok) {
            ++telemetry_.online_deaths_synced;
            if (pre_uid != 0) {
                materialized_actors_.erase(pre_uid);
                if (const NpcRecord* post_v = world_.find_npc_by_uid(pre_uid)) {
                    queue_npc_death_journal_locked(
                        *post_v,
                        killer_key.empty() ? std::string{} : killer_key.to_string(),
                        std::string(killer_desc_ru),
                        site_idx,
                        prior_friends
                    );
                }
            }
            enqueue_sim_events_locked();
            refresh_online_metrics_locked();
        }
    }
    if (ok) {
        flush_journal_buffer();
        write_live_world_state_if_due(false);
    }
    return ok;
}

bool SkyLiveRuntimeBridge::on_engine_squad_loot(uint32_t squad_id, int32_t gold_delta, int32_t goods_delta) {
    std::lock_guard<std::mutex> lk(state_mutex_);
    if (!persist_state_.world_initialized) return false;
    return world_.report_online_squad_combat_loot(squad_id, gold_delta, goods_delta);
}

bool SkyLiveRuntimeBridge::on_player_complete_task(uint32_t task_id, std::string_view completer_desc_ru) {
    bool ok = false;
    {
        std::lock_guard<std::mutex> lk(state_mutex_);
        if (!persist_state_.world_initialized) return false;

        std::string kind_str;
        std::string title_ru;
        int32_t reward_gold = 0;
        uint32_t issuer_idx = 0;
        uint32_t target_idx = 0;
        if (const WorldTask* wt = world_.task_board().find(task_id)) {
            kind_str = std::string(to_string(wt->type));
            title_ru = wt->title_ru;
            reward_gold = wt->reward_gold;
            issuer_idx = wt->issuer_terrain_idx;
            target_idx = wt->target_terrain_idx;
        }

        ok = world_.report_player_task_completion(task_id, completer_desc_ru);
        if (ok && !config_.runtime_event_log_path.empty()) {
            std::string itid, itru, ttid, ttru;
            if (issuer_idx < world_.terrains().size()) {
                itid = world_.terrains()[issuer_idx].id;
                itru = world_.terrains()[issuer_idx].name_ru;
            }
            if (target_idx < world_.terrains().size()) {
                ttid = world_.terrains()[target_idx].id;
                ttru = world_.terrains()[target_idx].name_ru;
            }
            ++event_seq_;
            pending_journal_lines_.push_back(std::format(
                "{{\"seq\":{},\"event\":\"contract_completed\",\"tick\":{},\"date_ru\":{},"
                "\"task_id\":{},\"kind\":{},\"title_ru\":{},\"reward_gold\":{},"
                "\"issuer_terrain_id\":{},\"issuer_terrain_ru\":{},\"target_terrain_id\":{},\"target_terrain_ru\":{},\"completer_desc_ru\":{}}}",
                event_seq_,
                world_.current_tick(),
                json_str(world_.current_date().format_ru()),
                task_id,
                json_str(kind_str),
                json_str(title_ru),
                reward_gold,
                json_str(itid),
                json_str(itru),
                json_str(ttid),
                json_str(ttru),
                json_str(completer_desc_ru)
            ));
            ++telemetry_.runtime_events_emitted;
            enqueue_sim_events_locked();
        }
    }
    if (ok) {
        flush_journal_buffer();
        write_live_world_state_if_due(false);
    }
    return ok;
}

BridgeTelemetry SkyLiveRuntimeBridge::telemetry() const {
    std::lock_guard<std::mutex> lk(state_mutex_);
    return telemetry_;
}

uint64_t SkyLiveRuntimeBridge::current_sim_tick() const {
    std::lock_guard<std::mutex> lk(state_mutex_);
    return world_.current_tick();
}

bool SkyLiveRuntimeBridge::is_world_initialized() const {
    std::lock_guard<std::mutex> lk(state_mutex_);
    return persist_state_.world_initialized;
}

PatronPersistState SkyLiveRuntimeBridge::patron_state() const {
    std::lock_guard<std::mutex> lk(state_mutex_);
    return patron_controller_.persist_state();
}

PatronRuntimeHints SkyLiveRuntimeBridge::patron_hints() const {
    std::lock_guard<std::mutex> lk(state_mutex_);
    return patron_controller_.hints();
}

bool SkyLiveRuntimeBridge::is_patron_dialog_window_open() const {
    std::lock_guard<std::mutex> lk(state_mutex_);
    return patron_controller_.is_window_open();
}

bool SkyLiveRuntimeBridge::is_deity_externally_held(const std::string& deity_key) const {
    std::lock_guard<std::mutex> lk(state_mutex_);
    return statue_tracker_.is_held(deity_key);
}

void SkyLiveRuntimeBridge::set_patron_clock_for_testing(PatronClockFn fn) {
    std::lock_guard<std::mutex> lk(state_mutex_);
    patron_controller_.set_clock_for_testing(std::move(fn));
}

void SkyLiveRuntimeBridge::set_patron_synthetic_now_for_testing(std::chrono::steady_clock::time_point tp) {
    std::lock_guard<std::mutex> lk(state_mutex_);
    patron_controller_.set_synthetic_now_for_testing(tp);
}

void SkyLiveRuntimeBridge::advance_patron_test_clock_seconds(uint64_t seconds) {
    std::lock_guard<std::mutex> lk(state_mutex_);
    patron_controller_.advance_test_clock_seconds(seconds);
}

}  // namespace skylive::skse
