#pragma once

#include <cstddef>
#include <cstdint>
#include <string>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace skylive::skse {

struct NearbyStatueSample {
    std::string deity_key;
    double surface_distance = 0.0;
};

struct VirtualNpcToggleCommand {
    std::string deity_key;
    std::string entity_name;
    bool enable = false;
};

struct VirtualNpcToggleOutcome {
    std::string entity_name;
    bool enabled = false;
    bool succeeded = false;
};

struct VirtualNpcActiveListSnapshot {
    bool ready = false;
    bool valid = false;
    std::vector<std::string> active_entity_names;
};

// Maps a statue static/movable-static model path (or EditorID) to a canonical
// lowercase deity key matching SkyrimNet's `<key>_virtual.entity.yaml` naming,
// or returns empty string if the model is not a recognized deity statue.
std::string classify_statue_deity_key(std::string_view model_path, std::string_view editor_id = {});

// Scans SkyrimNet's overlay/entities/*.entity.yaml directory and builds a map
// of `<deity_key> -> entityName` for non-system virtual entities.
std::unordered_map<std::string, std::string> scan_skyrimnet_virtual_entities(const std::string& entities_dir);

// Scans SkyrimNet's overlay/entities/*.entity.yaml directory and builds a map
// of `<deity_key> -> filename` (e.g. `"mara" -> "mara_virtual.entity.yaml"`)
// for non-system virtual entities.
std::unordered_map<std::string, std::string> scan_skyrimnet_virtual_entity_files(const std::string& entities_dir);

// Derives `<SkyrimNet>/content-registry.json` from `<SkyrimNet>/overlay/entities`.
std::string derive_skyrimnet_content_registry_path(const std::string& entities_dir);

// Removes stale `"entities/<deity>_virtual.entity.yaml": "enabled"` overrides
// for non-system statue virtual entities from SkyrimNet's `content-registry.json`
// while preserving all other items, plugins, pins, and priorities.
// Must only be called before SkyrimNet loads `content-registry.json` (e.g. SKSEPluginLoad).
// Returns the number of stale overrides removed (0 = file left untouched).
size_t sanitize_skyrimnet_content_registry(
    const std::string& registry_json_path,
    const std::string& entities_dir
);

// Parses the JSON array returned by `SkyrimNetApi.GetVirtualNPCList()` and
// extracts each entry's `"name"` field. Returns false on invalid JSON or non-array.
bool parse_skyrimnet_active_virtual_npc_names(
    std::string_view json_text,
    std::vector<std::string>& out_names
);

class StatueProximityTracker {
public:
    static constexpr uint32_t kDefaultMaxToggleRetries = 24;
    static constexpr uint32_t kDefaultInFlightTimeoutPumps = 16;

    void configure(
        double enter_radius,
        double exit_radius,
        std::unordered_map<std::string, std::string> deity_to_entity_name
    );

    void set_entity_map(std::unordered_map<std::string, std::string> deity_to_entity_name);
    void ensure_entity_mapping(const std::string& deity_key, const std::string& entity_name);
    void set_external_hold_deity(const std::string& deity_key, bool held);
    void set_async_outcomes_enabled(bool enabled) { async_outcomes_enabled_ = enabled; }
    bool async_outcomes_enabled() const { return async_outcomes_enabled_; }

    std::vector<VirtualNpcToggleCommand> update(
        const std::vector<NearbyStatueSample>& nearby,
        size_t max_disables_per_pump = 0
    );
    std::vector<VirtualNpcToggleCommand> reset();
    std::vector<VirtualNpcToggleCommand> disable_all_known();

    // Reconciles the authoritative list of currently enabled virtual NPCs from
    // `SkyrimNetApi.GetVirtualNPCList()` against current nearby statues:
    // - Known deities enabled in SkyrimNet and already within enter_radius are
    //   adopted as active with zero toggles.
    // - Known deities enabled in SkyrimNet and outside enter_radius are queued
    //   for disable.
    // - Known deities already disabled in SkyrimNet require zero calls.
    void reconcile_startup_active_entities(
        const std::vector<std::string>& currently_enabled_entity_names,
        const std::vector<NearbyStatueSample>& nearby
    );

    void mark_pending_disable(const std::string& deity_key);
    void mark_toggle_dispatched(const std::string& deity_key, bool enable);
    void record_toggle_outcome(
        const VirtualNpcToggleOutcome& outcome,
        uint32_t max_retries = kDefaultMaxToggleRetries
    );
    void mark_toggle_failed(
        const std::string& deity_key,
        bool attempted_enable,
        uint32_t max_retries = kDefaultMaxToggleRetries
    );
    void mark_toggle_failed_by_entity_name(
        const std::string& entity_name,
        bool attempted_enable,
        uint32_t max_retries = kDefaultMaxToggleRetries
    );
    void mark_toggle_succeeded_by_entity_name(
        const std::string& entity_name,
        bool applied_enabled
    );
    void mark_toggle_succeeded_by_entity_name(const std::string& entity_name);

    bool is_active(const std::string& deity_key) const;
    bool is_held(const std::string& deity_key) const { return held_deity_keys_.contains(deity_key); }
    bool is_in_flight(const std::string& deity_key) const { return in_flight_.contains(deity_key); }
    bool has_pending_disables() const { return !pending_disable_keys_.empty(); }
    size_t pending_disable_count() const { return pending_disable_keys_.size(); }
    size_t known_entity_count() const { return deity_to_entity_.size(); }

private:
    struct InFlightToggle {
        bool target_enabled = false;
        uint32_t pumps_waited = 0;
    };

    std::string find_deity_key_by_entity_name(std::string_view entity_name) const;

    double enter_radius_ = 140.0;
    double exit_radius_ = 175.0;
    bool async_outcomes_enabled_ = false;
    std::unordered_map<std::string, std::string> deity_to_entity_;
    std::unordered_set<std::string> active_deity_keys_;
    std::unordered_set<std::string> held_deity_keys_;
    std::unordered_set<std::string> pending_disable_keys_;
    std::unordered_set<std::string> pending_enable_keys_;
    std::unordered_set<std::string> enable_exhausted_keys_;
    std::unordered_map<std::string, uint32_t> disable_backoff_pumps_;
    std::unordered_map<std::string, InFlightToggle> in_flight_;
    std::unordered_map<std::string, uint32_t> retry_counts_;
};

}  // namespace skylive::skse
