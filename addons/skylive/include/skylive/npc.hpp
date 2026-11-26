#pragma once

#include "skylive/types.hpp"

#include <algorithm>
#include <cstdint>
#include <format>
#include <string>
#include <vector>

namespace skylive {

struct Relationship {
    uint32_t target_uid = 0;
    RelationshipKind kind = RelationshipKind::Friend;
    int32_t intensity = 50;
};

struct DeathInfo {
    bool is_dead = false;
    uint64_t death_tick = 0;
    uint32_t killer_uid = 0;
    std::string killer_desc_ru;
    uint32_t terrain_idx = 0;
};

struct NpcLifeEvent {
    uint64_t tick = 0;
    std::string text_ru;
};

struct NpcRecord {
    uint32_t uid = 0;
    std::string form_key;
    std::string editor_id;
    std::string name_ru;
    std::string name_en;
    std::string race;
    char gender = 'M';

    bool is_migrant = false;
    int32_t migrant_slot_id = -1;
    uint32_t migrant_generation = 0;
    std::string origin_province_ru;
    std::string arrival_reason_ru;

    bool alive = true;
    uint16_t level = 4;
    uint32_t xp = 0;
    double hp = 120.0;
    double max_hp = 120.0;
    uint8_t gear_tier = 1;
    int32_t gold = 50;
    int32_t debt_gold = 0;
    uint32_t creditor_uid = 0;
    int32_t fame = 0;
    int32_t bounty = 0;
    uint32_t kills = 0;
    uint32_t completed_contracts = 0;
    uint32_t expeditions_completed = 0;
    double bravery = 0.55;

    NpcRole role = NpcRole::Citizen;
    CombatArchetype archetype = CombatArchetype::Civilian;
    uint16_t faction_idx = 0;
    uint32_t home_terrain_idx = 0;
    uint32_t current_terrain_idx = 0;
    uint32_t squad_id = 0;

    std::vector<Relationship> relationships;
    std::vector<NpcLifeEvent> life_events;
    DeathInfo death_info{};

    bool gain_xp(uint32_t amount, uint16_t max_level, uint64_t tick) {
        if (!alive || amount == 0 || level >= max_level) return false;
        xp += amount;
        bool leveled = false;
        while (level < max_level) {
            uint32_t needed = 75U + static_cast<uint32_t>(level) * 30U;
            if (xp < needed) break;
            xp -= needed;
            ++level;
            max_hp += 11.0;
            hp = std::min(max_hp, hp + 11.0);
            leveled = true;
            if (level % 5 == 0 || level == max_level) {
                record_life_event(tick, std::format("Достиг(ла) {}-го уровня мастерства", level));
            }
        }
        return leveled;
    }

    double effective_power() const {
        double arch_mult = 1.0;
        switch (archetype) {
            case CombatArchetype::Warrior: arch_mult = 1.25; break;
            case CombatArchetype::Mage: arch_mult = 1.30; break;
            case CombatArchetype::Archer: arch_mult = 1.18; break;
            case CombatArchetype::Rogue: arch_mult = 1.15; break;
            case CombatArchetype::Dragon: arch_mult = 3.50; break;
            case CombatArchetype::Civilian: arch_mult = 0.60; break;
        }
        return (12.0 + static_cast<double>(level) * 3.5 + static_cast<double>(gear_tier) * 14.0) * arch_mult;
    }

    void add_or_update_relationship(uint32_t target_uid, RelationshipKind kind, int32_t intensity) {
        if (target_uid == uid || target_uid == 0) return;
        for (auto& rel : relationships) {
            if (rel.target_uid == target_uid && rel.kind == kind) {
                rel.intensity = intensity;
                return;
            }
        }
        relationships.push_back(Relationship{target_uid, kind, intensity});
    }

    void record_life_event(uint64_t tick, const std::string& text_ru, size_t cap = 24) {
        if (life_events.size() >= cap) {
            life_events.erase(life_events.begin());
        }
        life_events.push_back(NpcLifeEvent{tick, text_ru});
    }
};

}  // namespace skylive
