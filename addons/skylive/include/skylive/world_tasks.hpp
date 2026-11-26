#pragma once

#include "skylive/factions.hpp"
#include "skylive/npc.hpp"
#include "skylive/road_graph.hpp"
#include "skylive/smart_terrain.hpp"
#include "skylive/squad.hpp"
#include "skylive/types.hpp"

#include <cstdint>
#include <string>
#include <vector>

namespace skylive {

struct WorldTask {
    uint32_t id = 0;
    TaskType type = TaskType::ClearCamp;
    TaskStatus status = TaskStatus::Open;

    uint32_t issuer_terrain_idx = 0;
    uint32_t target_terrain_idx = 0;
    uint32_t target_npc_uid = 0;
    uint16_t issuer_faction_idx = 0;

    int32_t reward_gold = 150;
    double difficulty = 1.0;
    uint64_t created_tick = 0;
    uint64_t expires_tick = 0;
    uint64_t completed_tick = 0;

    uint32_t claimed_by_squad_id = 0;
    bool claimed_by_player = false;
    bool phase_returning = false;
    bool treasury_escrowed = false;
    std::string title_ru;
};

class WorldTaskBoard {
public:
    void clear();

    uint32_t issue_task(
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
        bool treasury_escrowed = false
    );

    bool has_active_task_for_target(TaskType type, uint32_t target_terrain_idx, uint32_t target_npc_uid = 0) const;
    size_t count_open_tasks() const;

    std::vector<const WorldTask*> list_open_tasks(int32_t near_terrain_idx = -1) const;
    WorldTask* find_mut(uint32_t task_id);
    const WorldTask* find(uint32_t task_id) const;

    // Player interaction hooks (Stage 4/5)
    bool claim_task_for_player(uint32_t task_id);
    bool intercept_claimed_task(uint32_t task_id);

    void expire_old_tasks(uint64_t current_tick);

    const std::vector<WorldTask>& all() const { return tasks_; }
    std::vector<WorldTask>& all_mut() { return tasks_; }
    uint32_t next_id() const { return next_id_; }
    void set_state(std::vector<WorldTask> tasks, uint32_t next_id) {
        tasks_ = std::move(tasks);
        next_id_ = next_id;
    }

    uint32_t total_completed() const { return total_completed_; }
    uint32_t total_failed() const { return total_failed_; }
    void increment_completed() { ++total_completed_; }
    void increment_failed() { ++total_failed_; }
    void set_totals(uint32_t completed, uint32_t failed) {
        total_completed_ = completed;
        total_failed_ = failed;
    }

private:
    std::vector<WorldTask> tasks_;
    uint32_t next_id_ = 1;
    uint32_t total_completed_ = 0;
    uint32_t total_failed_ = 0;
};

}  // namespace skylive
