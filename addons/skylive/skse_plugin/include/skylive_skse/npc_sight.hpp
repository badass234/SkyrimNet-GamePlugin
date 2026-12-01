#pragma once

#include <cstdint>
#include <string>
#include <string_view>
#include <unordered_set>
#include <vector>

namespace skylive::skse {

struct SightVec3 {
    float x = 0.0f;
    float y = 0.0f;
    float z = 0.0f;
};

struct SightActor {
    uint32_t form_id = 0;
    std::string display_name;
    std::string race_editor_id;
    std::string race_name;
    SightVec3 pos{};
    float angle_z_rad = 0.0f;
    bool is_npc_race = true;
    bool is_animal = false;
    bool is_creature = false;
    bool is_dead = false;
    bool is_in_combat = false;
    bool is_sneaking = false;
    bool is_sitting = false;
    bool is_sleeping = false;
    bool player_los = false;
};

struct SightLandmark {
    uint32_t form_id = 0;
    std::string name;
    std::string category;  // "вход", "статуя", "святилище", "объект"
    std::string destination_cell;
    SightVec3 pos{};
    bool player_los = false;
};

struct SightCrosshair {
    bool valid = false;
    uint32_t form_id = 0;
    std::string name;
    std::string species_ru;
    SightVec3 pos{};
    bool is_actor = false;
    bool is_animal_or_creature = false;
};

struct WorldSightSnapshot {
    uint32_t player_form_id = 0x14U;
    SightVec3 player_pos{};
    float player_angle_z_rad = 0.0f;
    SightCrosshair crosshair{};
    std::vector<SightActor> actors;
    std::vector<SightLandmark> landmarks;
    std::unordered_set<uint32_t> observers_with_los;
    std::unordered_set<uint64_t> visible_pairs;
};

inline constexpr uint64_t pack_los_key(uint32_t observer_id, uint32_t target_id) noexcept {
    return (static_cast<uint64_t>(observer_id) << 32U) | static_cast<uint64_t>(target_id);
}

std::string classify_russian_species(
    std::string_view race_edid,
    std::string_view race_name,
    std::string_view display_name,
    bool is_npc_race,
    bool is_animal,
    bool is_creature
);

std::string describe_relative_direction_ru(
    const SightVec3& from_pos,
    float from_angle_z_rad,
    const SightVec3& to_pos
);

int units_to_meters_int(double dist_units);

bool is_notable_furniture_landmark(std::string_view name, std::string_view editor_id);
bool is_ignored_activator_landmark(std::string_view name, std::string_view editor_id);

std::string format_npc_sight_russian(
    const WorldSightSnapshot& snap,
    uint32_t observer_form_id
);

std::string format_pointable_entities_json(
    const WorldSightSnapshot& snap
);

}  // namespace skylive::skse
