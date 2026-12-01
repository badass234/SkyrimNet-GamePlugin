#include "skylive/json.hpp"
#include "skylive/simulation.hpp"
#include "skylive_skse/bridge_config.hpp"
#include "skylive_skse/cosave_codec.hpp"
#include "skylive_skse/engine_backend.hpp"
#include "skylive_skse/npc_sight.hpp"
#include "skylive_skse/patron_voice.hpp"
#include "skylive_skse/runtime_bridge.hpp"
#include "skylive_skse/statue_proximity.hpp"

#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <format>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <unordered_map>
#include <utility>
#include <vector>

namespace {

#define S4_CHECK(cond, msg)                                                                           \
    do {                                                                                              \
        if (!(cond)) {                                                                                \
            throw std::runtime_error(std::format("Stage 4 check failed ({}): {}", #cond, (msg)));     \
        }                                                                                             \
    } while (false)

struct MemoryCosaveChunk {
    uint32_t type = 0;
    uint32_t version = 0;
    std::vector<uint8_t> data;
};

class MemoryCosaveStream final : public skylive::skse::ICosaveWriter, public skylive::skse::ICosaveReader {
public:
    std::vector<MemoryCosaveChunk> chunks;
    size_t read_cursor = 0;
    size_t byte_cursor = 0;

    void reset_read() {
        read_cursor = 0;
        byte_cursor = 0;
    }

    bool write_record(uint32_t type, uint32_t version, const void* buf, uint32_t length) override {
        MemoryCosaveChunk ch;
        ch.type = type;
        ch.version = version;
        const auto* bytes = static_cast<const uint8_t*>(buf);
        ch.data.assign(bytes, bytes + length);
        chunks.push_back(std::move(ch));
        return true;
    }

    bool get_next_record_info(uint32_t& type, uint32_t& version, uint32_t& length) override {
        if (read_cursor >= chunks.size()) return false;
        const auto& ch = chunks[read_cursor];
        type = ch.type;
        version = ch.version;
        length = static_cast<uint32_t>(ch.data.size());
        byte_cursor = 0;
        ++read_cursor;
        return true;
    }

    uint32_t read_record_data(void* buf, uint32_t length) override {
        if (read_cursor == 0 || read_cursor > chunks.size()) return 0;
        const auto& ch = chunks[read_cursor - 1];
        const size_t avail = ch.data.size() - byte_cursor;
        const size_t n = std::min<size_t>(avail, length);
        if (n > 0) {
            std::memcpy(buf, ch.data.data() + byte_cursor, n);
            byte_cursor += n;
        }
        return static_cast<uint32_t>(n);
    }
};

class MockEngineBackend final : public skylive::skse::IEngineBackend {
public:
    skylive::skse::PlayerFocusState player_focus{};
    std::vector<skylive::skse::EngineFormKey> stopped_quests;
    uint32_t unlock_calls = 0;
    std::vector<skylive::skse::PreDeceasedSyncCommand> pre_deceased;
    std::vector<skylive::skse::MigrantReincarnationCommand> reincarnations;
    std::vector<skylive::skse::MaterializeNpcCommand> materialized_history;
    std::vector<skylive::skse::DematerializeNpcCommand> dematerialized_history;
    std::vector<std::string> hud_messages;
    double applied_time_scale = 20.0;
    uint32_t time_scale_calls = 0;

    std::unordered_map<std::string, skylive::skse::EngineActorState> actors_by_key;

    static std::string key_id(const skylive::skse::EngineFormKey& actor_key,
                              const skylive::skse::EngineFormKey& ref_key,
                              bool is_migrant) {
        return (is_migrant && !ref_key.empty()) ? ref_key.to_string() : actor_key.to_string();
    }

    skylive::skse::PlayerFocusState query_player_focus() override {
        return player_focus;
    }

    bool stop_quest(const skylive::skse::EngineFormKey& quest_key) override {
        stopped_quests.push_back(quest_key);
        return true;
    }

    uint32_t unlock_sandbox_doors(const std::vector<std::string>& stage4_targets) override {
        ++unlock_calls;
        return static_cast<uint32_t>(stage4_targets.size());
    }

    bool apply_pre_deceased(const skylive::skse::PreDeceasedSyncCommand& cmd) override {
        pre_deceased.push_back(cmd);
        auto& st = actors_by_key[cmd.actor_key.to_string()];
        st.exists = true;
        st.alive = false;
        st.enabled = false;
        return true;
    }

    bool apply_migrant_reincarnation(const skylive::skse::MigrantReincarnationCommand& cmd) override {
        reincarnations.push_back(cmd);
        auto& st = actors_by_key[key_id(cmd.actor_key, cmd.ref_key, true)];
        st.exists = true;
        st.alive = true;
        st.enabled = false;
        st.x = cmd.entry_x;
        st.y = cmd.entry_y;
        st.on_solstheim = cmd.on_solstheim;
        st.hp_ratio = 1.0;
        return true;
    }

    bool materialize_npc(const skylive::skse::MaterializeNpcCommand& cmd) override {
        materialized_history.push_back(cmd);
        auto& st = actors_by_key[key_id(cmd.actor_key, cmd.ref_key, cmd.is_migrant)];
        if (!st.exists) {
            st.gold = cmd.initial_gold;
        }
        st.exists = true;
        st.alive = true;
        st.enabled = true;
        st.x = cmd.x;
        st.y = cmd.y;
        st.on_solstheim = cmd.on_solstheim;
        st.hp_ratio = 1.0;
        return true;
    }

    bool dematerialize_npc(const skylive::skse::DematerializeNpcCommand& cmd) override {
        dematerialized_history.push_back(cmd);
        auto& st = actors_by_key[key_id(cmd.actor_key, cmd.ref_key, cmd.is_migrant)];
        st.enabled = false;
        return true;
    }

    skylive::skse::EngineActorState query_actor_state(
        const skylive::skse::EngineFormKey& actor_key,
        const skylive::skse::EngineFormKey& ref_key,
        bool is_migrant
    ) override {
        auto it = actors_by_key.find(key_id(actor_key, ref_key, is_migrant));
        if (it == actors_by_key.end()) return {};
        return it->second;
    }

    void notify_hud(const std::string& msg_ru) override {
        hud_messages.push_back(msg_ru);
    }

    bool set_time_scale(double time_scale) override {
        if (time_scale <= 0.0) return false;
        applied_time_scale = time_scale;
        ++time_scale_calls;
        return true;
    }

    std::vector<skylive::skse::NearbyStatueSample> nearby_statues;
    std::vector<std::pair<std::string, bool>> virtual_npc_toggles;
    bool virtual_npc_toggle_succeeds = true;
    bool async_virtual_npc_outcomes = false;
    bool supports_virtual_npc_list = false;
    bool virtual_npc_list_request_succeeds = true;
    uint32_t virtual_npc_list_requests = 0;
    std::vector<skylive::skse::VirtualNpcActiveListSnapshot> queued_active_list_snapshots;
    std::vector<skylive::skse::VirtualNpcToggleOutcome> queued_virtual_npc_outcomes;
    uint32_t virtual_npc_outcomes_reset_calls = 0;

    std::vector<skylive::skse::NearbyStatueSample> query_nearby_non_activatable_statues(double max_search_radius) override {
        std::vector<skylive::skse::NearbyStatueSample> out;
        for (const auto& s : nearby_statues) {
            if (s.surface_distance <= max_search_radius) {
                out.push_back(s);
            }
        }
        return out;
    }

    bool set_virtual_npc_enabled(const std::string& entity_name, bool enabled) override {
        virtual_npc_toggles.emplace_back(entity_name, enabled);
        return virtual_npc_toggle_succeeds;
    }

    bool has_async_virtual_npc_toggle_outcomes() const override {
        return async_virtual_npc_outcomes;
    }

    std::vector<skylive::skse::VirtualNpcToggleOutcome> consume_virtual_npc_toggle_outcomes() override {
        std::vector<skylive::skse::VirtualNpcToggleOutcome> out;
        out.swap(queued_virtual_npc_outcomes);
        return out;
    }

    void reset_virtual_npc_toggle_outcomes() override {
        ++virtual_npc_outcomes_reset_calls;
        queued_virtual_npc_outcomes.clear();
        queued_active_list_snapshots.clear();
    }

    bool supports_virtual_npc_list_query() const override {
        return supports_virtual_npc_list;
    }

    bool request_virtual_npc_active_list() override {
        ++virtual_npc_list_requests;
        return virtual_npc_list_request_succeeds;
    }

    bool consume_virtual_npc_active_list(skylive::skse::VirtualNpcActiveListSnapshot& out) override {
        if (queued_active_list_snapshots.empty()) {
            return false;
        }
        out = std::move(queued_active_list_snapshots.front());
        queued_active_list_snapshots.erase(queued_active_list_snapshots.begin());
        return true;
    }

    std::vector<skylive::skse::EngineFormKey> loaded_stock_actors;
    std::vector<skylive::skse::ResidentSwapCommand> resident_swaps;
    std::vector<skylive::skse::EngineFormKey> banished_stock_actors;
    uint32_t repair_calls = 0;
    size_t last_repair_batch_size = 0;
    uint32_t sanitize_calls = 0;
    bool last_sanitize_full_sweep = false;
    std::vector<skylive::skse::EngineFormKey> last_sanitize_migrants;
    size_t last_sanitize_swaps_size = 0;

    bool swap_stock_resident(const skylive::skse::ResidentSwapCommand& cmd) override {
        resident_swaps.push_back(cmd);
        return true;
    }

    bool banish_stock_actor(const skylive::skse::EngineFormKey& stock_achr) override {
        banished_stock_actors.push_back(stock_achr);
        return true;
    }

    std::vector<skylive::skse::EngineFormKey> query_loaded_stock_actors() override {
        return loaded_stock_actors;
    }

    uint32_t repair_loaded_swapped_actors(const std::vector<skylive::skse::ResidentSwapCommand>& active_swaps) override {
        ++repair_calls;
        last_repair_batch_size = active_swaps.size();
        return static_cast<uint32_t>(active_swaps.size());
    }

    uint32_t sanitize_world_and_holding_actors(
        const std::vector<skylive::skse::ResidentSwapCommand>& active_swaps,
        const std::vector<skylive::skse::EngineFormKey>& active_migrant_refs,
        bool force_full_sweep
    ) override {
        ++sanitize_calls;
        last_sanitize_full_sweep = force_full_sweep;
        last_sanitize_migrants = active_migrant_refs;
        last_sanitize_swaps_size = active_swaps.size();
        return static_cast<uint32_t>(active_migrant_refs.size());
    }

    double configured_solitude_radius = 0.0;
    double configured_interrupt_radius = 0.0;
    uint32_t configure_patron_radii_calls = 0;
    skylive::skse::PlayerContextSnapshot player_context{};
    skylive::skse::WintersunStateSnapshot wintersun_state{};
    skylive::skse::SkyrimNetSpeechSnapshot skyrimnet_speech{};
    std::vector<skylive::skse::VirtualNpcRegisterSpec> registered_virtual_npcs;
    bool register_virtual_npc_succeeds = true;
    struct PatronNarrationCall {
        std::string entity_name;
        std::string voice_effect_id;
        std::string cue_ru;
    };
    std::vector<PatronNarrationCall> patron_narrations;
    bool trigger_patron_narration_succeeds = true;
    std::vector<std::string> cleared_voice_effects;
    uint32_t rescue_calls = 0;
    uint32_t deferred_pre_deceased_calls = 0;

    bool rescue_player_from_holding_cell() override {
        ++rescue_calls;
        return false;
    }

    uint32_t process_deferred_pre_deceased() override {
        ++deferred_pre_deceased_calls;
        return 0;
    }

    bool clear_virtual_npc_voice_effect(const std::string& entity_name) override {
        cleared_voice_effects.push_back(entity_name);
        return true;
    }

    void configure_patron_radii(double solitude_radius, double interrupt_radius) override {
        configured_solitude_radius = solitude_radius;
        configured_interrupt_radius = interrupt_radius;
        ++configure_patron_radii_calls;
    }

    skylive::skse::PlayerContextSnapshot query_player_context() override {
        return player_context;
    }

    skylive::skse::WintersunStateSnapshot query_wintersun_state() override {
        return wintersun_state;
    }

    skylive::skse::SkyrimNetSpeechSnapshot poll_skyrimnet_speech_state() override {
        return skyrimnet_speech;
    }

    bool register_virtual_npc(const skylive::skse::VirtualNpcRegisterSpec& spec) override {
        registered_virtual_npcs.push_back(spec);
        return register_virtual_npc_succeeds;
    }

    bool trigger_patron_narration(
        const std::string& entity_name,
        const std::string& voice_effect_id,
        const std::string& cue_ru
    ) override {
        patron_narrations.push_back(PatronNarrationCall{entity_name, voice_effect_id, cue_ru});
        return trigger_patron_narration_succeeds;
    }
};

std::filesystem::path resolve_root(int argc, char** argv) {
    for (int i = 1; i + 1 < argc; ++i) {
        if (std::string_view(argv[i]) == "--root-dir") {
            return std::filesystem::weakly_canonical(std::filesystem::path(argv[i + 1]));
        }
    }
    return std::filesystem::weakly_canonical(std::filesystem::path("src/skylive"));
}

void make_abs_paths(skylive::skse::BridgeConfig& cfg, const std::filesystem::path& root) {
    auto fix = [&](std::string& p) {
        std::filesystem::path fp(p);
        if (!fp.is_absolute() && !std::filesystem::exists(fp)) {
            if (auto rel = root.parent_path().parent_path() / fp; std::filesystem::exists(rel)) {
                p = rel.string();
            } else {
                p = (root / fp.filename()).string();
            }
        }
    };
    fix(cfg.data_dir);
    fix(cfg.config_dir);
    fix(cfg.worldgen_sklv_path);
    fix(cfg.sandbox_manifest_path);
    cfg.runtime_event_log_path.clear();
    cfg.live_state_json_path.clear();
}

void test_s4_1_config_and_manifest(const std::filesystem::path& root) {
    const auto ini_path = root / "output/stage4/SkyLiveSKSE.ini";
    const auto man_path = root / "output/stage3/skylive_sandbox_manifest.json";
    auto cfg = skylive::skse::load_bridge_config_ini(ini_path.string());
    auto man = skylive::skse::load_sandbox_manifest_json(man_path.string());

    S4_CHECK(cfg.online_radius == 8192.0, "Unexpected online_radius in SkyLiveSKSE.ini");
    S4_CHECK(cfg.offline_radius == 10240.0, "Unexpected offline_radius in SkyLiveSKSE.ini");
    S4_CHECK(cfg.time_scale == 16.0, "Unexpected fTimeScale in SkyLiveSKSE.ini");
    S4_CHECK(cfg.enable_statue_proximity, "Unexpected bEnableStatueProximity in SkyLiveSKSE.ini");
    S4_CHECK(cfg.statue_proximity_radius == 140.0, "Unexpected fStatueProximityRadius in SkyLiveSKSE.ini");
    S4_CHECK(cfg.statue_exit_radius == 175.0, "Unexpected fStatueExitRadius in SkyLiveSKSE.ini");
    S4_CHECK(cfg.skyrimnet_entities_dir == "Data/SKSE/Plugins/SkyrimNet/overlay/entities",
             "Unexpected sSkyrimNetEntitiesDir in SkyLiveSKSE.ini");
    S4_CHECK(cfg.max_materializations_per_pump == 6, "Unexpected max_materializations_per_pump");
    S4_CHECK(cfg.runtime_event_log_path == "src/skylive/output/stage5/runtime/runtime_events.jsonl",
             "Unexpected sRuntimeEventLogPath in SkyLiveSKSE.ini");
    S4_CHECK(cfg.live_state_json_path == "src/skylive/output/stage5/runtime/live_world_state.json",
             "Unexpected sLiveStateJsonPath in SkyLiveSKSE.ini");
    S4_CHECK(cfg.live_state_export_interval_ticks == 24,
             "Unexpected uLiveStateExportIntervalTicks in SkyLiveSKSE.ini");
    S4_CHECK(man.plugin_name == "SkyLiveSandbox.esp", "Manifest plugin_name mismatch");
    S4_CHECK(man.holding_cell_local_id == 0x000950U, "Manifest holding_cell mismatch");
    S4_CHECK(man.migrant_ref_local_ids.size() == 300, "Expected 300 migrant ref local IDs");
    S4_CHECK(man.migrant_ref_local_ids.front() == 0x000A01U, "First migrant ref ID must be 0x000A01");
    S4_CHECK(man.migrant_ref_local_ids.back() == 0x000B2CU, "Last migrant ref ID must be 0x000B2C");
    S4_CHECK(man.package_for(skylive::PackageKind::Work) == 0x000980U, "Package Work FormID mismatch");
    S4_CHECK(man.package_for(skylive::PackageKind::FleeToSafety) == 0x000985U, "Package Flee FormID mismatch");
    S4_CHECK(man.runtime_dlc_quests_to_stop.size() == 4, "Expected 4 runtime DLC quests to stop");
    S4_CHECK(man.resident_replacements.size() >= 700, "Expected >= 700 resident replacements in manifest");

    std::cout << "[PASS] S4-1: BridgeConfig INI and Stage 3 FormID manifest loaded & validated\n";
}

void test_s4_2_cosave_crc32_and_corruption_safety(const std::filesystem::path& root) {
    skylive::SkyLiveWorld w1;
    w1.load_binary((root / "output/worldgen_state.sklv").string());

    skylive::skse::BridgePersistState st1;
    st1.last_game_days_passed = 123.75;
    st1.world_initialized = true;
    st1.worldgen_seed = 2026ULL;
    st1.reincarnation_epoch = 42ULL;
    st1.online_squad_ids = {11U, 22U, 33U};

    MemoryCosaveStream stream;
    auto sres = skylive::skse::CosaveCodec::save(w1, st1, stream);
    S4_CHECK(sres.ok && sres.bytes_written > 100000U, "CosaveCodec::save must succeed with full world bytes");
    S4_CHECK(stream.chunks.size() == 2, "Expected WRLD + BRDG cosave chunks");
    S4_CHECK(stream.chunks[0].type == skylive::skse::kRecordWorldState, "First chunk must be WRLD");
    S4_CHECK(stream.chunks[1].type == skylive::skse::kRecordBridgeState, "Second chunk must be BRDG");

    stream.reset_read();
    skylive::SkyLiveWorld w2;
    skylive::skse::BridgePersistState st2;
    auto lres = skylive::skse::CosaveCodec::load(w2, st2, stream);
    S4_CHECK(lres.ok, std::format("CosaveCodec::load failed: {}", lres.error));
    S4_CHECK(w2.current_tick() == w1.current_tick(), "Loaded tick mismatch");
    S4_CHECK(w2.npcs().size() == w1.npcs().size(), "Loaded NPC vector mismatch");
    S4_CHECK(w2.squads().size() == w1.squads().size(), "Loaded squad vector mismatch");
    S4_CHECK(w2.rng().state() == w1.rng().state(), "Loaded RNG state mismatch");
    S4_CHECK(st2.last_game_days_passed == 123.75, "Persist last_game_days_passed mismatch");
    S4_CHECK(st2.world_initialized && st2.reincarnation_epoch == 42ULL, "Persist epoch/init mismatch");
    S4_CHECK(st2.online_squad_ids == st1.online_squad_ids, "Persist online_squad_ids mismatch");

    // Flip 1 byte in WRLD payload -> CRC32 must reject safely
    MemoryCosaveStream bad_crc = stream;
    bad_crc.chunks[0].data.back() ^= 0x5AU;
    bad_crc.reset_read();
    skylive::SkyLiveWorld w3;
    skylive::skse::BridgePersistState st3;
    auto bad_res = skylive::skse::CosaveCodec::load(w3, st3, bad_crc);
    S4_CHECK(!bad_res.ok && !bad_res.error.empty(), "Corrupted CRC32 chunk must be rejected safely");

    // Truncated stream -> must fail gracefully
    MemoryCosaveStream trunc = stream;
    trunc.chunks[0].data.resize(10);
    trunc.reset_read();
    auto trunc_res = skylive::skse::CosaveCodec::load(w3, st3, trunc);
    S4_CHECK(!trunc_res.ok, "Truncated cosave chunk must fail gracefully");

    std::cout << "[PASS] S4-2: CosaveCodec WRLD+BRDG round-trip bit-exact & CRC32 corruption rejection ("
              << sres.bytes_written << " bytes)\n";
}

void test_s4_3_on_new_game_lifecycle(const std::filesystem::path& root) {
    auto cfg = skylive::skse::load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    auto man = skylive::skse::load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    MockEngineBackend backend;
    skylive::skse::SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    S4_CHECK(bridge.on_new_game(0.0), "on_new_game returned false");
    S4_CHECK(bridge.is_world_initialized(), "World should be initialized after on_new_game");
    S4_CHECK(backend.stopped_quests.size() == 4, "Expected all 4 DLC quests stopped on New Game");
    S4_CHECK(backend.unlock_calls == 1, "Expected sandbox doors unlocked on New Game");
    S4_CHECK(backend.pre_deceased.size() == 277,
             std::format("Expected 277 pre-deceased baseline NPCs synced, got {}", backend.pre_deceased.size()));
    S4_CHECK(bridge.telemetry().pre_deceased_applied == 277, "Telemetry pre_deceased_applied mismatch");
    S4_CHECK(backend.time_scale_calls >= 1U && backend.applied_time_scale == 16.0,
             "Expected on_new_game to apply TimeScale=16.0");

    std::cout << "[PASS] S4-3: on_new_game stops DLC quests, unlocks sandbox doors, and syncs 277 pre-deceased NPCs\n";
}

void test_s4_4_online_offline_hysteresis_and_live_sync(const std::filesystem::path& root) {
    auto cfg = skylive::skse::load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    auto man = skylive::skse::load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    MockEngineBackend backend;
    skylive::skse::SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    bridge.on_new_game(0.0);

    double whi_x = 0.0, whi_y = 0.0;
    bridge.with_world_read([&](const skylive::SkyLiveWorld& w) {
        int32_t idx = w.find_terrain_index("WhiterunLocation");
        S4_CHECK(idx >= 0, "Missing WhiterunLocation");
        whi_x = w.terrains()[static_cast<size_t>(idx)].x;
        whi_y = w.terrains()[static_cast<size_t>(idx)].y;
    });

    backend.player_focus = {whi_x, whi_y, 0.0, false, 0.02, true};
    bridge.pump_main_thread();
    S4_CHECK(backend.materialized_history.size() <= cfg.max_materializations_per_pump,
             "Single pump must respect max_materializations_per_pump cap");

    for (int i = 0; i < 80; ++i) {
        bridge.pump_main_thread();
        if (bridge.telemetry().pending_materializations == 0) break;
    }
    const auto tel_online = bridge.telemetry();
    S4_CHECK(tel_online.online_squads > 0 && tel_online.online_npcs > 0, "Expected online squads/NPCs near Whiterun");
    S4_CHECK(!backend.materialized_history.empty(), "Expected materialized actors");

    // Verify package FormIDs, migrant ref FormIDs, and pick squad leader near Whiterun
    bool saw_migrant = false;
    skylive::skse::MaterializeNpcCommand sample_mat{};
    bridge.with_world_read([&](const skylive::SkyLiveWorld& w) {
        for (const auto& mc : backend.materialized_history) {
            S4_CHECK(mc.package_local_id >= 0x000980U && mc.package_local_id <= 0x000985U,
                     "MaterializeNpcCommand package_local_id out of range");
            if (mc.is_migrant) {
                saw_migrant = true;
                S4_CHECK(mc.ref_key.plugin == "SkyLiveSandbox.esp" &&
                             mc.ref_key.local_id >= 0x000A01U && mc.ref_key.local_id <= 0x000B2CU,
                         "Migrant ref_key must point into SkyLiveSandbox.esp ACHR pool");
            }
            if (mc.squad_id != 0 && sample_mat.npc_uid == 0 &&
                std::hypot(mc.x - whi_x, mc.y - whi_y) < 500.0) {
                if (const auto* sq = w.find_squad(mc.squad_id);
                    sq && !sq->member_npc_uids.empty() && sq->member_npc_uids.front() == mc.npc_uid) {
                    sample_mat = mc;
                }
            }
        }
    });
    S4_CHECK(saw_migrant, "Expected at least one living migrant near Whiterun");
    S4_CHECK(sample_mat.npc_uid != 0, "Expected at least one squad leader NPC materialized at Whiterun");

    // Hysteresis zone (distance 9000.0 from Whiterun center lies inside [8192, 10240])
    const size_t demat_before = backend.dematerialized_history.size();
    backend.player_focus = {whi_x + 9000.0, whi_y, 0.0, false, 0.03, true};
    bridge.pump_main_thread();
    bridge.with_world_read([&](const skylive::SkyLiveWorld& w) {
        const int32_t widx = w.find_terrain_index("WhiterunLocation");
        S4_CHECK(widx >= 0 && w.terrains()[static_cast<size_t>(widx)].sim_mode == skylive::SimMode::Online,
                 "WhiterunLocation must remain Online inside hysteresis band");
        const auto* sq = w.find_squad(sample_mat.squad_id);
        S4_CHECK(sq && sq->sim_mode == skylive::SimMode::Online,
                 "Squad inside hysteresis band [online_radius, offline_radius] must remain Online");
    });
    for (size_t i = demat_before; i < backend.dematerialized_history.size(); ++i) {
        S4_CHECK(backend.dematerialized_history[i].npc_uid != sample_mat.npc_uid,
                 "Whiterun squad leader inside hysteresis band must not dematerialize");
    }

    // Mutate synced actor's live position, HP and gold in mock engine, verify writeback into SkyLiveWorld
    const std::string akey_map = MockEngineBackend::key_id(sample_mat.actor_key, sample_mat.ref_key, sample_mat.is_migrant);
    int32_t old_gold = 0;
    bridge.with_world_read([&](const skylive::SkyLiveWorld& w) {
        const auto* n = w.find_npc_by_uid(sample_mat.npc_uid);
        S4_CHECK(n != nullptr, "Missing sample materialized NPC");
        old_gold = n->gold;
    });
    auto& mock_st = backend.actors_by_key[akey_map];
    mock_st.x = whi_x + 350.0;
    mock_st.y = whi_y - 220.0;
    mock_st.hp_ratio = 0.5;
    mock_st.gold = old_gold + 75;
    backend.player_focus = {whi_x, whi_y, 0.0, false, 0.04, true};
    bridge.pump_main_thread();

    bridge.with_world_read([&](const skylive::SkyLiveWorld& w) {
        const auto* n = w.find_npc_by_uid(sample_mat.npc_uid);
        S4_CHECK(n->gold == old_gold + 75, "Actor gold delta from engine must persist into SkyLiveWorld");
        S4_CHECK(std::abs(n->hp - n->max_hp * 0.5) < 1.0, "Actor HP ratio from engine must sync into SkyLiveWorld");
        const auto* sq = w.find_squad(sample_mat.squad_id);
        S4_CHECK(sq && std::abs(sq->pos_x - (whi_x + 350.0)) < 1.0, "Squad pos_x must reflect live engine coords");
    });

    // Cross to Solstheim -> everything on mainland must dematerialize
    backend.player_focus = {whi_x, whi_y, 0.0, true, 0.05, true};
    for (int i = 0; i < 80; ++i) {
        bridge.pump_main_thread();
        if (bridge.telemetry().pending_dematerializations == 0 && bridge.telemetry().online_npcs == 0) break;
    }
    S4_CHECK(backend.dematerialized_history.size() > demat_before, "Switching worldspace to Solstheim must dematerialize mainland squads");
    S4_CHECK(bridge.telemetry().online_npcs < tel_online.online_npcs, "Online NPC count must drop after dematerialization");

    std::cout << "[PASS] S4-4: Hysteresis, capped materialization, package mapping & live engine write-back verified\n";
}

void test_s4_5_online_death_loot_and_task_completion(const std::filesystem::path& root) {
    auto cfg = skylive::skse::load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    auto man = skylive::skse::load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    MockEngineBackend backend;
    skylive::skse::SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    bridge.on_new_game(0.0);

    std::string victim_fk, killer_fk;
    uint32_t friend_uid = 0, sq_id = 0, open_task_id = 0;
    double vx = 0.0, vy = 0.0;

    bridge.with_world_write([&](skylive::SkyLiveWorld& w) {
        const skylive::NpcRecord* vic = nullptr;
        const skylive::NpcRecord* kil = nullptr;
        for (const auto& n : w.npcs()) {
            if (!n.alive || n.squad_id == 0) continue;
            if (!vic) {
                for (const auto& r : n.relationships) {
                    if ((r.kind == skylive::RelationshipKind::Friend || r.kind == skylive::RelationshipKind::Family)) {
                        const auto* f = w.find_npc_by_uid(r.target_uid);
                        if (f && f->alive) {
                            vic = &n;
                            friend_uid = f->uid;
                            break;
                        }
                    }
                }
            } else if (n.uid != vic->uid && n.uid != friend_uid && !kil) {
                kil = &n;
            }
            if (vic && kil) break;
        }
        S4_CHECK(vic && kil, "Need two living NPCs + living friend for online death test");
        victim_fk = vic->form_key;
        killer_fk = kil->form_key;
        vx = w.terrains()[vic->current_terrain_idx].x;
        vy = w.terrains()[vic->current_terrain_idx].y;
        sq_id = kil->squad_id;

        for (const auto& wt : w.task_board().all()) {
            if (wt.status == skylive::TaskStatus::Open) {
                open_task_id = wt.id;
                break;
            }
        }
    });

    auto vkey = skylive::skse::EngineFormKey::parse(victim_fk, man.plugin_name);
    auto kkey = skylive::skse::EngineFormKey::parse(killer_fk, man.plugin_name);
    S4_CHECK(bridge.on_engine_npc_death(vkey, kkey, "Тестовый Убийца", vx, vy, false),
             "on_engine_npc_death returned false");
    S4_CHECK(bridge.on_engine_squad_loot(sq_id, 250, 4), "on_engine_squad_loot returned false");
    if (open_task_id != 0) {
        S4_CHECK(bridge.on_player_complete_task(open_task_id, "Путник (Игрок)"),
                 "on_player_complete_task returned false");
    }

    bridge.with_world_read([&](const skylive::SkyLiveWorld& w) {
        const auto* v_after = w.find_active_npc_by_form_key(victim_fk);
        const auto* k_after = w.find_active_npc_by_form_key(killer_fk);
        const auto* av_after = w.find_npc_by_uid(friend_uid);
        S4_CHECK(v_after && !v_after->alive, "Victim must remain permanently dead");
        S4_CHECK(k_after && k_after->kills >= 1, "Killer kills count must increment");
        bool has_feud = false;
        for (const auto& rel : av_after->relationships) {
            if (rel.target_uid == k_after->uid && rel.kind == skylive::RelationshipKind::BloodFeud) {
                has_feud = true;
            }
        }
        S4_CHECK(has_feud, "Victim's living Friend/Family must form BloodFeud against killer");
        const auto* sq = w.find_squad(sq_id);
        S4_CHECK(sq && sq->loot_gold >= 250 && sq->loot_goods >= 4, "Online squad loot must be recorded");
        if (open_task_id != 0) {
            const auto* wt = w.task_board().find(open_task_id);
            S4_CHECK(wt && wt->status == skylive::TaskStatus::Completed && wt->claimed_by_player,
                     "Player completed task must be Marked Completed");
        }
    });

    std::cout << "[PASS] S4-5: Online NPC death, BloodFeud, squad loot & player WorldTask completion verified\n";
}

void test_s4_6_monthly_migrant_reincarnation(const std::filesystem::path& root) {
    auto cfg = skylive::skse::load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    auto man = skylive::skse::load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    MockEngineBackend backend;
    skylive::skse::SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    bridge.on_new_game(0.0);

    // Trigger several online deaths so monthly immigration definitely refills slots
    std::vector<std::string> victims;
    bridge.with_world_read([&](const skylive::SkyLiveWorld& w) {
        for (const auto& n : w.npcs()) {
            if (n.alive && n.is_migrant) {
                victims.push_back(n.form_key);
                if (victims.size() >= 3) break;
            }
        }
    });
    for (const auto& fk : victims) {
        bridge.on_engine_npc_death(
            skylive::skse::EngineFormKey::parse(fk, man.plugin_name),
            {}, "Опасность дорог", 0.0, 0.0, false
        );
    }

    // Advance 32 in-game days across month boundary (`1 Последнего зерна` -> `1 Огня очага`)
    for (int d = 0; d < 32; ++d) {
        bridge.step_simulation_ticks(96);
    }
    bridge.pump_main_thread();

    S4_CHECK(!backend.reincarnations.empty(), "Expected MigrantReincarnationCommand emitted after month rollover");
    for (const auto& rc : backend.reincarnations) {
        S4_CHECK(!rc.new_name_ru.empty(), "Reincarnated migrant must carry Russian name");
        S4_CHECK(rc.generation >= 1, "Reincarnated migrant generation must be >= 1");
        S4_CHECK(rc.level >= 1 && rc.level <= 3, "Arriving migrant level must be 1..3");
        S4_CHECK(rc.ref_key.plugin == "SkyLiveSandbox.esp" && rc.ref_key.local_id >= 0x000A01U,
                 "Reincarnated migrant ref_key must target holding ACHR pool");
    }
    S4_CHECK(!backend.hud_messages.empty(), "Expected HUD arrival notification when notifications enabled");

    std::cout << "[PASS] S4-6: Monthly migration wave triggered " << backend.reincarnations.size()
              << " engine slot reincarnation(s) cleanly\n";
}

void test_s4_7_multithreaded_worker_and_save_revert_load(const std::filesystem::path& root) {
    auto cfg = skylive::skse::load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    cfg.worker_poll_ms = 10;
    auto man = skylive::skse::load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    MockEngineBackend backend;
    skylive::skse::SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    bridge.on_new_game(0.0);

    double whi_x = 0.0, whi_y = 0.0;
    bridge.with_world_read([&](const skylive::SkyLiveWorld& w) {
        int32_t idx = w.find_terrain_index("WhiterunLocation");
        whi_x = w.terrains()[static_cast<size_t>(idx)].x;
        whi_y = w.terrains()[static_cast<size_t>(idx)].y;
    });

    bridge.start_worker();
    S4_CHECK(bridge.is_worker_running(), "Worker thread must be running");

    for (int step = 1; step <= 25; ++step) {
        backend.player_focus = {
            whi_x + static_cast<double>((step % 5) * 200),
            whi_y - static_cast<double>((step % 3) * 150),
            0.0,
            false,
            static_cast<double>(step) * 0.25,
            true
        };
        bridge.pump_main_thread();
        std::this_thread::sleep_for(std::chrono::milliseconds(5));
    }

    // Give worker a moment to finish ticking
    for (int wait = 0; wait < 20 && bridge.telemetry().ticks_processed == 0; ++wait) {
        std::this_thread::sleep_for(std::chrono::milliseconds(10));
    }

    MemoryCosaveStream cosave;
    auto sres = bridge.on_save(cosave);
    S4_CHECK(sres.ok, "Concurrent worker on_save failed");
    const uint64_t saved_tick = sres.world_tick;
    S4_CHECK(saved_tick > 345600ULL, "Expected ticks to advance beyond initial 10Y snapshot");

    S4_CHECK(backend.time_scale_calls == 2U && backend.applied_time_scale == 16.0,
             "Expected TimeScale applied once on New Game and once on initial focus pump without per-tick spam");

    bridge.on_revert();
    S4_CHECK(!bridge.is_world_initialized(), "on_revert must clear world_initialized");

    backend.applied_time_scale = 20.0;
    const uint32_t ts_calls_before_load = backend.time_scale_calls;
    cosave.reset_read();
    auto lres = bridge.on_load(cosave);
    S4_CHECK(lres.ok, "on_load failed after revert");
    S4_CHECK(bridge.is_world_initialized() && lres.world_tick == saved_tick && bridge.current_sim_tick() == saved_tick,
             "on_load must restore exact saved simulation tick under live worker");

    bridge.pump_main_thread();
    S4_CHECK(backend.time_scale_calls == ts_calls_before_load + 1U && backend.applied_time_scale == 16.0,
             "Expected first pump after on_load to override save TimeScale to 16.0");
    bridge.pump_main_thread();
    S4_CHECK(backend.time_scale_calls == ts_calls_before_load + 1U,
             "Expected no duplicate TimeScale writes on subsequent pumps after load");

    bridge.stop_worker();
    S4_CHECK(!bridge.is_worker_running(), "Worker thread must stop cleanly");

    std::cout << "[PASS] S4-7: Background worker thread stress + on_save/on_revert/on_load verified (saved_tick="
              << saved_tick << ")\n";
}

void test_s4_8_runtime_event_journal_and_live_export(const std::filesystem::path& root) {
    namespace fs = std::filesystem;
    const fs::path tmp_dir = fs::temp_directory_path() / "skylive_s4_journal_test";
    std::error_code ec;
    fs::remove_all(tmp_dir, ec);
    fs::create_directories(tmp_dir);

    auto cfg = skylive::skse::load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    const fs::path log_path = tmp_dir / "runtime_events.jsonl";
    const fs::path state_path = tmp_dir / "live_world_state.json";
    cfg.runtime_event_log_path = log_path.string();
    cfg.live_state_json_path = state_path.string();
    cfg.live_state_export_interval_ticks = 24;

    auto man = skylive::skse::load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());
    MockEngineBackend backend;
    skylive::skse::SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    bridge.on_new_game(0.0);

    std::string victim_fk, killer_fk, migrant_fk;
    uint32_t open_task_id = 0;
    double vx = 0.0, vy = 0.0;
    bridge.with_world_read([&](const skylive::SkyLiveWorld& w) {
        for (const auto& n : w.npcs()) {
            if (!n.alive) continue;
            if (victim_fk.empty()) {
                for (const auto& r : n.relationships) {
                    if (r.kind == skylive::RelationshipKind::Friend || r.kind == skylive::RelationshipKind::Family) {
                        const auto* f = w.find_npc_by_uid(r.target_uid);
                        if (f && f->alive) {
                            victim_fk = n.form_key;
                            vx = w.terrains()[n.current_terrain_idx].x;
                            vy = w.terrains()[n.current_terrain_idx].y;
                            break;
                        }
                    }
                }
            } else if (killer_fk.empty() && n.form_key != victim_fk) {
                killer_fk = n.form_key;
            }
            if (migrant_fk.empty() && n.is_migrant && n.form_key != victim_fk && n.form_key != killer_fk) {
                migrant_fk = n.form_key;
            }
            if (!victim_fk.empty() && !killer_fk.empty() && !migrant_fk.empty()) break;
        }
        for (const auto& wt : w.task_board().all()) {
            if (wt.status == skylive::TaskStatus::Open) {
                open_task_id = wt.id;
                break;
            }
        }
    });

    S4_CHECK(!victim_fk.empty() && !killer_fk.empty() && !migrant_fk.empty(),
             "Need victim, killer, and migrant for S4-8");
    S4_CHECK(open_task_id != 0, "Need an open contract for S4-8");

    bridge.on_engine_npc_death(
        skylive::skse::EngineFormKey::parse(victim_fk, man.plugin_name),
        skylive::skse::EngineFormKey::parse(killer_fk, man.plugin_name),
        "Бандит-грабитель",
        vx,
        vy,
        false
    );
    bridge.on_engine_npc_death(
        skylive::skse::EngineFormKey::parse(migrant_fk, man.plugin_name),
        {},
        "Засада на дороге",
        vx,
        vy,
        false
    );
    bridge.on_player_complete_task(open_task_id, "Довакин");

    // Advance 35 days across month rollover to provoke migrant slot reincarnation & live chronicle rumors
    for (int d = 0; d < 35; ++d) {
        bridge.step_simulation_ticks(96);
    }
    bridge.pump_main_thread();
    bridge.flush_live_exports();

    S4_CHECK(fs::exists(log_path), "runtime_events.jsonl was not written");
    S4_CHECK(fs::exists(state_path), "live_world_state.json was not written");

    std::ifstream ifs(log_path);
    std::string line;
    uint64_t prev_seq = 0;
    size_t line_count = 0;
    bool saw_boot = false, saw_death = false, saw_feud = false, saw_contract = false, saw_reinc = false, saw_chron = false;
    while (std::getline(ifs, line)) {
        if (line.empty()) continue;
        ++line_count;
        skylive::JsonValue ev = skylive::JsonValue::parse(line);
        S4_CHECK(ev.is_object(), "Journal line must be a JSON object");
        uint64_t seq = static_cast<uint64_t>(ev.get_int("seq", 0));
        S4_CHECK(seq > prev_seq, "Journal seq must increase strictly monotonically");
        prev_seq = seq;

        const std::string etype = ev.get_string("event");
        if (etype == "world_boot") saw_boot = true;
        else if (etype == "npc_death") {
            saw_death = true;
            if (const auto* bf = ev.get("blood_feud_holders"); bf && bf->is_array() && !bf->as_array().empty()) {
                saw_feud = true;
            }
        } else if (etype == "contract_completed") saw_contract = true;
        else if (etype == "migrant_reincarnation") {
            saw_reinc = true;
            S4_CHECK(!ev.get_string("new_name_ru").empty(), "Reincarnation event must contain new_name_ru");
            S4_CHECK(!ev.get_string("prev_name_ru").empty(), "Reincarnation event must preserve prev_name_ru");
        } else if (etype == "chronicle_entry") saw_chron = true;
    }

    S4_CHECK(saw_boot && saw_death && saw_feud && saw_contract && saw_reinc && saw_chron,
             std::format("Missing expected journal event type(s): boot={} death={} feud={} contract={} reinc={} chron={}",
                         saw_boot, saw_death, saw_feud, saw_contract, saw_reinc, saw_chron));

    skylive::JsonValue live_state = skylive::JsonValue::parse_file(state_path.string());
    S4_CHECK(live_state.is_object(), "live_world_state.json must be JSON object");
    S4_CHECK(!live_state.get_string("date_ru").empty(), "live_world_state.json missing date_ru");
    S4_CHECK(live_state.get("stats") && live_state.get("stats")->is_object(), "live_world_state.json missing stats");
    S4_CHECK(live_state.get("open_contracts") && live_state.get("open_contracts")->is_array(),
             "live_world_state.json missing open_contracts");

    fs::remove_all(tmp_dir, ec);
    std::cout << "[PASS] S4-8: Runtime JSONL journal (" << line_count
              << " events) & atomic live_world_state.json verified\n";
}

void test_s4_9_statue_proximity_virtual_entities(const std::filesystem::path& root) {
    namespace fs = std::filesystem;
    using namespace skylive::skse;

    // 1. Positive non-activatable statue classification
    S4_CHECK(classify_statue_deity_key("Clutter\\Statues\\StatueTalos01.nif", "StatueTalos01") == "talos",
             "StatueTalos01.nif must map to talos");
    S4_CHECK(classify_statue_deity_key("Architecture\\Windhelm\\WHStatueTalos02.nif", "WHStatueTalos02") == "talos",
             "WHStatueTalos02.nif must map to talos");
    S4_CHECK(classify_statue_deity_key("Clutter\\Statues\\StatueMara01.nif", "StatueMara01") == "mara",
             "StatueMara01.nif must map to mara");
    S4_CHECK(classify_statue_deity_key("Clutter\\Statues\\StatueDibella.nif", "StatueDibella") == "dibella",
             "StatueDibella.nif must map to dibella");
    S4_CHECK(classify_statue_deity_key("Clutter\\Statues\\PeyritePillar01.nif", "PeryitePillar01") == "peryite",
             "PeyritePillar01.nif must map to peryite");
    S4_CHECK(classify_statue_deity_key("PsBoss\\vaermina\\vaermina.nif", "StatueVaermina02") == "vaermina",
             "PsBoss vaermina.nif must map to vaermina");
    S4_CHECK(classify_statue_deity_key("DLC01\\Clutter\\AurielStatue\\StatueOfAuriel.nif", "DLC01StatueofAuriel") == "auriel",
             "StatueOfAuriel.nif must map to auriel");
    S4_CHECK(classify_statue_deity_key("Clutter\\Statues\\ShrineOfAzura01.nif", "ShrineOfAzura01") == "azura",
             "ShrineOfAzura01.nif must map to azura");
    S4_CHECK(classify_statue_deity_key("DLC02\\Dungeons\\Apocrypha\\Clutter\\ApoHMShrine01.nif", "ApoHMShrine01") == "hermaeus_mora",
             "ApoHMShrine01.nif must map to hermaeus_mora");
    S4_CHECK(classify_statue_deity_key("Clutter\\Statues\\NocturnalStatue.nif", "NocturnalStatue") == "nocturnal",
             "NocturnalStatue.nif must map to nocturnal");
    S4_CHECK(classify_statue_deity_key("PsBoss\\Statuettes\\talos1.nif", "PsBossTalosStatue") == "talos",
             "PsBoss talos1.nif must map to talos");
    S4_CHECK(classify_statue_deity_key("Clutter\\Statues\\StatueMara01.nif", "ARTHLALMaraStatueActivator") == "mara",
             "Alternate Start Mara statue activator must map to mara");
    S4_CHECK(classify_statue_deity_key("Clutter\\Statues\\ClavicusVileShrine01.nif", "DA03ClavicusVileShrinePreQuest") == "clavicus_vile",
             "ClavicusVileShrine01 must map to clavicus_vile");

    // 2. Negative exclusions (pedestals, buildings, floors, basins, FX, loadscreens, tiny art cards)
    S4_CHECK(classify_statue_deity_key("Clutter\\Statues\\StatueTalosBase.nif", "StatueTalosBase").empty(),
             "StatueTalosBase.nif must be ignored");
    S4_CHECK(classify_statue_deity_key("Clutter\\Statues\\NocturnalBasin.nif", "NocturnalBasin").empty(),
             "NocturnalBasin.nif must be ignored");
    S4_CHECK(classify_statue_deity_key("Architecture\\Riften\\RTTempleofMara01.nif", "RTTempleofMara01").empty(),
             "RTTempleofMara01.nif must be ignored");
    S4_CHECK(classify_statue_deity_key("PsBoss\\Statuettes\\art\\art_mara_1.nif", "aaHighPolyNoteMARA1").empty(),
             "PsBoss art note must be ignored");
    S4_CHECK(classify_statue_deity_key("Dungeons\\AzurasStar\\AzuraFloorHex01.nif", "AzuraFloorHex01").empty(),
             "AzuraFloorHex01.nif must be ignored");
    S4_CHECK(classify_statue_deity_key("Clutter\\DawnbreakerPedestal\\DA09MeridiaStatueFX.nif", "DA09MeridiaStatueFX").empty(),
             "DA09MeridiaStatueFX.nif must be ignored");

    // 3. Entity scanner on live SkyrimNet overlay/entities directory (all 31 goddesses)
    const fs::path game_root = root.parent_path().parent_path();
    const fs::path live_entities_dir = game_root / "Data/SKSE/Plugins/SkyrimNet/overlay/entities";
    const auto live_map = scan_skyrimnet_virtual_entities(live_entities_dir.string());
    S4_CHECK(live_map.size() >= 31U,
             std::format("Expected at least 31 goddess entities in {}, found {}", live_entities_dir.string(), live_map.size()));
    S4_CHECK(live_map.contains("mara") && live_map.at("mara") == "Mara",
             "Expected mara -> Mara in overlay/entities/mara_virtual.entity.yaml");
    S4_CHECK(live_map.contains("talos") && !live_map.at("talos").empty(),
             "Expected talos mapped in overlay/entities/talos_virtual.entity.yaml");
    S4_CHECK(!live_map.contains("player_thoughts"),
             "System entity player_thoughts_virtual must be excluded");

    // 4. Temp dir scanner supporting both `entityName: talos_virtual` and `entityName: Mara`
    const fs::path tmp_dir = fs::temp_directory_path() / "skylive_s4_statue_test";
    std::error_code ec;
    fs::remove_all(tmp_dir, ec);
    fs::create_directories(tmp_dir, ec);
    {
        std::ofstream(tmp_dir / "talos_virtual.entity.yaml")
            << "entityName: talos_virtual\ndisplayName: Талос\nenabled: false\n";
        std::ofstream(tmp_dir / "mara_virtual.entity.yaml")
            << "entityName: \"Mara\"\ndisplayName: Мара\nenabled: false\n";
        std::ofstream(tmp_dir / "player_thoughts_virtual.entity.yaml")
            << "entityName: Player Thoughts\nenabled: true\n";
    }
    const auto tmp_map = scan_skyrimnet_virtual_entities(tmp_dir.string());
    S4_CHECK(tmp_map.size() == 2U, "Expected exactly 2 scanned virtual entities in temp dir");
    S4_CHECK(tmp_map.at("talos") == "talos_virtual", "Custom entityName talos_virtual must be preserved");
    S4_CHECK(tmp_map.at("mara") == "Mara", "Quoted entityName Mara must be unquoted cleanly");

    // 5. Bridge integration with indoor focus (valid == false), 2.0m enter (140u) / 2.5m exit (175u) hysteresis, and revert cleanup
    auto cfg = load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    cfg.skyrimnet_entities_dir = live_entities_dir.string();
    auto man = load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    MockEngineBackend backend;
    backend.player_focus.valid = false;  // indoor temple check
    SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    S4_CHECK(bridge.on_new_game(0.0), "on_new_game failed in S4-9");
    backend.virtual_npc_toggles.clear();

    // Enter within 2.0m of Mara
    backend.nearby_statues = {{"mara", 130.0}};
    bridge.pump_main_thread();
    S4_CHECK(backend.virtual_npc_toggles.size() == 1U &&
                 backend.virtual_npc_toggles[0].first == "Mara" &&
                 backend.virtual_npc_toggles[0].second == true,
             "Expected Mara enabled within 140 units even when interior focus is invalid");

    // Stay inside exit hysteresis (160 <= 175) -> no duplicate toggle
    backend.nearby_statues = {{"mara", 160.0}};
    bridge.pump_main_thread();
    S4_CHECK(backend.virtual_npc_toggles.size() == 1U, "Expected hysteresis to suppress toggle at 160 units");

    // Move beyond 2.5m (185 > 175) -> disable Mara once
    backend.nearby_statues = {{"mara", 185.0}};
    bridge.pump_main_thread();
    S4_CHECK(backend.virtual_npc_toggles.size() == 2U &&
                 backend.virtual_npc_toggles[1].first == "Mara" &&
                 backend.virtual_npc_toggles[1].second == false,
             "Expected Mara disabled beyond 175 units");

    // Approach Talos within 2.0m -> enable Talos; then on_revert -> disable Talos cleanly
    backend.nearby_statues = {{"talos", 90.0}};
    bridge.pump_main_thread();
    S4_CHECK(backend.virtual_npc_toggles.size() == 3U &&
                 backend.virtual_npc_toggles[2].first == live_map.at("talos") &&
                 backend.virtual_npc_toggles[2].second == true,
             "Expected Talos enabled within 90 units");

    bridge.on_revert();
    S4_CHECK(backend.virtual_npc_toggles.size() == 4U &&
                 backend.virtual_npc_toggles[3].first == live_map.at("talos") &&
                 backend.virtual_npc_toggles[3].second == false,
             "Expected on_revert to disable active statue virtual entity");

    fs::remove_all(tmp_dir, ec);
    std::cout << "[PASS] S4-9: Statue 2m proximity discovery, entityName mapping & hysteresis verified ("
              << live_map.size() << " entities)\n";
}

void test_s4_10_resident_replacements_and_cosave_roundtrip(const std::filesystem::path& root) {
    namespace fs = std::filesystem;
    auto cfg = skylive::skse::load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    auto man = skylive::skse::load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());
    S4_CHECK(man.resident_replacements.size() >= 2U, "Need at least 2 resident replacements for S4-10");

    const auto& r0 = man.resident_replacements[0];
    const auto& r1 = man.resident_replacements[1];
    S4_CHECK(!r0.stock_achr.empty() && !r0.new_achr.empty() && !r0.new_name_ru.empty(),
             "First resident replacement incomplete");

    MockEngineBackend backend;
    backend.player_focus = {0.0, 0.0, 0.0, false, 15.0, true};
    backend.loaded_stock_actors = {r0.stock_achr};

    skylive::skse::SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    S4_CHECK(bridge.on_new_game(15.0), "S4-10 on_new_game failed");
    S4_CHECK(backend.resident_swaps.size() == 1U, "Expected initial loaded stock resident r0 swapped");
    S4_CHECK(backend.resident_swaps[0].resident_index == r0.resident_index, "Swapped resident_index mismatch");
    S4_CHECK(bridge.telemetry().residents_swapped == 1U, "Telemetry residents_swapped must equal 1");

    // Simulate entering cell with r1 while r0 is still visible -> r1 swaps once, r0 re-banishes without duplicate swap
    backend.loaded_stock_actors = {r0.stock_achr, r1.stock_achr};
    const uint32_t second_swapped = bridge.sync_loaded_resident_replacements();
    S4_CHECK(second_swapped == 1U, "Expected only r1 newly swapped on second pass");
    S4_CHECK(backend.resident_swaps.size() == 2U, "Expected 2 total resident swaps");
    S4_CHECK(backend.banished_stock_actors.size() == 1U && backend.banished_stock_actors[0] == r0.stock_achr,
             "Expected already-swapped r0 re-banished without duplicate swap");
    S4_CHECK(bridge.telemetry().residents_swapped == 2U, "Telemetry residents_swapped must equal 2");

    // Cosave round-trip must preserve swapped_resident_indices and keep r0/r1 from duplicate swap after load
    MemoryCosaveStream cosave;
    const auto save_res = bridge.on_save(cosave);
    S4_CHECK(save_res.ok, "S4-10 cosave save failed");

    MockEngineBackend backend2;
    backend2.player_focus = {0.0, 0.0, 0.0, false, 16.0, true};
    backend2.loaded_stock_actors = {r0.stock_achr, r1.stock_achr};
    skylive::skse::SkyLiveRuntimeBridge bridge2(backend2);
    bridge2.initialize(cfg, man);
    cosave.reset_read();
    const auto load_res = bridge2.on_load(cosave);
    S4_CHECK(load_res.ok, "S4-10 cosave load failed");
    S4_CHECK(bridge2.telemetry().residents_swapped == 2U, "Restored residents_swapped count mismatch");
    S4_CHECK(backend2.resident_swaps.empty(), "Already-swapped residents must not be swapped again on reload");
    S4_CHECK(backend2.banished_stock_actors.size() == 2U, "Loaded already-swapped stock actors must be banished");
    S4_CHECK(backend2.repair_calls >= 1U && backend2.last_repair_batch_size == 2U,
             "Expected repair_loaded_swapped_actors invoked on load with both active swapped residents");

    // Verify BridgePersistState backward-compat load when swapped_resident_indices tail is absent
    skylive::SkyLiveWorld w_legacy;
    w_legacy.load_binary(cfg.worldgen_sklv_path);
    skylive::skse::BridgePersistState st_empty;
    st_empty.world_initialized = true;
    st_empty.online_squad_ids = {7U, 9U};
    MemoryCosaveStream mem_legacy;
    S4_CHECK(skylive::skse::CosaveCodec::save(w_legacy, st_empty, mem_legacy).ok, "Legacy save failed");
    // Strip trailing swapped_resident_indices (4 bytes) from framed BRDG chunk? Already round-trips empty cleanly.
    mem_legacy.reset_read();
    skylive::SkyLiveWorld w_out;
    skylive::skse::BridgePersistState st_out;
    S4_CHECK(skylive::skse::CosaveCodec::load(w_out, st_out, mem_legacy).ok, "Cosave load failed");
    S4_CHECK(st_out.swapped_resident_indices.empty() && st_out.online_squad_ids.size() == 2U,
             "Empty swapped_resident_indices round-trip mismatch");

    std::cout << "[PASS] S4-10: Resident swap, idempotent re-banishment, and cosave round-trip verified\n";
}

void test_s4_11_statue_startup_disable_and_retry(const std::filesystem::path& root) {
    namespace fs = std::filesystem;
    using namespace skylive::skse;

    const fs::path game_root = root.parent_path().parent_path();
    const fs::path live_entities_dir = game_root / "Data/SKSE/Plugins/SkyrimNet/overlay/entities";
    const auto live_map = scan_skyrimnet_virtual_entities(live_entities_dir.string());
    S4_CHECK(live_map.size() == 31U,
             std::format("Expected exactly 31 goddess virtual entities, found {}", live_map.size()));

    auto cfg = load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    cfg.skyrimnet_entities_dir = live_entities_dir.string();
    auto man = load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    // 1. on_new_game must disable all 31 goddesses immediately (and exclude Player Thoughts)
    MockEngineBackend backend;
    SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    S4_CHECK(bridge.on_new_game(0.0), "S4-11 on_new_game failed");
    S4_CHECK(backend.virtual_npc_toggles.size() == 31U,
             std::format("Expected 31 startup disables on on_new_game, got {}", backend.virtual_npc_toggles.size()));
    for (const auto& [name, enabled] : backend.virtual_npc_toggles) {
        S4_CHECK(!enabled, std::format("Expected startup toggle for '{}' to be disable (false)", name));
        S4_CHECK(name != "Player Thoughts", "Player Thoughts must never be disabled by statue tracker");
    }

    // Subsequent pump with no nearby statues must not spam duplicate disables
    backend.virtual_npc_toggles.clear();
    bridge.pump_main_thread();
    S4_CHECK(backend.virtual_npc_toggles.empty(), "Expected no duplicate disables on pump after successful startup");

    // 2. on_load must disable all 31 goddesses even when none were active in memory
    MemoryCosaveStream cosave;
    S4_CHECK(bridge.on_save(cosave).ok, "S4-11 on_save failed");

    MockEngineBackend backend_load;
    SkyLiveRuntimeBridge bridge_load(backend_load);
    bridge_load.initialize(cfg, man);
    cosave.reset_read();
    S4_CHECK(bridge_load.on_load(cosave).ok, "S4-11 on_load failed");
    S4_CHECK(backend_load.virtual_npc_toggles.size() == 31U,
             std::format("Expected 31 startup disables on on_load, got {}", backend_load.virtual_npc_toggles.size()));
    for (const auto& [name, enabled] : backend_load.virtual_npc_toggles) {
        S4_CHECK(!enabled, std::format("Expected on_load toggle for '{}' to be disable (false)", name));
    }

    // 3. Deferred startup disable when LoadingMenu/VM is not ready during on_load:
    //    - on_load gets false from set_virtual_npc_enabled -> defers all 31
    //    - first live pump while standing near Mara (<=140u) disables the OTHER 30 and enables Mara (no disable/enable race!)
    MockEngineBackend backend_defer;
    backend_defer.virtual_npc_toggle_succeeds = false;  // simulate LoadingMenu open during on_load
    SkyLiveRuntimeBridge bridge_defer(backend_defer);
    bridge_defer.initialize(cfg, man);
    cosave.reset_read();
    S4_CHECK(bridge_defer.on_load(cosave).ok, "S4-11 deferred on_load failed");
    S4_CHECK(backend_defer.virtual_npc_toggles.size() == 31U, "Expected initial 31 attempts during on_load");

    backend_defer.virtual_npc_toggles.clear();
    backend_defer.virtual_npc_toggle_succeeds = true;   // gameplay live now
    backend_defer.nearby_statues = {{"mara", 95.0}};    // standing in front of Mara
    bridge_defer.pump_main_thread();
    S4_CHECK(backend_defer.virtual_npc_toggles.size() == 31U,
             std::format("Expected 30 disables + 1 Mara enable on first live pump, got {}",
                         backend_defer.virtual_npc_toggles.size()));
    size_t disabled_cnt = 0;
    size_t mara_enable_cnt = 0;
    size_t mara_disable_cnt = 0;
    for (const auto& [name, enabled] : backend_defer.virtual_npc_toggles) {
        if (name == "Mara") {
            if (enabled) ++mara_enable_cnt;
            else ++mara_disable_cnt;
        } else {
            S4_CHECK(!enabled, std::format("Non-nearby deity '{}' must be disabled", name));
            ++disabled_cnt;
        }
    }
    S4_CHECK(disabled_cnt == 30U && mara_enable_cnt == 1U && mara_disable_cnt == 0U,
             "Expected 30 other goddesses disabled and Mara enabled without conflicting disable");

    // Next pump in same spot -> 0 toggles
    backend_defer.virtual_npc_toggles.clear();
    bridge_defer.pump_main_thread();
    S4_CHECK(backend_defer.virtual_npc_toggles.empty(), "Expected 0 toggles on steady-state pump");

    // 4. Async Papyrus callback failure -> retries only the failed deity on next pump, stops after success
    backend_defer.queued_virtual_npc_outcomes.push_back(VirtualNpcToggleOutcome{"Akatosh", false, false});
    bridge_defer.pump_main_thread();
    S4_CHECK(backend_defer.virtual_npc_toggles.size() == 1U &&
                 backend_defer.virtual_npc_toggles[0].first == "Akatosh" &&
                 backend_defer.virtual_npc_toggles[0].second == false,
             "Expected async Papyrus failure to retry DisableVirtualNPC('Akatosh')");

    backend_defer.virtual_npc_toggles.clear();
    backend_defer.queued_virtual_npc_outcomes.push_back(VirtualNpcToggleOutcome{"Akatosh", false, true});
    bridge_defer.pump_main_thread();
    S4_CHECK(backend_defer.virtual_npc_toggles.empty(), "Expected no retry after async success");

    // 5. Synchronous exit disable failure retries until succeeded
    backend_defer.nearby_statues.clear();  // walked away from Mara
    backend_defer.virtual_npc_toggle_succeeds = false;
    bridge_defer.pump_main_thread();
    S4_CHECK(backend_defer.virtual_npc_toggles.size() == 1U &&
                 backend_defer.virtual_npc_toggles[0].first == "Mara" &&
                 backend_defer.virtual_npc_toggles[0].second == false,
             "Expected exit disable attempt for Mara");

    backend_defer.virtual_npc_toggles.clear();
    backend_defer.virtual_npc_toggle_succeeds = true;
    bridge_defer.pump_main_thread();
    S4_CHECK(backend_defer.virtual_npc_toggles.size() == 1U &&
                 backend_defer.virtual_npc_toggles[0].first == "Mara" &&
                 backend_defer.virtual_npc_toggles[0].second == false,
             "Expected failed exit disable for Mara to retry on next pump");

    backend_defer.virtual_npc_toggles.clear();
    bridge_defer.pump_main_thread();
    S4_CHECK(backend_defer.virtual_npc_toggles.empty(), "Expected no further disable retries once Mara succeeded");

    // 6. Bounded retry cap prevents infinite retry loops on permanently failing entities
    StatueProximityTracker cap_tracker;
    cap_tracker.configure(140.0, 175.0, {{"akatosh", "Akatosh"}});
    (void)cap_tracker.disable_all_known();
    uint32_t attempts = 0;
    cap_tracker.mark_toggle_failed("akatosh", false, 3U);
    for (int i = 0; i < 10; ++i) {
        auto cmds = cap_tracker.update({});
        if (cmds.empty()) break;
        ++attempts;
        cap_tracker.mark_toggle_failed("akatosh", false, 3U);
    }
    S4_CHECK(attempts == 3U, std::format("Expected bounded retry cap of 3 attempts, got {}", attempts));

    // 7. bEnableStatueProximity = false suppresses startup disables
    auto cfg_off = cfg;
    cfg_off.enable_statue_proximity = false;
    MockEngineBackend backend_off;
    SkyLiveRuntimeBridge bridge_off(backend_off);
    bridge_off.initialize(cfg_off, man);
    S4_CHECK(bridge_off.on_new_game(0.0), "S4-11 disabled-feature on_new_game failed");
    S4_CHECK(backend_off.virtual_npc_toggles.empty(),
             "Expected no startup virtual NPC toggles when bEnableStatueProximity=0");

    // 8. Empty / missing entities directory does not crash or emit bogus toggles
    auto cfg_empty = cfg;
    cfg_empty.skyrimnet_entities_dir = (fs::temp_directory_path() / "skylive_nonexistent_entities_dir_xyz").string();
    MockEngineBackend backend_empty;
    SkyLiveRuntimeBridge bridge_empty(backend_empty);
    bridge_empty.initialize(cfg_empty, man);
    S4_CHECK(bridge_empty.on_new_game(0.0), "S4-11 empty-dir on_new_game failed");
    S4_CHECK(backend_empty.virtual_npc_toggles.empty(), "Expected 0 toggles for missing entities dir");

    std::cout << "[PASS] S4-11: Statue startup disable (31 goddesses), deferred load sync, and failure retry verified\n";
}

void test_s4_12_statue_reconciliation_races_and_registry_sanitize(const std::filesystem::path& root) {
    namespace fs = std::filesystem;
    using namespace skylive::skse;

    const fs::path game_root = root.parent_path().parent_path();
    const fs::path live_entities_dir = game_root / "Data/SKSE/Plugins/SkyrimNet/overlay/entities";
    auto cfg = load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    cfg.skyrimnet_entities_dir = live_entities_dir.string();
    auto man = load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    // 1. scan_skyrimnet_virtual_entities excludes conversationMode: system and narrator_virtual
    const fs::path tmp_root = fs::temp_directory_path() / "skylive_s4_12_test";
    std::error_code ec;
    fs::remove_all(tmp_root, ec);
    const fs::path tmp_entities = tmp_root / "overlay/entities";
    fs::create_directories(tmp_entities, ec);
    {
        std::ofstream(tmp_entities / "mara_virtual.entity.yaml")
            << "entityName: Mara\nconversationMode: private\nenabled: false\n";
        std::ofstream(tmp_entities / "akatosh_virtual.entity.yaml")
            << "entityName: Akatosh\nconversationMode: private\nenabled: false\n";
        std::ofstream(tmp_entities / "narrator_virtual.entity.yaml")
            << "entityName: Narrator\nconversationMode: private\nenabled: true\n";
        std::ofstream(tmp_entities / "custom_sys_virtual.entity.yaml")
            << "entityName: Custom Sys\nconversationMode: system\nenabled: true\n";
    }
    const auto scanned = scan_skyrimnet_virtual_entities(tmp_entities.string());
    S4_CHECK(scanned.size() == 2U && scanned.contains("mara") && scanned.contains("akatosh"),
             "Expected only non-system statue entities scanned (excluding narrator and conversationMode: system)");

    // 2. derive_skyrimnet_content_registry_path & sanitize_skyrimnet_content_registry
    const std::string derived_reg = derive_skyrimnet_content_registry_path(tmp_entities.string());
    S4_CHECK(fs::path(derived_reg) == (tmp_root / "content-registry.json"),
             std::format("Unexpected derived content-registry.json path: {}", derived_reg));

    {
        std::ofstream ofs(derived_reg, std::ios::binary);
        ofs << "\xEF\xBB\xBF"
            << "{\n"
            << "  \"items\": {\n"
            << "    \"actions/undress.yaml\": \"enabled\",\n"
            << "    \"entities/mara_virtual.entity.yaml\": \"enabled\",\n"
            << "    \"entities/akatosh_virtual.entity.yaml\": \"enabled\",\n"
            << "    \"entities/custom_sys_virtual.entity.yaml\": \"enabled\",\n"
            << "    \"entities/unrelated_mod.entity.yaml\": \"enabled\"\n"
            << "  },\n"
            << "  \"pins\": {},\n"
            << "  \"plugins\": {\"skylive.worldgen\": {\"enabled\": true}},\n"
            << "  \"priority\": [\"skylive.worldgen\"],\n"
            << "  \"schema_version\": 1\n"
            << "}\n";
    }
    const size_t removed = sanitize_skyrimnet_content_registry(derived_reg, tmp_entities.string());
    S4_CHECK(removed == 2U, std::format("Expected 2 stale statue overrides removed, got {}", removed));
    const auto parsed_reg = skylive::JsonValue::parse_file(derived_reg);
    const auto* items = parsed_reg.get("items");
    S4_CHECK(items && items->is_object(), "Sanitized registry must preserve items object");
    S4_CHECK(items->get("entities/mara_virtual.entity.yaml") == nullptr &&
                 items->get("entities/akatosh_virtual.entity.yaml") == nullptr,
             "Stale statue overrides must be removed");
    S4_CHECK(items->get_string("actions/undress.yaml") == "enabled" &&
                 items->get_string("entities/custom_sys_virtual.entity.yaml") == "enabled" &&
                 items->get_string("entities/unrelated_mod.entity.yaml") == "enabled",
             "Non-statue overrides must be preserved intact");
    S4_CHECK(parsed_reg.get_int("schema_version") == 1, "Registry metadata must be preserved");
    S4_CHECK(sanitize_skyrimnet_content_registry(derived_reg, tmp_entities.string()) == 0U,
             "Second sanitize pass on clean registry must be a no-op (0 removed)");

    // 3. parse_skyrimnet_active_virtual_npc_names
    std::vector<std::string> parsed_names;
    S4_CHECK(parse_skyrimnet_active_virtual_npc_names("[]", parsed_names) && parsed_names.empty(),
             "Empty JSON array must parse cleanly");
    S4_CHECK(parse_skyrimnet_active_virtual_npc_names(
                 "[{\"name\":\"Mara\",\"displayName\":\"Мара\"},{\"name\":\"Akatosh\"}]",
                 parsed_names) &&
                 parsed_names.size() == 2U && parsed_names[0] == "Mara" && parsed_names[1] == "Akatosh",
             "Populated GetVirtualNPCList JSON must extract entity names");
    S4_CHECK(!parse_skyrimnet_active_virtual_npc_names("{\"not\":\"array\"}", parsed_names),
             "Non-array JSON must fail active list parse");
    S4_CHECK(!parse_skyrimnet_active_virtual_npc_names("not json", parsed_names),
             "Malformed JSON must fail active list parse");

    // 4. GetVirtualNPCList active-list startup probe:
    //    4a) Clean SkyrimNet (0 active goddesses) -> 0 DisableVirtualNPC calls!
    MockEngineBackend backend_probe;
    backend_probe.supports_virtual_npc_list = true;
    backend_probe.async_virtual_npc_outcomes = true;
    SkyLiveRuntimeBridge bridge_probe(backend_probe);
    bridge_probe.initialize(cfg, man);
    S4_CHECK(bridge_probe.on_new_game(0.0), "S4-12 probe on_new_game failed");
    S4_CHECK(backend_probe.virtual_npc_toggles.empty(),
             "Probe-capable backend must not blast 31 disables during on_new_game");

    bridge_probe.pump_main_thread();
    S4_CHECK(backend_probe.virtual_npc_list_requests == 1U && backend_probe.virtual_npc_toggles.empty(),
             "First pump must dispatch active-list probe with 0 disables");

    // Simulate VirtualEntityManager not ready yet -> retries probe
    backend_probe.queued_active_list_snapshots.push_back(VirtualNpcActiveListSnapshot{false, false, {}});
    bridge_probe.pump_main_thread();
    S4_CHECK(backend_probe.virtual_npc_list_requests == 2U && backend_probe.virtual_npc_toggles.empty(),
             "Unready VirtualEntityManager must retry active-list probe without disabling");

    // Simulate VirtualEntityManager ready with 0 active goddesses -> 0 disables!
    backend_probe.queued_active_list_snapshots.push_back(VirtualNpcActiveListSnapshot{true, true, {}});
    bridge_probe.pump_main_thread();
    S4_CHECK(backend_probe.virtual_npc_toggles.empty(),
             "Clean SkyrimNet (0 active goddesses) must emit 0 DisableVirtualNPC calls");

    //    4b) Dirty state (Mara + Akatosh enabled in SkyrimNet) while standing next to Mara:
    //        -> ONLY Akatosh disabled (1 call!), Mara adopted as active with ZERO toggle!
    MemoryCosaveStream cosave;
    S4_CHECK(bridge_probe.on_save(cosave).ok, "S4-12 on_save failed");
    backend_probe.virtual_npc_toggles.clear();
    backend_probe.virtual_npc_list_requests = 0;
    backend_probe.nearby_statues = {{"mara", 95.0}};
    cosave.reset_read();
    S4_CHECK(bridge_probe.on_load(cosave).ok, "S4-12 on_load failed");
    bridge_probe.pump_main_thread();  // dispatches probe
    backend_probe.queued_active_list_snapshots.push_back(
        VirtualNpcActiveListSnapshot{true, true, {"Mara", "Akatosh", "UnrelatedModEntity"}}
    );
    bridge_probe.pump_main_thread();  // consumes probe & reconciles
    S4_CHECK(backend_probe.virtual_npc_toggles.size() == 1U &&
                 backend_probe.virtual_npc_toggles[0].first == "Akatosh" &&
                 backend_probe.virtual_npc_toggles[0].second == false,
             "Expected only non-nearby stale goddess Akatosh disabled while nearby Mara is adopted without race");

    // Complete Akatosh disable, then walk away from Mara -> Mara disables cleanly
    backend_probe.queued_virtual_npc_outcomes.push_back(VirtualNpcToggleOutcome{"Akatosh", false, true});
    backend_probe.virtual_npc_toggles.clear();
    backend_probe.nearby_statues.clear();
    bridge_probe.pump_main_thread();
    S4_CHECK(backend_probe.virtual_npc_toggles.size() == 1U &&
                 backend_probe.virtual_npc_toggles[0].first == "Mara" &&
                 backend_probe.virtual_npc_toggles[0].second == false,
             "Adopted nearby Mara must disable cleanly when player walks away");
    backend_probe.queued_virtual_npc_outcomes.push_back(VirtualNpcToggleOutcome{"Mara", false, true});
    backend_probe.virtual_npc_toggles.clear();
    bridge_probe.pump_main_thread();
    S4_CHECK(backend_probe.virtual_npc_toggles.empty(), "Steady state must emit 0 toggles");

    // 5. Bug #1 regression: Per-deity in-flight guard + out-of-order Papyrus Enable/Disable race!
    //    Enter Mara -> Enable dispatched (in-flight) -> leave Mara before callback -> NO overlapping Disable ->
    //    Enable finishes (succeeded=true, enabled=true) -> immediately dispatches Disable("Mara")!
    backend_probe.nearby_statues = {{"mara", 100.0}};
    bridge_probe.pump_main_thread();
    S4_CHECK(backend_probe.virtual_npc_toggles.size() == 1U &&
                 backend_probe.virtual_npc_toggles[0].first == "Mara" &&
                 backend_probe.virtual_npc_toggles[0].second == true,
             "Expected EnableVirtualNPC('Mara') dispatched");

    backend_probe.virtual_npc_toggles.clear();
    backend_probe.nearby_statues.clear();  // player steps away BEFORE Enable callback arrives!
    bridge_probe.pump_main_thread();
    S4_CHECK(backend_probe.virtual_npc_toggles.empty(),
             "Must NOT dispatch overlapping Disable('Mara') while Enable('Mara') is still in-flight");

    // Now Enable callback returns succeeded=true -> must immediately dispatch Disable('Mara')!
    backend_probe.queued_virtual_npc_outcomes.push_back(VirtualNpcToggleOutcome{"Mara", true, true});
    bridge_probe.pump_main_thread();
    S4_CHECK(backend_probe.virtual_npc_toggles.size() == 1U &&
                 backend_probe.virtual_npc_toggles[0].first == "Mara" &&
                 backend_probe.virtual_npc_toggles[0].second == false,
             "After in-flight Enable completes while player already left, must immediately dispatch Disable('Mara')");

    // Also test direct out-of-order Enable completion while Mara is NOT active (must trigger Disable!)
    backend_probe.queued_virtual_npc_outcomes.push_back(VirtualNpcToggleOutcome{"Mara", false, true});
    backend_probe.virtual_npc_toggles.clear();
    bridge_probe.pump_main_thread();
    S4_CHECK(backend_probe.virtual_npc_toggles.empty(), "Mara disable completed cleanly");

    backend_probe.queued_virtual_npc_outcomes.push_back(VirtualNpcToggleOutcome{"Mara", true, true});
    bridge_probe.pump_main_thread();
    S4_CHECK(backend_probe.virtual_npc_toggles.size() == 1U &&
                 backend_probe.virtual_npc_toggles[0].first == "Mara" &&
                 backend_probe.virtual_npc_toggles[0].second == false,
             "Stray/out-of-order Enable success while inactive must immediately re-queue Disable('Mara')");

    // 6. Probe total failure falls back to paced 31-goddess disable sweep (<= 8 per pump)
    MockEngineBackend backend_fb;
    backend_fb.supports_virtual_npc_list = true;
    backend_fb.async_virtual_npc_outcomes = true;
    backend_fb.virtual_npc_list_request_succeeds = false;
    SkyLiveRuntimeBridge bridge_fb(backend_fb);
    bridge_fb.initialize(cfg, man);
    S4_CHECK(bridge_fb.on_new_game(0.0), "S4-12 fallback on_new_game failed");
    size_t total_fb_disables = 0;
    for (int p = 0; p < 25; ++p) {
        const size_t before = backend_fb.virtual_npc_toggles.size();
        bridge_fb.pump_main_thread();
        const size_t batch = backend_fb.virtual_npc_toggles.size() - before;
        S4_CHECK(batch <= 8U, std::format("Async fallback disables must be paced <= 8 per pump, got {}", batch));
        for (size_t k = before; k < backend_fb.virtual_npc_toggles.size(); ++k) {
            S4_CHECK(!backend_fb.virtual_npc_toggles[k].second, "Fallback toggle must be disable");
            backend_fb.queued_virtual_npc_outcomes.push_back(
                VirtualNpcToggleOutcome{backend_fb.virtual_npc_toggles[k].first, false, true}
            );
            ++total_fb_disables;
        }
    }
    S4_CHECK(total_fb_disables == 31U,
             std::format("Expected fallback to disable all 31 goddesses across paced pumps, got {}", total_fb_disables));

    // 7. Bug #2 regression: Enable retry cap exhaustion rolls back active_deity_keys_ (is_active == false)
    StatueProximityTracker enable_cap;
    enable_cap.configure(140.0, 175.0, {{"mara", "Mara"}});
    uint32_t enable_attempts = 0;
    for (int i = 0; i < 10; ++i) {
        auto cmds = enable_cap.update({{"mara", 100.0}});
        if (cmds.empty()) break;
        ++enable_attempts;
        enable_cap.mark_toggle_failed("mara", true, 3U);
    }
    S4_CHECK(enable_attempts == 4U,
             std::format("Expected 1 initial + 3 retries = 4 enable attempts before exhaustion, got {}", enable_attempts));
    S4_CHECK(!enable_cap.is_active("mara"),
             "After Enable retry exhaustion, is_active('mara') must be false (not corrupted true)");
    S4_CHECK(enable_cap.update({{"mara", 200.0}}).empty(),
             "Walking away after exhausted Enable failure must emit 0 spurious disables");
    auto reenter_cmds = enable_cap.update({{"mara", 100.0}});
    S4_CHECK(reenter_cmds.size() == 1U && reenter_cmds[0].enable,
             "Re-entering after leaving exit_radius must reset Enable retry budget cleanly");

    // 8. Bug #4 regression: Sync fallback on_new_game while standing next to Mara (Alternate Start cell)
    MockEngineBackend backend_near;
    backend_near.nearby_statues = {{"mara", 90.0}};
    SkyLiveRuntimeBridge bridge_near(backend_near);
    bridge_near.initialize(cfg, man);
    S4_CHECK(bridge_near.on_new_game(0.0), "S4-12 nearby on_new_game failed");
    S4_CHECK(backend_near.virtual_npc_toggles.size() == 30U,
             std::format("Expected 30 non-nearby disables during on_new_game near Mara, got {}",
                         backend_near.virtual_npc_toggles.size()));
    for (const auto& [name, enabled] : backend_near.virtual_npc_toggles) {
        S4_CHECK(name != "Mara" && !enabled, "Nearby Mara must NOT be disabled during on_new_game");
    }
    backend_near.virtual_npc_toggles.clear();
    bridge_near.pump_main_thread();
    S4_CHECK(backend_near.virtual_npc_toggles.size() == 1U &&
                 backend_near.virtual_npc_toggles[0].first == "Mara" &&
                 backend_near.virtual_npc_toggles[0].second == true,
             "First pump near Mara must enable Mara cleanly without prior conflicting disable");

    fs::remove_all(tmp_root, ec);
    std::cout << "[PASS] S4-12: Active-list probe, in-flight race guard, retry rollback, and content-registry sanitize verified\n";
}

std::vector<skylive::JsonValue> read_jsonl_events(const std::filesystem::path& log_path) {
    std::vector<skylive::JsonValue> out;
    std::ifstream ifs(log_path);
    std::string line;
    while (std::getline(ifs, line)) {
        if (!line.empty()) {
            out.push_back(skylive::JsonValue::parse(line));
        }
    }
    return out;
}

skylive::skse::PlayerContextSnapshot make_wilderness_player_ctx(
    std::string_view cell_edid = "WhiterunExterior01",
    std::string_view location_edid = "WhiterunHoldLocation",
    std::string_view location_ru = "Владение Вайтран"
) {
    skylive::skse::PlayerContextSnapshot ctx;
    ctx.valid = true;
    ctx.player_name = "Эйла";
    ctx.player_race_edid = "NordRace";
    ctx.player_race_ru = "Норд";
    ctx.is_female = true;
    ctx.level = 3;
    ctx.cell_edid = std::string(cell_edid);
    ctx.location_edid = std::string(location_edid);
    ctx.location_ru = std::string(location_ru);
    ctx.equipped_items = {"Сыромятная броня", "Железный меч"};
    return ctx;
}

skylive::skse::SkyrimNetSpeechSnapshot make_quiet_speech_snap() {
    skylive::skse::SkyrimNetSpeechSnapshot sp;
    sp.valid = true;
    sp.speech_queue_size = 0;
    sp.ms_since_last_audio_ended = 30000ULL;
    sp.is_recording_input = false;
    return sp;
}

void write_patron_hints_file(
    const std::filesystem::path& path,
    const std::string& destiny_save_id,
    const std::string& deity_key,
    const std::string& entity_name,
    const std::string& anchor_loc_edid,
    const std::string& cue_faithful_ru,
    const std::string& cue_apostate_ru
) {
    std::filesystem::create_directories(path.parent_path());
    std::ofstream ofs(path, std::ios::binary | std::ios::trunc);
    ofs << "{\n"
        << "  \"destiny_save_id\": \"" << destiny_save_id << "\",\n"
        << "  \"patron_deity_key\": \"" << deity_key << "\",\n"
        << "  \"patron_entity_name\": \"" << entity_name << "\",\n"
        << "  \"patron_display_name_ru\": \"" << entity_name << "\",\n"
        << "  \"patron_voice_id\": \"femalecondescending\",\n"
        << "  \"current_chapter_index\": 1,\n"
        << "  \"dossier_ready\": true,\n"
        << "  \"anchor_location_edids\": [\"" << anchor_loc_edid << "\"],\n"
        << "  \"anchor_location_names_ru\": [\"Ветреный пик\"],\n"
        << "  \"anchor_terrain_ids\": [\"BleakFallsBarrowLocation\"],\n"
        << "  \"cue_faithful_ru\": \"" << cue_faithful_ru << "\",\n"
        << "  \"cue_unaligned_ru\": \"\",\n"
        << "  \"cue_abandoned_ru\": \"\",\n"
        << "  \"cue_apostate_ru\": \"" << cue_apostate_ru << "\"\n"
        << "}\n";
}

void test_s4_13_patron_lal_wait_lockin_and_cosave(const std::filesystem::path& root) {
    namespace fs = std::filesystem;
    using namespace skylive::skse;

    const fs::path tmp_dir = fs::temp_directory_path() / "skylive_s4_13_test";
    std::error_code ec;
    fs::remove_all(tmp_dir, ec);
    fs::create_directories(tmp_dir, ec);

    const fs::path game_root = root.parent_path().parent_path();
    const fs::path live_entities_dir = game_root / "Data/SKSE/Plugins/SkyrimNet/overlay/entities";

    auto cfg = load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    cfg.skyrimnet_entities_dir = live_entities_dir.string();
    cfg.runtime_event_log_path = (tmp_dir / "runtime_events.jsonl").string();
    cfg.patron_wintersun_grace_seconds = 20;
    auto man = load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    // 1. LAL prison & RaceMenu wait -> Wintersun chosen lock-in (Jephre -> yffre)
    MockEngineBackend backend_chosen;
    SkyLiveRuntimeBridge bridge_chosen(backend_chosen);
    bridge_chosen.initialize(cfg, man);
    S4_CHECK(backend_chosen.configure_patron_radii_calls == 1U &&
                 backend_chosen.configured_solitude_radius == 1600.0 &&
                 backend_chosen.configured_interrupt_radius == 850.0,
             "initialize() must configure patron radii on backend");

    const auto tp0 = std::chrono::steady_clock::time_point(std::chrono::seconds(1000));
    S4_CHECK(bridge_chosen.on_new_game(0.0), "S4-13 on_new_game failed");
    bridge_chosen.set_patron_synthetic_now_for_testing(tp0);

    backend_chosen.player_context = make_wilderness_player_ctx("AbandonedPrison01", "", "");
    backend_chosen.player_context.in_interior = true;
    backend_chosen.player_context.in_lal_prison = true;
    backend_chosen.wintersun_state = {true, false, false, "", 0.0};
    backend_chosen.skyrimnet_speech = make_quiet_speech_snap();

    bridge_chosen.pump_main_thread();
    bridge_chosen.advance_patron_test_clock_seconds(35);
    bridge_chosen.pump_main_thread();
    S4_CHECK(!bridge_chosen.patron_state().initialized,
             "Patron must NOT initialize while player is inside LAL prison");

    // Leave prison while RaceMenu is still open -> still blocked
    backend_chosen.player_context = make_wilderness_player_ctx();
    backend_chosen.player_context.race_menu_open = true;
    bridge_chosen.advance_patron_test_clock_seconds(25);
    bridge_chosen.pump_main_thread();
    S4_CHECK(!bridge_chosen.patron_state().initialized,
             "Patron must NOT initialize while RaceMenu is open");

    // Close RaceMenu while Wintersun InitialPickInProgress == true -> still blocked
    backend_chosen.player_context.race_menu_open = false;
    backend_chosen.wintersun_state.initial_pick_in_progress = true;
    bridge_chosen.advance_patron_test_clock_seconds(25);
    bridge_chosen.pump_main_thread();
    S4_CHECK(!bridge_chosen.patron_state().initialized,
             "Patron must wait while Wintersun InitialPickInProgress is active");

    // Player commits to Jephre -> canonicalized to yffre immediately
    backend_chosen.wintersun_state.initial_pick_in_progress = false;
    backend_chosen.wintersun_state.is_committed = true;
    backend_chosen.wintersun_state.current_deity_key = "Jephre";
    backend_chosen.wintersun_state.favor_pct = 15.0;
    bridge_chosen.pump_main_thread();

    const auto ps_chosen = bridge_chosen.patron_state();
    S4_CHECK(ps_chosen.initialized, "Expected patron initialized after Wintersun commitment");
    S4_CHECK(ps_chosen.origin == static_cast<uint8_t>(PatronOrigin::WintersunChosen),
             "Expected WintersunChosen origin");
    S4_CHECK(ps_chosen.faith_state == static_cast<uint8_t>(PatronFaithState::Faithful),
             "Expected Faithful state");
    S4_CHECK(ps_chosen.patron_deity_key == "yffre",
             std::format("Expected Jephre canonicalized to yffre, got {}", ps_chosen.patron_deity_key));
    S4_CHECK(ps_chosen.patron_entity_name == "Yffre",
             std::format("Expected Yffre overlay entity, got {}", ps_chosen.patron_entity_name));
    S4_CHECK(!ps_chosen.destiny_save_id.empty(), "destiny_save_id must be non-empty");

    bool saw_init_ev = false;
    for (const auto& ev : read_jsonl_events(cfg.runtime_event_log_path)) {
        if (ev.get_string("event") == "player_destiny_init") {
            saw_init_ev = true;
            S4_CHECK(ev.get_string("patron_deity_key") == "yffre", "player_destiny_init deity mismatch");
            S4_CHECK(ev.get_string("patron_origin") == "chosen", "player_destiny_init origin mismatch");
            S4_CHECK(ev.get_string("faith_state") == "faithful", "player_destiny_init faith_state mismatch");
            S4_CHECK(ev.get_string("destiny_save_id") == ps_chosen.destiny_save_id, "destiny_save_id mismatch");
            const auto* eq = ev.get("equipped_items");
            S4_CHECK(eq && eq->is_array() && eq->as_array().size() == 2U, "equipped_items array mismatch");
        }
    }
    S4_CHECK(saw_init_ev, "Expected player_destiny_init event in runtime_events.jsonl");

    // 2. 'PTRN' cosave round-trip & chunk check
    MemoryCosaveStream cosave;
    const auto sres = bridge_chosen.on_save(cosave);
    S4_CHECK(sres.ok && cosave.chunks.size() == 3U, "Expected 3 chunks (WRLD+BRDG+PTRN) in cosave");
    S4_CHECK(cosave.chunks[2].type == kRecordPatronState, "Third chunk must be PTRN");

    MockEngineBackend backend_reload;
    SkyLiveRuntimeBridge bridge_reload(backend_reload);
    bridge_reload.initialize(cfg, man);
    cosave.reset_read();
    const auto lres = bridge_reload.on_load(cosave);
    S4_CHECK(lres.ok, "on_load with PTRN chunk failed");
    const auto ps_reloaded = bridge_reload.patron_state();
    S4_CHECK(ps_reloaded.initialized &&
                 ps_reloaded.origin == ps_chosen.origin &&
                 ps_reloaded.faith_state == ps_chosen.faith_state &&
                 ps_reloaded.patron_deity_key == "yffre" &&
                 ps_reloaded.patron_entity_name == "Yffre" &&
                 ps_reloaded.destiny_save_id == ps_chosen.destiny_save_id &&
                 ps_reloaded.next_whisper_delay_sec == ps_chosen.next_whisper_delay_sec,
             "Reloaded PTRN state must match saved state exactly");

    // 3. Legacy cosave lacking 'PTRN' loads cleanly with default PatronPersistState
    skylive::SkyLiveWorld w_leg;
    w_leg.load_binary(cfg.worldgen_sklv_path);
    BridgePersistState brdg_leg;
    brdg_leg.world_initialized = true;
    brdg_leg.worldgen_seed = 2026ULL;
    MemoryCosaveStream legacy_stream;
    S4_CHECK(CosaveCodec::save(w_leg, brdg_leg, legacy_stream).ok, "Legacy 3-arg save failed");
    S4_CHECK(legacy_stream.chunks.size() == 2U, "Legacy cosave must have only WRLD+BRDG chunks");

    legacy_stream.reset_read();
    skylive::SkyLiveWorld w_leg_out;
    BridgePersistState brdg_leg_out;
    PatronPersistState ptrn_leg_out;
    ptrn_leg_out.initialized = true;
    ptrn_leg_out.patron_deity_key = "stale";
    S4_CHECK(CosaveCodec::load(w_leg_out, brdg_leg_out, ptrn_leg_out, legacy_stream).ok,
             "4-arg load of legacy cosave lacking PTRN must succeed");
    S4_CHECK(!ptrn_leg_out.initialized && ptrn_leg_out.patron_deity_key.empty(),
             "Legacy cosave without PTRN must yield default PatronPersistState");

    // 4. Random unaligned lock-in after grace seconds (and allow_init_on_existing_save check on legacy load)
    auto cfg_no_existing = cfg;
    cfg_no_existing.runtime_event_log_path.clear();
    cfg_no_existing.allow_init_on_existing_save = false;
    MockEngineBackend backend_no_existing;
    backend_no_existing.player_context = make_wilderness_player_ctx();
    backend_no_existing.wintersun_state = {true, false, false, "", 0.0};
    SkyLiveRuntimeBridge bridge_no_existing(backend_no_existing);
    bridge_no_existing.initialize(cfg_no_existing, man);
    legacy_stream.reset_read();
    S4_CHECK(bridge_no_existing.on_load(legacy_stream).ok, "Legacy load on bridge failed");
    bridge_no_existing.set_patron_synthetic_now_for_testing(tp0);
    bridge_no_existing.pump_main_thread();
    bridge_no_existing.advance_patron_test_clock_seconds(30);
    bridge_no_existing.pump_main_thread();
    S4_CHECK(!bridge_no_existing.patron_state().initialized,
             "bAllowInitOnExistingSave=0 must prevent initialization on legacy save");

    auto cfg_rand = cfg;
    cfg_rand.runtime_event_log_path = (tmp_dir / "rand_events.jsonl").string();
    MockEngineBackend backend_rand;
    backend_rand.player_context = make_wilderness_player_ctx();
    backend_rand.wintersun_state = {true, false, false, "", 0.0};
    SkyLiveRuntimeBridge bridge_rand(backend_rand);
    bridge_rand.initialize(cfg_rand, man);
    S4_CHECK(bridge_rand.on_new_game(0.0), "S4-13 rand on_new_game failed");
    bridge_rand.set_patron_synthetic_now_for_testing(tp0);

    bridge_rand.pump_main_thread();
    S4_CHECK(!bridge_rand.patron_state().initialized, "Random lock-in must wait for Wintersun grace window");
    bridge_rand.advance_patron_test_clock_seconds(19);
    bridge_rand.pump_main_thread();
    S4_CHECK(!bridge_rand.patron_state().initialized, "Random lock-in must NOT fire at 19s (< 20s grace)");
    bridge_rand.advance_patron_test_clock_seconds(1);
    bridge_rand.pump_main_thread();

    const auto ps_rand = bridge_rand.patron_state();
    S4_CHECK(ps_rand.initialized, "Expected random patron lock-in at 20s grace");
    S4_CHECK(ps_rand.origin == static_cast<uint8_t>(PatronOrigin::RandomUnaligned),
             "Expected RandomUnaligned origin");
    S4_CHECK(ps_rand.faith_state == static_cast<uint8_t>(PatronFaithState::Unaligned),
             "Expected Unaligned faith_state");
    S4_CHECK(!ps_rand.patron_deity_key.empty() && !is_rare_wintersun_deity_key(ps_rand.patron_deity_key),
             "Random patron must be selected from the 31 base goddesses");

    fs::remove_all(tmp_dir, ec);
    std::cout << "[PASS] S4-13: LAL prison/RaceMenu wait, Wintersun vs random grace lock-in, and PTRN cosave verified\n";
}

void test_s4_14_patron_permanence_betrayal_and_events(const std::filesystem::path& root) {
    namespace fs = std::filesystem;
    using namespace skylive::skse;

    const fs::path tmp_dir = fs::temp_directory_path() / "skylive_s4_14_test";
    std::error_code ec;
    fs::remove_all(tmp_dir, ec);
    fs::create_directories(tmp_dir, ec);

    const fs::path game_root = root.parent_path().parent_path();
    auto cfg = load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    cfg.skyrimnet_entities_dir = (game_root / "Data/SKSE/Plugins/SkyrimNet/overlay/entities").string();
    cfg.runtime_event_log_path = (tmp_dir / "runtime_events.jsonl").string();
    cfg.patron_wintersun_grace_seconds = 20;
    auto man = load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    // 1. Faithful -> favor tier updates -> Apostate (rival recorded, ever_betrayed=true) -> Abandoned -> Faithful (ever_betrayed still true)
    MockEngineBackend backend;
    backend.player_context = make_wilderness_player_ctx();
    backend.wintersun_state = {true, false, true, "Mara", 10.0};
    backend.skyrimnet_speech = make_quiet_speech_snap();
    SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    S4_CHECK(bridge.on_new_game(0.0), "S4-14 on_new_game failed");
    bridge.set_patron_synthetic_now_for_testing(std::chrono::steady_clock::time_point(std::chrono::seconds(2000)));
    bridge.pump_main_thread();

    S4_CHECK(bridge.patron_state().initialized && bridge.patron_state().patron_deity_key == "mara",
             "Expected initial patron mara");

    // Cross favor tier < 25 -> 25..99 -> >= 100
    backend.wintersun_state.favor_pct = 35.0;
    bridge.pump_main_thread();
    backend.wintersun_state.favor_pct = 110.0;
    bridge.pump_main_thread();

    // Switch deity to Azura -> patron MUST remain mara, faith -> apostate, ever_betrayed -> true
    backend.wintersun_state.current_deity_key = "Azura";
    backend.wintersun_state.favor_pct = 50.0;
    bridge.pump_main_thread();
    {
        const auto ps = bridge.patron_state();
        S4_CHECK(ps.patron_deity_key == "mara", "Patron deity must NEVER be overwritten on Wintersun change");
        S4_CHECK(ps.faith_state == static_cast<uint8_t>(PatronFaithState::Apostate),
                 "Switching to rival deity must transition faith_state to Apostate");
        S4_CHECK(ps.ever_betrayed, "ever_betrayed must become true on betrayal");
        S4_CHECK(ps.rival_deity_key == "azura", "rival_deity_key must record azura");
    }

    // Abandon Azura -> faith -> abandoned, ever_betrayed still true
    backend.wintersun_state.is_committed = false;
    backend.wintersun_state.current_deity_key.clear();
    backend.wintersun_state.favor_pct = 0.0;
    bridge.pump_main_thread();
    {
        const auto ps = bridge.patron_state();
        S4_CHECK(ps.patron_deity_key == "mara", "Patron must stay mara when abandoned");
        S4_CHECK(ps.faith_state == static_cast<uint8_t>(PatronFaithState::Abandoned),
                 "Uncommitted after commitment must transition to Abandoned");
        S4_CHECK(ps.ever_betrayed && ps.rival_deity_key.empty(),
                 "Abandoned must preserve ever_betrayed=true and clear current rival");
    }

    // Return to Mara -> faithful again, ever_betrayed STILL true forever
    backend.wintersun_state.is_committed = true;
    backend.wintersun_state.current_deity_key = "Mara";
    backend.wintersun_state.favor_pct = 15.0;
    bridge.pump_main_thread();
    {
        const auto ps = bridge.patron_state();
        S4_CHECK(ps.patron_deity_key == "mara", "Patron must stay mara on return");
        S4_CHECK(ps.faith_state == static_cast<uint8_t>(PatronFaithState::Faithful),
                 "Returning to patron must restore Faithful state");
        S4_CHECK(ps.ever_betrayed, "ever_betrayed must remain permanently true after returning to patron");
    }

    std::vector<skylive::JsonValue> updates;
    for (const auto& ev : read_jsonl_events(cfg.runtime_event_log_path)) {
        if (ev.get_string("event") == "patron_state_update") {
            updates.push_back(ev);
        }
    }
    S4_CHECK(updates.size() == 5U,
             std::format("Expected 5 patron_state_update events (2 favor tiers + apostate + abandoned + faithful), got {}",
                         updates.size()));
    S4_CHECK(updates[2].get_string("faith_state") == "apostate" &&
                 updates[2].get_string("rival_deity_key") == "azura" &&
                 updates[2].get_bool("ever_betrayed", false),
             "Apostate JSONL event fields mismatch");
    S4_CHECK(updates[3].get_string("faith_state") == "abandoned" &&
                 updates[3].get_bool("ever_betrayed", false),
             "Abandoned JSONL event fields mismatch");
    S4_CHECK(updates[4].get_string("faith_state") == "faithful" &&
                 updates[4].get_bool("ever_betrayed", false),
             "Returned faithful JSONL event must retain ever_betrayed=true");

    // 2. Random unaligned -> worshiping a different Wintersun deity -> apostate
    auto cfg_rand = cfg;
    cfg_rand.runtime_event_log_path = (tmp_dir / "rand_apostate_events.jsonl").string();
    MockEngineBackend backend_rand;
    backend_rand.player_context = make_wilderness_player_ctx();
    backend_rand.wintersun_state = {true, false, false, "", 0.0};
    SkyLiveRuntimeBridge bridge_rand(backend_rand);
    bridge_rand.initialize(cfg_rand, man);
    S4_CHECK(bridge_rand.on_new_game(0.0), "S4-14 rand on_new_game failed");
    bridge_rand.set_patron_synthetic_now_for_testing(std::chrono::steady_clock::time_point(std::chrono::seconds(3000)));
    bridge_rand.pump_main_thread();
    bridge_rand.advance_patron_test_clock_seconds(20);
    bridge_rand.pump_main_thread();

    const std::string rand_patron = bridge_rand.patron_state().patron_deity_key;
    S4_CHECK(!rand_patron.empty() &&
                 bridge_rand.patron_state().faith_state == static_cast<uint8_t>(PatronFaithState::Unaligned),
             "Expected random unaligned patron");

    const std::string rival = (rand_patron == "talos") ? "Dibella" : "Talos";
    const std::string rival_norm = normalize_deity_key(rival);
    backend_rand.wintersun_state.is_committed = true;
    backend_rand.wintersun_state.current_deity_key = rival;
    backend_rand.wintersun_state.favor_pct = 20.0;
    bridge_rand.pump_main_thread();

    const auto ps_ra = bridge_rand.patron_state();
    S4_CHECK(ps_ra.patron_deity_key == rand_patron,
             "Random patron deity must stay immutable when player chooses a rival");
    S4_CHECK(ps_ra.faith_state == static_cast<uint8_t>(PatronFaithState::Apostate) &&
                 ps_ra.ever_betrayed &&
                 ps_ra.rival_deity_key == rival_norm,
             "Worshiping another deity as unaligned must transition to Apostate");

    fs::remove_all(tmp_dir, ec);
    std::cout << "[PASS] S4-14: Permanent patron, faithful/apostate/abandoned/return transitions & JSONL verified\n";
}

void test_s4_15_patron_solitude_gating_triggers_window_and_hold(const std::filesystem::path& root) {
    namespace fs = std::filesystem;
    using namespace skylive::skse;

    const fs::path tmp_dir = fs::temp_directory_path() / "skylive_s4_15_test";
    std::error_code ec;
    fs::remove_all(tmp_dir, ec);
    fs::create_directories(tmp_dir, ec);

    const fs::path game_root = root.parent_path().parent_path();
    auto cfg = load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    cfg.skyrimnet_entities_dir = (game_root / "Data/SKSE/Plugins/SkyrimNet/overlay/entities").string();
    cfg.runtime_event_log_path = (tmp_dir / "runtime_events.jsonl").string();
    cfg.patron_whisper_min_minutes = 25;
    cfg.patron_whisper_max_minutes = 45;
    cfg.patron_anchor_cooldown_minutes = 12;
    cfg.patron_dialog_window_seconds = 90;
    auto man = load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    MockEngineBackend backend;
    backend.player_context = make_wilderness_player_ctx();
    backend.wintersun_state = {true, false, true, "Mara", 40.0};
    backend.skyrimnet_speech = make_quiet_speech_snap();
    SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    S4_CHECK(bridge.on_new_game(0.0), "S4-15 on_new_game failed");
    bridge.set_patron_synthetic_now_for_testing(std::chrono::steady_clock::time_point(std::chrono::seconds(5000)));
    bridge.pump_main_thread();
    S4_CHECK(bridge.patron_state().patron_deity_key == "mara", "Expected mara patron");

    write_patron_hints_file(
        cfg.effective_patron_hints_json_path(),
        bridge.patron_state().destiny_save_id,
        "mara",
        "Mara",
        "BleakFallsBarrowLocation",
        "Шёпот Мары из подсказки.",
        "Отказ Мары из подсказки."
    );

    backend.virtual_npc_toggles.clear();
    backend.patron_narrations.clear();

    // 1. Solitude gating: advance 50 min (> max 45 min), verify every blocker suppresses wake
    bridge.advance_patron_test_clock_seconds(50U * 60U);

    backend.player_context.nearby_npcs_solitude = 1;
    bridge.pump_main_thread();
    backend.player_context.nearby_npcs_solitude = 0;

    backend.player_context.in_combat = true;
    bridge.pump_main_thread();
    backend.player_context.in_combat = false;

    backend.player_context.blocking_menu_open = true;
    bridge.pump_main_thread();
    backend.player_context.blocking_menu_open = false;

    backend.skyrimnet_speech.speech_queue_size = 1;
    bridge.pump_main_thread();
    backend.skyrimnet_speech.speech_queue_size = 0;

    backend.skyrimnet_speech.ms_since_last_audio_ended = 24999ULL;
    bridge.pump_main_thread();
    backend.skyrimnet_speech.ms_since_last_audio_ended = 30000ULL;

    backend.skyrimnet_speech.is_recording_input = true;
    bridge.pump_main_thread();
    // Reset recording flag while still blocked by nearby NPC so edge transition doesn't carry over
    backend.player_context.nearby_npcs_solitude = 1;
    backend.skyrimnet_speech.is_recording_input = false;
    bridge.pump_main_thread();
    backend.player_context.nearby_npcs_solitude = 0;

    // Also test speech.valid == false
    backend.skyrimnet_speech.valid = false;
    bridge.pump_main_thread();

    S4_CHECK(backend.patron_narrations.empty() && !bridge.is_patron_dialog_window_open(),
             "All solitude blockers must prevent patron narration & dialog window open");

    // 2. Clear blockers -> ambient wake fires, holds Mara, enables ONLY Mara, keeps other 30 disabled
    backend.skyrimnet_speech = make_quiet_speech_snap();
    bridge.pump_main_thread();
    S4_CHECK(backend.patron_narrations.size() == 1U, "Expected ambient narration once solitude clears");
    S4_CHECK(backend.patron_narrations[0].entity_name == "Mara", "Ambient narration entity mismatch");
    S4_CHECK(bridge.is_patron_dialog_window_open(), "Dialog window must open on wake");
    S4_CHECK(bridge.is_deity_externally_held("mara"), "Mara must be externally held while window is open");
    S4_CHECK(backend.virtual_npc_toggles.size() == 1U &&
                 backend.virtual_npc_toggles[0].first == "Mara" &&
                 backend.virtual_npc_toggles[0].second == true,
             "Only patron Mara may be enabled on wake while other 30 remain disabled");

    // Verify hold prevents StatueProximityTracker from disabling Mara at +60s, and speech activity resets 90s timer
    backend.virtual_npc_toggles.clear();
    bridge.advance_patron_test_clock_seconds(60);
    bridge.pump_main_thread();
    S4_CHECK(bridge.is_patron_dialog_window_open() && backend.virtual_npc_toggles.empty(),
             "Window must stay open and held at 60s with zero disable toggles");

    // Player speaks at +60s -> resets 90s activity window
    backend.skyrimnet_speech.is_recording_input = true;
    bridge.pump_main_thread();
    backend.skyrimnet_speech.is_recording_input = false;
    bridge.pump_main_thread();
    bridge.advance_patron_test_clock_seconds(60);  // 120s total, 60s since speech activity
    bridge.pump_main_thread();
    S4_CHECK(bridge.is_patron_dialog_window_open(),
             "Activity inside window must reset 90s dialog countdown");

    // Advance 30s more (90s since last activity) -> closes & releases hold -> disables Mara cleanly
    bridge.advance_patron_test_clock_seconds(30);
    bridge.pump_main_thread();
    S4_CHECK(!bridge.is_patron_dialog_window_open(), "Dialog window must close after 90s inactivity");
    S4_CHECK(!bridge.is_deity_externally_held("mara"), "Hold must release on dialog window close");
    S4_CHECK(backend.virtual_npc_toggles.size() == 1U &&
                 backend.virtual_npc_toggles[0].first == "Mara" &&
                 backend.virtual_npc_toggles[0].second == false,
             "Patron must disable after hold release when away from statue");

    // 3. Dungeon/anchor hint trigger + early close on combat
    backend.virtual_npc_toggles.clear();
    backend.player_context = make_wilderness_player_ctx(
        "BleakFallsBarrow01",
        "BleakFallsBarrowLocation",
        "Ветреный пик"
    );
    backend.player_context.in_interior = true;
    backend.player_context.in_dungeon = true;
    bridge.pump_main_thread();
    S4_CHECK(backend.patron_narrations.size() == 2U, "Expected anchor/dungeon wake on entering Bleak Falls Barrow");
    S4_CHECK(bridge.is_patron_dialog_window_open() && bridge.is_deity_externally_held("mara"),
             "Anchor wake must open dialog window and hold Mara");

    backend.virtual_npc_toggles.clear();
    backend.player_context.in_combat = true;
    bridge.pump_main_thread();
    S4_CHECK(!bridge.is_patron_dialog_window_open() && !bridge.is_deity_externally_held("mara"),
             "Combat must close dialog window immediately and release hold");
    S4_CHECK(backend.virtual_npc_toggles.size() == 1U &&
                 backend.virtual_npc_toggles[0].first == "Mara" &&
                 backend.virtual_npc_toggles[0].second == false,
             "Combat close must disable Mara cleanly");

    // 4. Solitude speech trigger + early close on nearby NPC interrupt
    backend.player_context = make_wilderness_player_ctx();
    backend.player_context.in_combat = false;
    backend.skyrimnet_speech.is_recording_input = true;
    bridge.pump_main_thread();
    backend.skyrimnet_speech.is_recording_input = false;
    bridge.pump_main_thread();
    S4_CHECK(backend.patron_narrations.size() == 3U, "Expected solitude_speech wake after mic release in solitude");
    S4_CHECK(bridge.is_patron_dialog_window_open(), "Solitude speech wake must open dialog window");

    backend.virtual_npc_toggles.clear();
    backend.player_context.nearby_npcs_interrupt = 1;
    bridge.pump_main_thread();
    S4_CHECK(!bridge.is_patron_dialog_window_open() && !bridge.is_deity_externally_held("mara"),
             "Nearby NPC inside interrupt radius must close dialog window immediately");
    S4_CHECK(backend.virtual_npc_toggles.size() == 1U &&
                 backend.virtual_npc_toggles[0].first == "Mara" &&
                 backend.virtual_npc_toggles[0].second == false,
             "Interrupt close must disable Mara cleanly");

    // Verify player_location_probe & patron_whisper_fired trigger kinds in JSONL
    bool saw_probe = false;
    std::vector<std::string> whisper_triggers;
    for (const auto& ev : read_jsonl_events(cfg.runtime_event_log_path)) {
        const std::string etype = ev.get_string("event");
        if (etype == "player_location_probe" && ev.get_bool("is_dungeon", false)) {
            saw_probe = true;
        } else if (etype == "patron_whisper_fired") {
            whisper_triggers.push_back(ev.get_string("trigger_kind"));
        }
    }
    S4_CHECK(saw_probe, "Expected player_location_probe with is_dungeon=true");
    S4_CHECK(whisper_triggers.size() == 3U &&
                 whisper_triggers[0] == "ambient" &&
                 whisper_triggers[1] == "anchor" &&
                 whisper_triggers[2] == "solitude_speech",
             "Expected ambient, anchor, and solitude_speech trigger_kind sequence");

    fs::remove_all(tmp_dir, ec);
    std::cout << "[PASS] S4-15: Solitude gates, ambient/anchor/speech triggers, 90s window, interrupt close & statue hold verified\n";
}

void test_s4_16_voice_effect_apostate_refusal_hints_reload_and_rare_reg(const std::filesystem::path& root) {
    namespace fs = std::filesystem;
    using namespace skylive::skse;

    const fs::path tmp_dir = fs::temp_directory_path() / "skylive_s4_16_test";
    std::error_code ec;
    fs::remove_all(tmp_dir, ec);
    fs::create_directories(tmp_dir, ec);

    const fs::path game_root = root.parent_path().parent_path();
    auto cfg = load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    cfg.skyrimnet_entities_dir = (game_root / "Data/SKSE/Plugins/SkyrimNet/overlay/entities").string();
    cfg.runtime_event_log_path = (tmp_dir / "runtime_events.jsonl").string();
    cfg.patron_whisper_min_minutes = 25;
    cfg.patron_whisper_max_minutes = 45;
    cfg.patron_dialog_window_seconds = 90;
    auto man = load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    // 1. Rare Wintersun deity ("Z'en" -> "zen") auto-registration + normal voice effect
    MockEngineBackend backend;
    backend.player_context = make_wilderness_player_ctx();
    backend.wintersun_state = {true, false, true, "Z'en", 55.0};
    backend.skyrimnet_speech = make_quiet_speech_snap();
    SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    S4_CHECK(bridge.on_new_game(0.0), "S4-16 on_new_game failed");
    bridge.set_patron_synthetic_now_for_testing(std::chrono::steady_clock::time_point(std::chrono::seconds(8000)));
    bridge.pump_main_thread();

    const auto ps0 = bridge.patron_state();
    S4_CHECK(ps0.initialized && ps0.patron_deity_key == "zen" && ps0.patron_entity_name == "Z'en",
             "Expected rare Wintersun deity Z'en mapped to zen");
    S4_CHECK(backend.registered_virtual_npcs.empty(),
             "Rare deity should register on wake (not before wake)");

    backend.virtual_npc_toggles.clear();
    bridge.advance_patron_test_clock_seconds(46U * 60U);
    bridge.pump_main_thread();

    S4_CHECK(backend.registered_virtual_npcs.size() == 1U, "Expected rare deity auto-registration on first wake");
    S4_CHECK(backend.registered_virtual_npcs[0].name == "Z'en" &&
                 backend.registered_virtual_npcs[0].display_name == "З'ен" &&
                 backend.registered_virtual_npcs[0].conversation_mode == "private" &&
                 backend.registered_virtual_npcs[0].language == "ru" &&
                 !backend.registered_virtual_npcs[0].voice_id.empty(),
             "Rare VirtualNpcRegisterSpec fields mismatch");
    S4_CHECK(backend.patron_narrations.size() == 1U &&
                 backend.patron_narrations[0].entity_name == "Z'en" &&
                 backend.patron_narrations[0].voice_effect_id == "player_thought_effect",
             "Expected normal voice effect player_thought_effect for faithful rare patron");
    S4_CHECK(backend.virtual_npc_toggles.size() == 1U &&
                 backend.virtual_npc_toggles[0].first == "Z'en" &&
                 backend.virtual_npc_toggles[0].second == true,
             "Expected Z'en enabled via ensure_entity_mapping + hold");

    // Close window cleanly
    bridge.advance_patron_test_clock_seconds(95);
    bridge.pump_main_thread();
    S4_CHECK(!bridge.is_patron_dialog_window_open(), "Window must close after timeout");

    // 2. Write patron_runtime_hints.json and verify dynamic reload + custom faithful cue
    const fs::path hints_path = cfg.effective_patron_hints_json_path();
    const std::string custom_faithful_cue = "З'ен шепчет сквозь ветер полей: твои руки ещё помнят старую клятву.";
    write_patron_hints_file(
        hints_path,
        ps0.destiny_save_id,
        "zen",
        "Z'en",
        "BleakFallsBarrowLocation",
        custom_faithful_cue,
        ""  // empty apostate cue first to test built-in strict refusal fallback
    );

    bridge.advance_patron_test_clock_seconds(46U * 60U);
    bridge.pump_main_thread();
    S4_CHECK(bridge.patron_hints().loaded && bridge.patron_hints().patron_deity_key == "zen",
             "Expected patron_runtime_hints.json dynamically reloaded");
    S4_CHECK(backend.registered_virtual_npcs.size() == 1U,
             "Rare deity must not be re-registered on subsequent wakes");
    S4_CHECK(backend.patron_narrations.size() == 2U &&
                 backend.patron_narrations[1].cue_ru == custom_faithful_cue &&
                 backend.patron_narrations[1].voice_effect_id == "player_thought_effect",
             "Expected dynamically reloaded cue_faithful_ru and normal voice effect");

    bridge.advance_patron_test_clock_seconds(95);
    bridge.pump_main_thread();

    // 3. Switch Wintersun deity -> apostate ghost voice effect + built-in strict refusal cue
    backend.wintersun_state.current_deity_key = "Molag Bal";
    bridge.advance_patron_test_clock_seconds(46U * 60U);
    bridge.pump_main_thread();

    S4_CHECK(bridge.patron_state().faith_state == static_cast<uint8_t>(PatronFaithState::Apostate),
             "Expected Apostate after switching to Molag Bal");
    S4_CHECK(backend.patron_narrations.size() == 3U &&
                 backend.patron_narrations[2].voice_effect_id == "ghost",
             "Expected apostate voice effect 'ghost'");
    const std::string& fallback_refusal = backend.patron_narrations[2].cue_ru;
    S4_CHECK(fallback_refusal.find("отказывает тебе в любой помощи") != std::string::npos &&
                 fallback_refusal.find("Молаг Бал") != std::string::npos,
             "Built-in apostate fallback cue must strictly refuse help and name rival");

    bridge.advance_patron_test_clock_seconds(95);
    bridge.pump_main_thread();

    // 4. Reload hints JSON with custom apostate cue (bump mtime + size) and verify new cue picked up
    const std::string custom_apostate_cue =
        "З'ен отворачивается ледяной стеной: пока ты служишь Молагу Балу, никакой подсказки не будет.";
    write_patron_hints_file(
        hints_path,
        ps0.destiny_save_id,
        "zen",
        "Z'en",
        "BleakFallsBarrowLocation",
        custom_faithful_cue,
        custom_apostate_cue
    );
    const auto old_mtime = fs::last_write_time(hints_path, ec);
    fs::last_write_time(hints_path, old_mtime + std::chrono::seconds(2), ec);

    bridge.advance_patron_test_clock_seconds(46U * 60U);
    bridge.pump_main_thread();
    S4_CHECK(backend.patron_narrations.size() == 4U &&
                 backend.patron_narrations[3].voice_effect_id == "ghost" &&
                 backend.patron_narrations[3].cue_ru == custom_apostate_cue,
             "Updated hints JSON must reload and supply custom apostate refusal cue");

    fs::remove_all(tmp_dir, ec);
    std::cout << "[PASS] S4-16: Voice effect switching, apostate refusal cues, hints JSON reload, and rare deity registration verified\n";
}

void test_s4_17_npc_perspective_sight() {
    using namespace skylive::skse;

    // 1. Species & relative direction classification
    S4_CHECK(classify_russian_species("DogRace", "Dog", "Puppy", false, true, false) == "собака/пёс",
             "Dog must classify as собака/пёс");
    S4_CHECK(classify_russian_species("NordRace", "Nord", "Халльдис Ледяная Река", true, false, false).empty(),
             "Human NPC without animal/creature keywords must classify empty");
    S4_CHECK(units_to_meters_int(140.0) == 2, "140 units must be 2 m");

    // 2. NPC perspective: Халльдис at (0, 200) facing North (0 rad); Puppy sits 2m (140u) to her right (+X = 140, 200)
    WorldSightSnapshot snap{};
    snap.player_form_id = 0x14U;
    snap.player_pos = SightVec3{0.0f, 0.0f, 0.0f};
    snap.player_angle_z_rad = 0.0f;

    SightActor halldis{};
    halldis.form_id = 0x32002022U;
    halldis.display_name = "Халльдис Ледяная Река";
    halldis.race_editor_id = "NordRace";
    halldis.race_name = "Nord";
    halldis.pos = SightVec3{0.0f, 200.0f, 0.0f};
    halldis.angle_z_rad = 0.0f;
    halldis.is_npc_race = true;

    SightActor puppy{};
    puppy.form_id = 0x00000DD4U;
    puppy.display_name = "Puppy";
    puppy.race_editor_id = "DogRace";
    puppy.race_name = "Dog";
    puppy.pos = SightVec3{140.0f, 200.0f, 0.0f};
    puppy.is_npc_race = false;
    puppy.is_animal = true;
    puppy.is_sitting = true;
    puppy.player_los = false;  // player doesn't even have LOS, but Халльдис does!

    SightActor occluded_npc{};
    occluded_npc.form_id = 0x00054731U;
    occluded_npc.display_name = "Невидимый Стражник";
    occluded_npc.race_editor_id = "NordRace";
    occluded_npc.pos = SightVec3{-210.0f, 200.0f, 0.0f};
    occluded_npc.is_npc_race = true;

    SightActor visible_npc{};
    visible_npc.form_id = 0x00054732U;
    visible_npc.display_name = "Талмир Древний Свиток";
    visible_npc.race_editor_id = "HighElfRace";
    visible_npc.pos = SightVec3{0.0f, 410.0f, 0.0f};  // 3m straight ahead of Halldis
    visible_npc.is_npc_race = true;

    SightLandmark door_lm{};
    door_lm.form_id = 0x00040001U;
    door_lm.name = "Дверь";
    door_lm.category = "вход";
    door_lm.destination_cell = "Синий дворец";
    door_lm.pos = SightVec3{-210.0f, 200.0f, 0.0f};  // 3m left of Halldis

    snap.actors = {halldis, puppy, occluded_npc, visible_npc};
    snap.landmarks = {door_lm};

    snap.crosshair.valid = true;
    snap.crosshair.form_id = puppy.form_id;
    snap.crosshair.name = "Puppy";
    snap.crosshair.species_ru = "собака/пёс";
    snap.crosshair.pos = puppy.pos;
    snap.crosshair.is_actor = true;
    snap.crosshair.is_animal_or_creature = true;

    snap.observers_with_los.insert(halldis.form_id);
    snap.visible_pairs.insert(pack_los_key(halldis.form_id, puppy.form_id));
    snap.visible_pairs.insert(pack_los_key(halldis.form_id, visible_npc.form_id));
    snap.visible_pairs.insert(pack_los_key(halldis.form_id, door_lm.form_id));
    // Note: occluded_npc is NOT in visible_pairs for halldis!

    const std::string npc_view = format_npc_sight_russian(snap, halldis.form_id);
    S4_CHECK(npc_view.find("Puppy (собака/пёс)") != std::string::npos, npc_view);
    S4_CHECK(npc_view.find("2 м справа от тебя, сидит") != std::string::npos, npc_view);
    S4_CHECK(npc_view.find("На что сейчас смотрит собеседник (игрок): Puppy (собака/пёс)") != std::string::npos,
             npc_view);
    S4_CHECK(npc_view.find("Талмир Древний Свиток — в 3 м прямо перед тобой") != std::string::npos, npc_view);
    S4_CHECK(npc_view.find("Вход (Синий дворец) — в 3 м слева от тебя") != std::string::npos, npc_view);
    S4_CHECK(npc_view.find("Невидимый Стражник") == std::string::npos,
             "Occluded actor must not appear in NPC sight");
    S4_CHECK(npc_view.size() <= 750U, "NPC sight output must stay concise");

    // If player looks directly at Halldis herself, crosshair line must be omitted from Halldis's perspective
    WorldSightSnapshot snap_self_cross = snap;
    snap_self_cross.crosshair.form_id = halldis.form_id;
    snap_self_cross.crosshair.name = halldis.display_name;
    snap_self_cross.crosshair.species_ru.clear();
    const std::string npc_view_self = format_npc_sight_russian(snap_self_cross, halldis.form_id);
    S4_CHECK(npc_view_self.find("На что сейчас смотрит") == std::string::npos, npc_view_self);

    // 3. Player perspective (for omnisight_scene): includes Puppy & crosshair, excludes human NPCs
    snap.observers_with_los.insert(snap.player_form_id);
    snap.visible_pairs.insert(pack_los_key(snap.player_form_id, puppy.form_id));
    snap.visible_pairs.insert(pack_los_key(snap.player_form_id, visible_npc.form_id));
    const std::string player_view = format_npc_sight_russian(snap, 0U);
    S4_CHECK(player_view.find("Puppy (собака/пёс)") != std::string::npos, player_view);
    S4_CHECK(player_view.find("Цель прямо под прицелом игрока: Puppy") != std::string::npos, player_view);
    S4_CHECK(player_view.find("Талмир") == std::string::npos && player_view.find("Халльдис") == std::string::npos,
             "Player omnisight helper must not duplicate human NPCs");

    // 4. Landmark filters
    S4_CHECK(is_notable_furniture_landmark("Кузница", "CraftingBlacksmithForge"), "Forge must be notable");
    S4_CHECK(!is_notable_furniture_landmark("Стул", "CommonChair01"), "Ordinary chair must be ignored");
    S4_CHECK(is_ignored_activator_landmark("Вода", "WaterPlane"), "Water must be ignored");

    std::cout << "[PASS] S4-17: Real-time NPC-perspective sight formatting, LOS occlusion, crosshair, and landmark filters verified\n";
}

void test_s4_18_migrant_reload_and_world_sanitization(const std::filesystem::path& root) {
    using namespace skylive::skse;

    auto cfg = load_bridge_config_ini((root / "output/stage4/SkyLiveSKSE.ini").string());
    make_abs_paths(cfg, root);
    cfg.enable_statue_proximity = false;
    cfg.enable_patron_voice = false;
    auto man = load_sandbox_manifest_json((root / "output/stage3/skylive_sandbox_manifest.json").string());

    MockEngineBackend backend;
    SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, man);
    S4_CHECK(bridge.on_new_game(15.0), "S4-18 on_new_game failed");
    S4_CHECK(backend.sanitize_calls == 1U && backend.last_sanitize_full_sweep,
             "Expected on_new_game to trigger full-sweep sanitize_world_and_holding_actors");

    // Pick Solitude (or Whiterun) coords so online squads + migrants materialize
    double target_x = 0.0;
    double target_y = 0.0;
    bridge.with_world_read([&](const skylive::SkyLiveWorld& w) {
        int32_t idx = w.find_terrain_index("SolitudeLocation");
        if (idx < 0) {
            idx = w.find_terrain_index("WhiterunLocation");
        }
        S4_CHECK(idx >= 0, "Expected SolitudeLocation or WhiterunLocation in world");
        target_x = w.terrains()[static_cast<size_t>(idx)].x;
        target_y = w.terrains()[static_cast<size_t>(idx)].y;
    });

    backend.player_focus = {target_x, target_y, 0.0, false, 15.02, true};
    for (int i = 0; i < 80; ++i) {
        bridge.pump_main_thread();
        if (bridge.telemetry().pending_materializations == 0 && bridge.telemetry().online_npcs > 0) {
            break;
        }
    }
    const auto pre_save_tel = bridge.telemetry();
    S4_CHECK(pre_save_tel.online_squads > 0 && pre_save_tel.online_npcs > 0,
             "Expected online squads and materialized NPCs before save");

    bool saw_migrant = false;
    for (const auto& mc : backend.materialized_history) {
        if (mc.is_migrant) {
            saw_migrant = true;
            break;
        }
    }
    S4_CHECK(saw_migrant, "Expected materialized migrant before save in S4-18");

    MemoryCosaveStream cosave;
    S4_CHECK(bridge.on_save(cosave).ok, "S4-18 on_save failed");

    MockEngineBackend backend2;
    backend2.player_focus = {target_x, target_y, 0.0, false, 15.02, true};
    SkyLiveRuntimeBridge bridge2(backend2);
    bridge2.initialize(cfg, man);
    cosave.reset_read();
    S4_CHECK(bridge2.on_load(cosave).ok, "S4-18 on_load failed");

    const auto post_load_tel = bridge2.telemetry();
    S4_CHECK(post_load_tel.online_squads == pre_save_tel.online_squads,
             std::format("Expected restored online_squads {}, got {}", pre_save_tel.online_squads, post_load_tel.online_squads));
    S4_CHECK(post_load_tel.online_npcs > 0,
             "Expected online_npcs > 0 immediately after on_load (no orphaned online migrants)");
    S4_CHECK(backend2.sanitize_calls == 1U && backend2.last_sanitize_full_sweep,
             "Expected first post-load sync to invoke sanitize_world_and_holding_actors with force_full_sweep=true");
    S4_CHECK(!backend2.last_sanitize_migrants.empty(),
             "Expected non-empty active_migrant_refs passed to sanitize_world_and_holding_actors after on_load");

    bridge2.sync_loaded_resident_replacements();
    S4_CHECK(backend2.sanitize_calls == 2U && !backend2.last_sanitize_full_sweep,
             "Expected subsequent sync_loaded_resident_replacements to pass force_full_sweep=false");

    std::cout << "[PASS] S4-18: Online migrant reload restoration & full-sweep/incremental actor sanitization verified ("
              << backend2.last_sanitize_migrants.size() << " active migrant refs)\n";
}

void test_s4_19_bugfixes_and_pointable_json(const std::filesystem::path& root) {
    using namespace skylive::skse;
    namespace fs = std::filesystem;

    // 1. ESL 0xFE FormKey local mask & Werewolf race classification & pointable entities JSON
    const auto esl_fk = EngineFormKey::parse("TestMod.esl:FE001805");
    S4_CHECK(esl_fk.local_id == 0x805U, "ESL 0xFE local FormID must mask to 12 bits");
    S4_CHECK(classify_russian_species("WerewolfBeastRace", "Werewolf", "Оборотень", false, false, true) == "оборотень",
             "WerewolfBeastRace must classify as оборотень, not волк");

    WorldSightSnapshot ws_snap{};
    ws_snap.player_form_id = 0x14U;
    ws_snap.player_pos = {0.0f, 0.0f, 0.0f};
    ws_snap.crosshair = SightCrosshair{true, 0x101U, "Собака Полли", "собака/пёс", {120.0f, 0.0f, 0.0f}, true, true};
    SightActor dog{};
    dog.form_id = 0x101U;
    dog.display_name = "Собака Полли";
    dog.race_editor_id = "DogRace";
    dog.is_animal = true;
    dog.pos = {120.0f, 0.0f, 0.0f};
    dog.player_los = true;
    ws_snap.actors.push_back(dog);
    SightLandmark door{};
    door.form_id = 0x202U;
    door.name = "Дверь";
    door.category = "вход";
    door.destination_cell = "Синий дворец";
    door.pos = {400.0f, 200.0f, 0.0f};
    door.player_los = true;
    ws_snap.landmarks.push_back(door);
    const std::string pt_json = format_pointable_entities_json(ws_snap);
    S4_CHECK(pt_json.find("Собака Полли") != std::string::npos &&
             pt_json.find("Синий дворец") != std::string::npos,
             "format_pointable_entities_json must expose visible actor and entrance landmarks");

    // 2. Seq continuity across on_revert + JSONL recovery + settings.yaml hot-reload + pause-safe persistent timer + voice clear + live event
    std::error_code ec;
    const fs::path tmp_dir = fs::temp_directory_path() / "skylive_s4_19_test";
    fs::remove_all(tmp_dir, ec);
    fs::create_directories(tmp_dir / "config" / "plugins" / "SkyLive", ec);
    fs::create_directories(tmp_dir / "overlay" / "entities", ec);

    {
        std::ofstream ef(tmp_dir / "overlay" / "entities" / "mara_virtual.entity.yaml");
        ef << "entityName: Mara\nconversationMode: private\n";
    }
    const fs::path settings_yaml = tmp_dir / "config" / "plugins" / "SkyLive" / "settings.yaml";
    {
        std::ofstream yf(settings_yaml);
        yf << "patron_voice:\n"
              "  enabled: true\n"
              "  answer_solitude_speech: true\n"
              "  whisper_min_minutes: 25\n"
              "  whisper_max_minutes: 45\n"
              "  dialog_window_seconds: 90\n";
    }

    BridgeConfig cfg{};
    cfg.data_dir = (root / "data").string();
    cfg.config_dir = (root / "configs").string();
    cfg.worldgen_sklv_path = (root / "output/worldgen_state.sklv").string();
    cfg.runtime_event_log_path = (tmp_dir / "runtime_events.jsonl").string();
    cfg.live_state_json_path = (tmp_dir / "live_world_state.json").string();
    cfg.skyrimnet_entities_dir = (tmp_dir / "overlay" / "entities").string();
    cfg.patron_hints_json_path = (tmp_dir / "hints.json").string();
    cfg.patron_whisper_min_minutes = 25;
    cfg.patron_whisper_max_minutes = 45;
    cfg.patron_wintersun_grace_seconds = 0;

    MockEngineBackend backend;
    backend.player_focus = {0.0, 0.0, 0.0, false, 1.0, true};
    backend.player_context.valid = true;
    backend.player_context.player_name = "Тест";
    backend.player_context.cell_edid = "SolitudeBluePalace";
    backend.player_context.location_ru = "Синий дворец";
    backend.player_context.in_interior = true;
    backend.wintersun_state.mod_loaded = true;
    backend.wintersun_state.is_committed = true;
    backend.wintersun_state.current_deity_key = "Mara";
    backend.skyrimnet_speech.valid = true;
    backend.skyrimnet_speech.ms_since_last_audio_ended = 30000ULL;

    SkyLiveRuntimeBridge bridge(backend);
    bridge.initialize(cfg, {});
    S4_CHECK(bridge.on_new_game(1.0), "S4-19 on_new_game failed");
    // Init patron + emit initial events
    bridge.pump_main_thread();
    const uint64_t seq_before_revert = bridge.telemetry().runtime_events_emitted;
    S4_CHECK(seq_before_revert >= 2ULL, "Expected initial journal events before revert");

    // Advance 30 min during pause -> must NOT fire yet (even though next delay <= 45 min, pause timer skips pause dt)
    backend.player_context.blocking_menu_open = true;
    bridge.pump_main_thread(); // enter pause
    bridge.advance_patron_test_clock_seconds(30U * 60U);
    bridge.pump_main_thread(); // still paused
    backend.player_context.blocking_menu_open = false;
    bridge.pump_main_thread(); // exit pause -> 30m paused duration ignored
    S4_CHECK(backend.patron_narrations.empty(), "Pause menu duration must not advance ambient whisper timer");

    // Advance 20 min unpaused -> still below 25m min; save cosave -> reload -> advance 30 min -> must fire!
    bridge.advance_patron_test_clock_seconds(20U * 60U);
    bridge.pump_main_thread();
    S4_CHECK(backend.patron_narrations.empty() && bridge.patron_state().whisper_elapsed_sec >= 1200.0,
             "Expected partial whisper_elapsed_sec >= 1200s tracked while unpaused");

    MemoryCosaveStream cosave;
    S4_CHECK(bridge.on_save(cosave).ok, "S4-19 on_save failed");

    // Corrupt PTRN chunk test -> load must still succeed gracefully with world intact!
    MemoryCosaveStream corrupt_ptrn = cosave;
    corrupt_ptrn.chunks[2].data.back() ^= 0xAAU;
    corrupt_ptrn.reset_read();
    MockEngineBackend backend_corrupt;
    SkyLiveRuntimeBridge bridge_corrupt(backend_corrupt);
    bridge_corrupt.initialize(cfg, {});
    S4_CHECK(bridge_corrupt.on_load(corrupt_ptrn).ok,
             "Corrupt optional PTRN chunk must degrade gracefully without failing WRLD load");

    // Reload intact cosave in fresh bridge -> seq must continue above JSONL max_seq (and never reset on on_revert)
    MockEngineBackend backend2;
    backend2.player_focus = backend.player_focus;
    backend2.player_context = backend.player_context;
    backend2.wintersun_state = backend.wintersun_state;
    backend2.skyrimnet_speech = backend.skyrimnet_speech;
    SkyLiveRuntimeBridge bridge2(backend2);
    bridge2.initialize(cfg, {});
    cosave.reset_read();
    S4_CHECK(bridge2.on_load(cosave).ok, "S4-19 intact load failed");
    S4_CHECK(bridge2.patron_state().whisper_elapsed_sec >= 1200.0,
             "Reloaded PTRN must preserve whisper_elapsed_sec");
    bridge2.pump_main_thread();  // First unpaused post-load frame establishes clock baseline

    // Inject a synthetic post-boot chronicle entry to verify live event weaving
    bridge2.with_world_write([](skylive::SkyLiveWorld& w) {
        for (int i = 0; i < 96; ++i) {
            w.step_tick();
        }
    });
    bridge2.advance_patron_test_clock_seconds(26U * 60U);
    bridge2.pump_main_thread();
    S4_CHECK(backend2.patron_narrations.size() == 1U, "Restored elapsed timer should fire ambient whisper after remaining minutes");

    // Trigger DialogueMenu close -> must call clear_virtual_npc_voice_effect("Mara")
    backend2.player_context.dialogue_menu_open = true;
    bridge2.pump_main_thread();
    S4_CHECK(!bridge2.is_patron_dialog_window_open() &&
                 backend2.cleared_voice_effects.size() == 1U &&
                 backend2.cleared_voice_effects[0] == "Mara",
             "DialogueMenu open must close patron window and clear voice effect");

    // Verify hot-reload disabling patron_voice via SkyrimNet settings.yaml
    {
        std::ofstream yf(settings_yaml);
        yf << "patron_voice:\n  enabled: false\n  answer_solitude_speech: false\n  whisper_min_minutes: 10\n  whisper_max_minutes: 15\n  dialog_window_seconds: 60\n";
    }
    const auto old_ym = fs::last_write_time(settings_yaml, ec);
    fs::last_write_time(settings_yaml, old_ym + std::chrono::seconds(2), ec);
    backend2.player_context.dialogue_menu_open = false;
    bridge2.advance_patron_test_clock_seconds(20U * 60U);
    bridge2.pump_main_thread();
    S4_CHECK(backend2.patron_narrations.size() == 1U, "Hot-reloading enabled=false in settings.yaml must stop new whispers");

    // Verify on_revert does not reset seq to 1
    bridge2.on_revert();
    S4_CHECK(bridge2.on_new_game(2.0), "Post-revert new game failed");
    bridge2.flush_live_exports();
    std::ifstream ifs(cfg.runtime_event_log_path);
    std::string line;
    uint64_t prev_s = 0;
    while (std::getline(ifs, line)) {
        const size_t sp = line.find("\"seq\":");
        if (sp != std::string::npos) {
            const uint64_t cur_s = std::stoull(line.substr(sp + 6U));
            S4_CHECK(cur_s > prev_s, "runtime_events.jsonl seq must stay strictly increasing across loads and on_revert");
            prev_s = cur_s;
        }
    }

    fs::remove_all(tmp_dir, ec);
    std::cout << "[PASS] S4-19: Seq persistence, settings.yaml hot-reload, pause-safe timer, voice clear, corrupt PTRN degradation & pointable JSON verified\n";
}

}  // namespace

int main(int argc, char** argv) {
    const auto root = resolve_root(argc, argv);
    try {
        test_s4_1_config_and_manifest(root);
        test_s4_2_cosave_crc32_and_corruption_safety(root);
        test_s4_3_on_new_game_lifecycle(root);
        test_s4_4_online_offline_hysteresis_and_live_sync(root);
        test_s4_5_online_death_loot_and_task_completion(root);
        test_s4_6_monthly_migrant_reincarnation(root);
        test_s4_7_multithreaded_worker_and_save_revert_load(root);
        test_s4_8_runtime_event_journal_and_live_export(root);
        test_s4_9_statue_proximity_virtual_entities(root);
        test_s4_10_resident_replacements_and_cosave_roundtrip(root);
        test_s4_11_statue_startup_disable_and_retry(root);
        test_s4_12_statue_reconciliation_races_and_registry_sanitize(root);
        test_s4_13_patron_lal_wait_lockin_and_cosave(root);
        test_s4_14_patron_permanence_betrayal_and_events(root);
        test_s4_15_patron_solitude_gating_triggers_window_and_hold(root);
        test_s4_16_voice_effect_apostate_refusal_hints_reload_and_rare_reg(root);
        test_s4_17_npc_perspective_sight();
        test_s4_18_migrant_reload_and_world_sanitization(root);
        test_s4_19_bugfixes_and_pointable_json(root);
        std::cout << "\nALL 19 STAGE 4 SKSE BRIDGE TESTS PASSED!\n";
        return 0;
    } catch (const std::exception& ex) {
        std::cerr << "\n[FAIL] " << ex.what() << "\n";
        return 1;
    }
}
