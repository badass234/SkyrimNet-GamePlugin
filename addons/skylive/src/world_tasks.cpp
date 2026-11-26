#include "skylive/world_tasks.hpp"

#include <algorithm>

namespace skylive {

void WorldTaskBoard::clear() {
    tasks_.clear();
    next_id_ = 1;
    total_completed_ = 0;
    total_failed_ = 0;
}

uint32_t WorldTaskBoard::issue_task(
    TaskType type,
    uint32_t issuer_terrain_idx,
    uint32_t target_terrain_idx,
    uint32_t target_npc_uid,
    uint16_t issuer_faction_idx,
    int32_t reward_gold,
    double difficulty,
    uint64_t created_tick,
    uint64_t expires_tick,
    std::string title_ru,
    bool treasury_escrowed
) {
    WorldTask t;
    t.id = next_id_++;
    t.type = type;
    t.status = TaskStatus::Open;
    t.issuer_terrain_idx = issuer_terrain_idx;
    t.target_terrain_idx = target_terrain_idx;
    t.target_npc_uid = target_npc_uid;
    t.issuer_faction_idx = issuer_faction_idx;
    t.reward_gold = reward_gold;
    t.difficulty = difficulty;
    t.created_tick = created_tick;
    t.expires_tick = expires_tick;
    t.treasury_escrowed = treasury_escrowed;
    t.title_ru = std::move(title_ru);
    tasks_.push_back(std::move(t));
    return tasks_.back().id;
}

bool WorldTaskBoard::has_active_task_for_target(TaskType type, uint32_t target_terrain_idx, uint32_t target_npc_uid) const {
    for (const auto& t : tasks_) {
        if (t.status != TaskStatus::Open && t.status != TaskStatus::Claimed) continue;
        if (t.type == type && t.target_terrain_idx == target_terrain_idx && t.target_npc_uid == target_npc_uid) {
            return true;
        }
    }
    return false;
}

size_t WorldTaskBoard::count_open_tasks() const {
    size_t c = 0;
    for (const auto& t : tasks_) {
        if (t.status == TaskStatus::Open) ++c;
    }
    return c;
}

std::vector<const WorldTask*> WorldTaskBoard::list_open_tasks(int32_t near_terrain_idx) const {
    std::vector<const WorldTask*> out;
    for (const auto& t : tasks_) {
        if (t.status != TaskStatus::Open) continue;
        if (near_terrain_idx >= 0 && static_cast<uint32_t>(near_terrain_idx) != t.issuer_terrain_idx &&
            static_cast<uint32_t>(near_terrain_idx) != t.target_terrain_idx) {
            continue;
        }
        out.push_back(&t);
    }
    return out;
}

WorldTask* WorldTaskBoard::find_mut(uint32_t task_id) {
    for (auto& t : tasks_) {
        if (t.id == task_id) return &t;
    }
    return nullptr;
}

const WorldTask* WorldTaskBoard::find(uint32_t task_id) const {
    for (const auto& t : tasks_) {
        if (t.id == task_id) return &t;
    }
    return nullptr;
}

bool WorldTaskBoard::claim_task_for_player(uint32_t task_id) {
    auto* t = find_mut(task_id);
    if (!t || t->status != TaskStatus::Open) return false;
    t->status = TaskStatus::Claimed;
    t->claimed_by_player = true;
    t->claimed_by_squad_id = 0;
    return true;
}

bool WorldTaskBoard::intercept_claimed_task(uint32_t task_id) {
    auto* t = find_mut(task_id);
    if (!t || (t->status != TaskStatus::Open && t->status != TaskStatus::Claimed)) return false;
    t->status = TaskStatus::Claimed;
    t->claimed_by_player = true;
    t->claimed_by_squad_id = 0;
    return true;
}

void WorldTaskBoard::expire_old_tasks(uint64_t current_tick) {
    for (auto& t : tasks_) {
        if (t.status == TaskStatus::Open && current_tick >= t.expires_tick) {
            t.status = TaskStatus::Expired;
        }
    }
    // Trim very old completed/expired tasks if list grows past 400 to keep snapshots fast
    if (tasks_.size() > 400) {
        size_t excess = tasks_.size() - 400;
        std::erase_if(tasks_, [&excess](const WorldTask& t) {
            if (excess == 0) return false;
            if (t.status == TaskStatus::Expired || t.status == TaskStatus::Completed || t.status == TaskStatus::Failed) {
                --excess;
                return true;
            }
            return false;
        });
    }
}

}  // namespace skylive
