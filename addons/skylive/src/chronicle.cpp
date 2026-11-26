#include "skylive/chronicle.hpp"

namespace skylive {

void ChronicleLog::clear() {
    entries_.clear();
    next_id_ = 1;
}

uint32_t ChronicleLog::add(
    uint64_t tick,
    const CalendarConfig& cal,
    EventKind kind,
    uint8_t importance,
    uint32_t terrain_idx,
    std::string summary_ru,
    std::vector<uint32_t> involved_npc_uids
) {
    ChronicleEntry e;
    e.id = next_id_++;
    e.tick = tick;
    e.kind = kind;
    e.importance = importance;
    e.terrain_idx = terrain_idx;
    e.date_ru = GameDate::from_tick(tick, cal).format_ru();
    e.summary_ru = std::move(summary_ru);
    e.involved_npc_uids = std::move(involved_npc_uids);
    entries_.push_back(std::move(e));
    return entries_.back().id;
}

}  // namespace skylive
