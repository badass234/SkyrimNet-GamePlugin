#pragma once

#ifdef SKYLIVE_WITH_COMMONLIB

#include "skylive_skse/engine_backend.hpp"
#include "skylive_skse/bridge_config.hpp"

#include <RE/Skyrim.h>

namespace skylive::skse {

class CommonLibBackend final : public IEngineBackend {
public:
    explicit CommonLibBackend(const SandboxManifestData& manifest);

    PlayerFocusState query_player_focus() override;
    bool stop_quest(const EngineFormKey& quest_key) override;
    uint32_t unlock_sandbox_doors(const std::vector<std::string>& stage4_targets) override;
    bool apply_pre_deceased(const PreDeceasedSyncCommand& cmd) override;
    bool apply_migrant_reincarnation(const MigrantReincarnationCommand& cmd) override;
    bool materialize_npc(const MaterializeNpcCommand& cmd) override;
    bool dematerialize_npc(const DematerializeNpcCommand& cmd) override;
    EngineActorState query_actor_state(
        const EngineFormKey& actor_key,
        const EngineFormKey& ref_key,
        bool is_migrant
    ) override;
    void notify_hud(const std::string& msg_ru) override;
    bool set_time_scale(double time_scale) override;
    std::vector<NearbyStatueSample> query_nearby_non_activatable_statues(double max_search_radius) override;
    bool set_virtual_npc_enabled(const std::string& entity_name, bool enabled) override;
    bool has_async_virtual_npc_toggle_outcomes() const override { return true; }
    std::vector<VirtualNpcToggleOutcome> consume_virtual_npc_toggle_outcomes() override;
    void reset_virtual_npc_toggle_outcomes() override;
    bool supports_virtual_npc_list_query() const override { return true; }
    bool request_virtual_npc_active_list() override;
    bool consume_virtual_npc_active_list(VirtualNpcActiveListSnapshot& out) override;
    bool swap_stock_resident(const ResidentSwapCommand& cmd) override;
    bool banish_stock_actor(const EngineFormKey& stock_achr) override;
    std::vector<EngineFormKey> query_loaded_stock_actors() override;
    uint32_t repair_loaded_swapped_actors(const std::vector<ResidentSwapCommand>& active_swaps) override;

private:
    const SandboxManifestData& manifest_;
    bool has_last_exterior_ = false;
    double last_ext_x_ = 0.0;
    double last_ext_y_ = 0.0;
    double last_ext_z_ = 0.0;
    bool last_ext_solstheim_ = false;

    static RE::TESForm* lookup_form(const EngineFormKey& key);
    static RE::Actor* resolve_actor(const EngineFormKey& actor_key, const EngineFormKey& ref_key, bool is_migrant);
    RE::TESObjectCELL* holding_cell() const;
    RE::TESObjectREFR* holding_marker() const;
    RE::BGSKeyword* package_target_keyword() const;
};

}  // namespace skylive::skse

#endif  // SKYLIVE_WITH_COMMONLIB
