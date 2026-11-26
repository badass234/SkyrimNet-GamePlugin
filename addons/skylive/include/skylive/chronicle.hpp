#pragma once

#include "skylive/types.hpp"

#include <cstdint>
#include <string>
#include <vector>

namespace skylive {

struct ChronicleEntry {
    uint32_t id = 0;
    uint64_t tick = 0;
    EventKind kind = EventKind::Battle;
    uint8_t importance = 1;
    uint32_t terrain_idx = 0;
    std::string date_ru;
    std::string summary_ru;
    std::vector<uint32_t> involved_npc_uids;
};

class ChronicleLog {
public:
    void clear();
    uint32_t add(
        uint64_t tick,
        const CalendarConfig& cal,
        EventKind kind,
        uint8_t importance,
        uint32_t terrain_idx,
        std::string summary_ru,
        std::vector<uint32_t> involved_npc_uids = {}
    );

    const std::vector<ChronicleEntry>& entries() const { return entries_; }
    uint32_t next_id() const { return next_id_; }
    void set_state(std::vector<ChronicleEntry> entries, uint32_t next_id) {
        entries_ = std::move(entries);
        next_id_ = next_id;
    }

private:
    std::vector<ChronicleEntry> entries_;
    uint32_t next_id_ = 1;
};

}  // namespace skylive
