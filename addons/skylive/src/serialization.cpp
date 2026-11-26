#include "skylive/serialization.hpp"
#include "skylive/simulation.hpp"

#include <cstring>
#include <fstream>
#include <stdexcept>

namespace skylive {

namespace {

class BinWriter {
public:
    std::vector<uint8_t> buf;

    template <typename T>
    void write_pod(const T& v) {
        static_assert(std::is_trivially_copyable_v<T>);
        const size_t off = buf.size();
        buf.resize(off + sizeof(T));
        std::memcpy(buf.data() + off, &v, sizeof(T));
    }

    void write_bool(bool b) { write_pod<uint8_t>(b ? 1U : 0U); }

    void write_str(const std::string& s) {
        write_pod<uint32_t>(static_cast<uint32_t>(s.size()));
        if (!s.empty()) {
            const size_t off = buf.size();
            buf.resize(off + s.size());
            std::memcpy(buf.data() + off, s.data(), s.size());
        }
    }

    void write_str_vec(const std::vector<std::string>& vec) {
        write_pod<uint32_t>(static_cast<uint32_t>(vec.size()));
        for (const auto& s : vec) write_str(s);
    }

    template <typename T>
    void write_pod_vec(const std::vector<T>& vec) {
        static_assert(std::is_trivially_copyable_v<T>);
        write_pod<uint32_t>(static_cast<uint32_t>(vec.size()));
        if (!vec.empty()) {
            const size_t bytes = vec.size() * sizeof(T);
            const size_t off = buf.size();
            buf.resize(off + bytes);
            std::memcpy(buf.data() + off, vec.data(), bytes);
        }
    }
};

class BinReader {
public:
    explicit BinReader(const std::vector<uint8_t>& data) : data_(data) {}

    template <typename T>
    T read_pod() {
        static_assert(std::is_trivially_copyable_v<T>);
        if (pos_ + sizeof(T) > data_.size()) {
            throw std::runtime_error("Unexpected EOF in SKLV binary stream");
        }
        T v{};
        std::memcpy(&v, data_.data() + pos_, sizeof(T));
        pos_ += sizeof(T);
        return v;
    }

    bool read_bool() { return read_pod<uint8_t>() != 0U; }

    std::string read_str() {
        uint32_t len = read_pod<uint32_t>();
        if (pos_ + len > data_.size()) {
            throw std::runtime_error("Corrupt string length in SKLV binary stream");
        }
        std::string s(reinterpret_cast<const char*>(data_.data() + pos_), len);
        pos_ += len;
        return s;
    }

    std::vector<std::string> read_str_vec() {
        uint32_t n = read_pod<uint32_t>();
        std::vector<std::string> out;
        out.reserve(n);
        for (uint32_t i = 0; i < n; ++i) out.push_back(read_str());
        return out;
    }

    template <typename T>
    std::vector<T> read_pod_vec() {
        static_assert(std::is_trivially_copyable_v<T>);
        uint32_t n = read_pod<uint32_t>();
        const size_t bytes = static_cast<size_t>(n) * sizeof(T);
        if (pos_ + bytes > data_.size()) {
            throw std::runtime_error("Corrupt vector length in SKLV binary stream");
        }
        std::vector<T> out(n);
        if (bytes > 0) {
            std::memcpy(out.data(), data_.data() + pos_, bytes);
            pos_ += bytes;
        }
        return out;
    }

    size_t remaining() const { return data_.size() - pos_; }

private:
    const std::vector<uint8_t>& data_;
    size_t pos_ = 0;
};

}  // namespace

std::vector<uint8_t> BinarySerializer::serialize_to_bytes(const SkyLiveWorld& w) {
    BinWriter out;
    out.write_pod<uint32_t>(kMagic);
    out.write_pod<uint32_t>(kFormatVersion);

    // Core config & scalars
    out.write_pod(w.config_);
    out.write_pod(w.rng_.state());
    out.write_pod(w.tick_);
    out.write_pod(w.next_squad_id_);
    out.write_pod(w.initial_living_named_);
    out.write_pod(w.last_processed_day_);
    out.write_pod(w.last_migration_month_key_);
    out.write_pod(w.battles_fought_);
    out.write_pod(w.role_successions_);
    out.write_pod(w.terrain_captures_);
    out.write_pod(w.dragon_raids_);
    out.write_pod(w.expeditions_completed_);

    // RoadGraph
    out.write_pod_vec(w.road_graph_.nodes());
    out.write_pod_vec(w.road_graph_.edges());

    // FactionRegistry
    out.write_pod<uint32_t>(static_cast<uint32_t>(w.factions_.factions_.size()));
    for (const auto& f : w.factions_.factions_) {
        out.write_pod(f.index);
        out.write_str(f.id);
        out.write_str(f.name_ru);
        out.write_str(f.kind);
    }
    out.write_pod_vec(w.factions_.matrix_);

    // TerrainProfileCatalog
    out.write_pod<uint32_t>(static_cast<uint32_t>(w.terrain_profiles_.profiles_.size()));
    for (const auto& [tt, prof] : w.terrain_profiles_.profiles_) {
        out.write_pod(tt);
        out.write_pod(prof.daily_food);
        out.write_pod(prof.daily_goods);
        out.write_pod(prof.daily_tax_gold);
        out.write_pod(prof.garrison_cap);
        out.write_pod(prof.garrison_tier);
        out.write_pod(prof.defense_bonus);
        out.write_pod<uint32_t>(static_cast<uint32_t>(prof.default_slots.size()));
        for (const auto& [sr, sc] : prof.default_slots) {
            out.write_pod(sr);
            out.write_pod(sc);
        }
    }

    // SmartTerrains
    out.write_pod<uint32_t>(static_cast<uint32_t>(w.terrains_.size()));
    for (const auto& t : w.terrains_) {
        out.write_pod(t.index);
        out.write_str(t.id);
        out.write_str(t.form_key);
        out.write_str(t.name_ru);
        out.write_str(t.name_en);
        out.write_pod(t.type);
        out.write_pod(t.x);
        out.write_pod(t.y);
        out.write_pod(t.anchor_road_idx);
        out.write_pod(t.access_distance);
        out.write_bool(t.is_solstheim);
        out.write_bool(t.is_entry_port);
        out.write_pod(t.hold_faction_idx);
        out.write_pod(t.owner_faction_idx);
        out.write_pod(t.original_owner_faction_idx);
        out.write_pod(t.prosperity);
        out.write_pod(t.food_stock);
        out.write_pod(t.goods_stock);
        out.write_pod(t.treasury_gold);
        out.write_pod(t.threat_level);
        out.write_pod(t.garrison_squad_id);
        out.write_pod(t.garrison_cap);
        out.write_pod(t.garrison_tier);
        out.write_pod(t.defense_bonus);
        out.write_pod(t.respawn_ready_tick);
        out.write_bool(t.cleared);
        out.write_pod(t.sim_mode);
        out.write_str_vec(t.sub_locations);
        out.write_pod<uint32_t>(static_cast<uint32_t>(t.role_slots.size()));
        for (const auto& rs : t.role_slots) {
            out.write_pod(rs.role);
            out.write_pod(rs.capacity);
            out.write_pod_vec(rs.holder_uids);
        }
        out.write_pod<uint32_t>(static_cast<uint32_t>(t.local_rumors.size()));
        for (const auto& r : t.local_rumors) {
            out.write_pod(r.event_id);
            out.write_str(r.summary_ru);
            out.write_pod(r.importance);
            out.write_pod(r.origin_terrain_idx);
            out.write_pod(r.created_tick);
            out.write_pod(r.expires_tick);
        }
    }
    out.write_pod_vec(w.entry_port_indices_);

    // NPCs
    out.write_pod<uint32_t>(static_cast<uint32_t>(w.npcs_.size()));
    for (const auto& n : w.npcs_) {
        out.write_pod(n.uid);
        out.write_str(n.form_key);
        out.write_str(n.editor_id);
        out.write_str(n.name_ru);
        out.write_str(n.name_en);
        out.write_str(n.race);
        out.write_pod(n.gender);
        out.write_bool(n.is_migrant);
        out.write_pod(n.migrant_slot_id);
        out.write_pod(n.migrant_generation);
        out.write_str(n.origin_province_ru);
        out.write_str(n.arrival_reason_ru);
        out.write_bool(n.alive);
        out.write_pod(n.level);
        out.write_pod(n.xp);
        out.write_pod(n.hp);
        out.write_pod(n.max_hp);
        out.write_pod(n.gear_tier);
        out.write_pod(n.gold);
        out.write_pod(n.debt_gold);
        out.write_pod(n.creditor_uid);
        out.write_pod(n.fame);
        out.write_pod(n.bounty);
        out.write_pod(n.kills);
        out.write_pod(n.completed_contracts);
        out.write_pod(n.expeditions_completed);
        out.write_pod(n.bravery);
        out.write_pod(n.role);
        out.write_pod(n.archetype);
        out.write_pod(n.faction_idx);
        out.write_pod(n.home_terrain_idx);
        out.write_pod(n.current_terrain_idx);
        out.write_pod(n.squad_id);
        out.write_pod_vec(n.relationships);
        out.write_pod<uint32_t>(static_cast<uint32_t>(n.life_events.size()));
        for (const auto& le : n.life_events) {
            out.write_pod(le.tick);
            out.write_str(le.text_ru);
        }
        out.write_bool(n.death_info.is_dead);
        out.write_pod(n.death_info.death_tick);
        out.write_pod(n.death_info.killer_uid);
        out.write_str(n.death_info.killer_desc_ru);
        out.write_pod(n.death_info.terrain_idx);
    }

    // Squads
    out.write_pod<uint32_t>(static_cast<uint32_t>(w.squads_.size()));
    for (const auto& s : w.squads_) {
        out.write_pod(s.id);
        out.write_str(s.name_ru);
        out.write_pod(s.faction_idx);
        out.write_pod(s.type);
        out.write_pod(s.state);
        out.write_pod_vec(s.member_npc_uids);
        out.write_pod_vec(s.passenger_npc_uids);
        out.write_pod(s.generic_troop_count);
        out.write_pod(s.generic_troop_tier);
        out.write_pod(s.generic_troop_level);
        out.write_pod(s.generic_hp);
        out.write_pod(s.generic_max_hp);
        out.write_pod(s.home_terrain_idx);
        out.write_pod(s.current_terrain_idx);
        out.write_pod(s.target_terrain_idx);
        out.write_bool(s.at_terrain);
        out.write_pod_vec(s.road_path);
        out.write_pod(s.path_idx);
        out.write_pod(s.segment_progress);
        out.write_pod(s.pos_x);
        out.write_pod(s.pos_y);
        out.write_pod(s.active_task_id);
        out.write_pod(s.loot_gold);
        out.write_pod(s.loot_goods);
        out.write_pod(s.rest_until_tick);
        out.write_bool(s.is_player_escort);
        out.write_pod(s.sim_mode);
    }

    // WorldTaskBoard
    out.write_pod(w.task_board_.next_id());
    out.write_pod(w.task_board_.total_completed());
    out.write_pod(w.task_board_.total_failed());
    out.write_pod<uint32_t>(static_cast<uint32_t>(w.task_board_.all().size()));
    for (const auto& t : w.task_board_.all()) {
        out.write_pod(t.id);
        out.write_pod(t.type);
        out.write_pod(t.status);
        out.write_pod(t.issuer_terrain_idx);
        out.write_pod(t.target_terrain_idx);
        out.write_pod(t.target_npc_uid);
        out.write_pod(t.issuer_faction_idx);
        out.write_pod(t.reward_gold);
        out.write_pod(t.difficulty);
        out.write_pod(t.created_tick);
        out.write_pod(t.expires_tick);
        out.write_pod(t.completed_tick);
        out.write_pod(t.claimed_by_squad_id);
        out.write_bool(t.claimed_by_player);
        out.write_bool(t.phase_returning);
        out.write_bool(t.treasury_escrowed);
        out.write_str(t.title_ru);
    }

    // MigrationManager
    out.write_pod(w.migration_.monthly_named_deaths_);
    out.write_pod<uint32_t>(static_cast<uint32_t>(w.migration_.slots_.size()));
    for (const auto& sl : w.migration_.slots_) {
        out.write_pod(sl.slot_id);
        out.write_str(sl.form_key);
        out.write_str(sl.editor_id);
        out.write_str(sl.race);
        out.write_pod(sl.gender);
        out.write_pod(sl.generation);
        out.write_bool(sl.occupied);
        out.write_pod(sl.active_npc_uid);
    }
    out.write_pod_vec(w.migration_.history_);
    out.write_str_vec(w.migration_.arrival_reasons_);
    out.write_pod<uint32_t>(static_cast<uint32_t>(w.migration_.port_origins_.size()));
    for (const auto& [k, po] : w.migration_.port_origins_) {
        out.write_str(k);
        out.write_str(po.port_terrain_id);
        out.write_str(po.origin_ru);
        out.write_pod<uint32_t>(static_cast<uint32_t>(po.race_weights.size()));
        for (const auto& [rn, wt] : po.race_weights) {
            out.write_str(rn);
            out.write_pod(wt);
        }
    }
    out.write_pod<uint32_t>(static_cast<uint32_t>(w.migration_.race_names_.size()));
    for (const auto& [rn, pool] : w.migration_.race_names_) {
        out.write_str(rn);
        out.write_str_vec(pool.male);
        out.write_str_vec(pool.female);
        out.write_str_vec(pool.surnames);
    }

    // ChronicleLog
    out.write_pod(w.chronicle_.next_id());
    out.write_pod<uint32_t>(static_cast<uint32_t>(w.chronicle_.entries().size()));
    for (const auto& ce : w.chronicle_.entries()) {
        out.write_pod(ce.id);
        out.write_pod(ce.tick);
        out.write_pod(ce.kind);
        out.write_pod(ce.importance);
        out.write_pod(ce.terrain_idx);
        out.write_str(ce.date_ru);
        out.write_str(ce.summary_ru);
        out.write_pod_vec(ce.involved_npc_uids);
    }

    return out.buf;
}

void BinarySerializer::deserialize_from_bytes(SkyLiveWorld& w, const std::vector<uint8_t>& bytes) {
    BinReader in(bytes);
    uint32_t magic = in.read_pod<uint32_t>();
    if (magic != kMagic) {
        throw std::runtime_error("Invalid SKLV file magic");
    }
    uint32_t ver = in.read_pod<uint32_t>();
    if (ver != kFormatVersion) {
        throw std::runtime_error("Unsupported SKLV format version");
    }

    w.config_ = in.read_pod<SimConfig>();
    auto rng_state = in.read_pod<std::array<uint64_t, 4>>();
    w.rng_.set_state(rng_state);
    w.tick_ = in.read_pod<uint64_t>();
    w.next_squad_id_ = in.read_pod<uint32_t>();
    w.initial_living_named_ = in.read_pod<uint32_t>();
    w.last_processed_day_ = in.read_pod<uint32_t>();
    w.last_migration_month_key_ = in.read_pod<uint32_t>();
    w.battles_fought_ = in.read_pod<uint32_t>();
    w.role_successions_ = in.read_pod<uint32_t>();
    w.terrain_captures_ = in.read_pod<uint32_t>();
    w.dragon_raids_ = in.read_pod<uint32_t>();
    w.expeditions_completed_ = in.read_pod<uint32_t>();

    // RoadGraph
    auto rnodes = in.read_pod_vec<RoadNode>();
    auto redges = in.read_pod_vec<RoadEdge>();
    w.road_graph_.load(std::move(rnodes), std::move(redges));

    // FactionRegistry
    w.factions_.clear();
    uint32_t fcnt = in.read_pod<uint32_t>();
    w.factions_.factions_.reserve(fcnt);
    for (uint32_t i = 0; i < fcnt; ++i) {
        FactionInfo fi;
        fi.index = in.read_pod<uint16_t>();
        fi.id = in.read_str();
        fi.name_ru = in.read_str();
        fi.kind = in.read_str();
        w.factions_.id_to_idx_[fi.id] = fi.index;
        w.factions_.factions_.push_back(std::move(fi));
    }
    w.factions_.matrix_ = in.read_pod_vec<FactionStance>();

    // TerrainProfileCatalog
    w.terrain_profiles_.profiles_.clear();
    uint32_t pcnt = in.read_pod<uint32_t>();
    for (uint32_t i = 0; i < pcnt; ++i) {
        TerrainType tt = in.read_pod<TerrainType>();
        TerrainProfile prof;
        prof.daily_food = in.read_pod<int32_t>();
        prof.daily_goods = in.read_pod<int32_t>();
        prof.daily_tax_gold = in.read_pod<int32_t>();
        prof.garrison_cap = in.read_pod<uint32_t>();
        prof.garrison_tier = in.read_pod<uint8_t>();
        prof.defense_bonus = in.read_pod<double>();
        uint32_t dsc = in.read_pod<uint32_t>();
        prof.default_slots.reserve(dsc);
        for (uint32_t j = 0; j < dsc; ++j) {
            auto sr = in.read_pod<NpcRole>();
            auto sc = in.read_pod<uint32_t>();
            prof.default_slots.emplace_back(sr, sc);
        }
        w.terrain_profiles_.profiles_[tt] = std::move(prof);
    }

    // SmartTerrains
    w.terrains_.clear();
    w.terrain_id_to_idx_.clear();
    uint32_t tcnt = in.read_pod<uint32_t>();
    w.terrains_.resize(tcnt);
    for (uint32_t i = 0; i < tcnt; ++i) {
        auto& t = w.terrains_[i];
        t.index = in.read_pod<uint32_t>();
        t.id = in.read_str();
        t.form_key = in.read_str();
        t.name_ru = in.read_str();
        t.name_en = in.read_str();
        t.type = in.read_pod<TerrainType>();
        t.x = in.read_pod<double>();
        t.y = in.read_pod<double>();
        t.anchor_road_idx = in.read_pod<uint32_t>();
        t.access_distance = in.read_pod<double>();
        t.is_solstheim = in.read_bool();
        t.is_entry_port = in.read_bool();
        t.hold_faction_idx = in.read_pod<uint16_t>();
        t.owner_faction_idx = in.read_pod<uint16_t>();
        t.original_owner_faction_idx = in.read_pod<uint16_t>();
        t.prosperity = in.read_pod<int32_t>();
        t.food_stock = in.read_pod<int32_t>();
        t.goods_stock = in.read_pod<int32_t>();
        t.treasury_gold = in.read_pod<int32_t>();
        t.threat_level = in.read_pod<double>();
        t.garrison_squad_id = in.read_pod<uint32_t>();
        t.garrison_cap = in.read_pod<uint32_t>();
        t.garrison_tier = in.read_pod<uint8_t>();
        t.defense_bonus = in.read_pod<double>();
        t.respawn_ready_tick = in.read_pod<uint64_t>();
        t.cleared = in.read_bool();
        t.sim_mode = in.read_pod<SimMode>();
        t.sub_locations = in.read_str_vec();

        uint32_t rsc = in.read_pod<uint32_t>();
        t.role_slots.resize(rsc);
        for (uint32_t r = 0; r < rsc; ++r) {
            t.role_slots[r].role = in.read_pod<NpcRole>();
            t.role_slots[r].capacity = in.read_pod<uint32_t>();
            t.role_slots[r].holder_uids = in.read_pod_vec<uint32_t>();
        }
        uint32_t rmc = in.read_pod<uint32_t>();
        t.local_rumors.resize(rmc);
        for (uint32_t r = 0; r < rmc; ++r) {
            t.local_rumors[r].event_id = in.read_pod<uint32_t>();
            t.local_rumors[r].summary_ru = in.read_str();
            t.local_rumors[r].importance = in.read_pod<uint8_t>();
            t.local_rumors[r].origin_terrain_idx = in.read_pod<uint32_t>();
            t.local_rumors[r].created_tick = in.read_pod<uint64_t>();
            t.local_rumors[r].expires_tick = in.read_pod<uint64_t>();
        }
        w.terrain_id_to_idx_[t.id] = t.index;
    }
    w.entry_port_indices_ = in.read_pod_vec<uint32_t>();

    // NPCs
    uint32_t ncnt = in.read_pod<uint32_t>();
    w.npcs_.clear();
    w.npcs_.resize(ncnt);
    for (uint32_t i = 0; i < ncnt; ++i) {
        auto& n = w.npcs_[i];
        n.uid = in.read_pod<uint32_t>();
        n.form_key = in.read_str();
        n.editor_id = in.read_str();
        n.name_ru = in.read_str();
        n.name_en = in.read_str();
        n.race = in.read_str();
        n.gender = in.read_pod<char>();
        n.is_migrant = in.read_bool();
        n.migrant_slot_id = in.read_pod<int32_t>();
        n.migrant_generation = in.read_pod<uint32_t>();
        n.origin_province_ru = in.read_str();
        n.arrival_reason_ru = in.read_str();
        n.alive = in.read_bool();
        n.level = in.read_pod<uint16_t>();
        n.xp = in.read_pod<uint32_t>();
        n.hp = in.read_pod<double>();
        n.max_hp = in.read_pod<double>();
        n.gear_tier = in.read_pod<uint8_t>();
        n.gold = in.read_pod<int32_t>();
        n.debt_gold = in.read_pod<int32_t>();
        n.creditor_uid = in.read_pod<uint32_t>();
        n.fame = in.read_pod<int32_t>();
        n.bounty = in.read_pod<int32_t>();
        n.kills = in.read_pod<uint32_t>();
        n.completed_contracts = in.read_pod<uint32_t>();
        n.expeditions_completed = in.read_pod<uint32_t>();
        n.bravery = in.read_pod<double>();
        n.role = in.read_pod<NpcRole>();
        n.archetype = in.read_pod<CombatArchetype>();
        n.faction_idx = in.read_pod<uint16_t>();
        n.home_terrain_idx = in.read_pod<uint32_t>();
        n.current_terrain_idx = in.read_pod<uint32_t>();
        n.squad_id = in.read_pod<uint32_t>();
        n.relationships = in.read_pod_vec<Relationship>();

        uint32_t lec = in.read_pod<uint32_t>();
        n.life_events.resize(lec);
        for (uint32_t j = 0; j < lec; ++j) {
            n.life_events[j].tick = in.read_pod<uint64_t>();
            n.life_events[j].text_ru = in.read_str();
        }
        n.death_info.is_dead = in.read_bool();
        n.death_info.death_tick = in.read_pod<uint64_t>();
        n.death_info.killer_uid = in.read_pod<uint32_t>();
        n.death_info.killer_desc_ru = in.read_str();
        n.death_info.terrain_idx = in.read_pod<uint32_t>();
    }

    // Squads
    uint32_t scnt = in.read_pod<uint32_t>();
    w.squads_.clear();
    w.squads_.resize(scnt);
    for (uint32_t i = 0; i < scnt; ++i) {
        auto& s = w.squads_[i];
        s.id = in.read_pod<uint32_t>();
        s.name_ru = in.read_str();
        s.faction_idx = in.read_pod<uint16_t>();
        s.type = in.read_pod<SquadType>();
        s.state = in.read_pod<SquadState>();
        s.member_npc_uids = in.read_pod_vec<uint32_t>();
        s.passenger_npc_uids = in.read_pod_vec<uint32_t>();
        s.generic_troop_count = in.read_pod<uint32_t>();
        s.generic_troop_tier = in.read_pod<uint8_t>();
        s.generic_troop_level = in.read_pod<uint16_t>();
        s.generic_hp = in.read_pod<double>();
        s.generic_max_hp = in.read_pod<double>();
        s.home_terrain_idx = in.read_pod<uint32_t>();
        s.current_terrain_idx = in.read_pod<uint32_t>();
        s.target_terrain_idx = in.read_pod<uint32_t>();
        s.at_terrain = in.read_bool();
        s.road_path = in.read_pod_vec<uint32_t>();
        s.path_idx = in.read_pod<uint32_t>();
        s.segment_progress = in.read_pod<double>();
        s.pos_x = in.read_pod<double>();
        s.pos_y = in.read_pod<double>();
        s.active_task_id = in.read_pod<uint32_t>();
        s.loot_gold = in.read_pod<int32_t>();
        s.loot_goods = in.read_pod<int32_t>();
        s.rest_until_tick = in.read_pod<uint64_t>();
        s.is_player_escort = in.read_bool();
        s.sim_mode = in.read_pod<SimMode>();
    }

    // WorldTaskBoard
    uint32_t t_next = in.read_pod<uint32_t>();
    uint32_t t_comp = in.read_pod<uint32_t>();
    uint32_t t_fail = in.read_pod<uint32_t>();
    uint32_t tk_cnt = in.read_pod<uint32_t>();
    std::vector<WorldTask> tasks(tk_cnt);
    for (uint32_t i = 0; i < tk_cnt; ++i) {
        auto& t = tasks[i];
        t.id = in.read_pod<uint32_t>();
        t.type = in.read_pod<TaskType>();
        t.status = in.read_pod<TaskStatus>();
        t.issuer_terrain_idx = in.read_pod<uint32_t>();
        t.target_terrain_idx = in.read_pod<uint32_t>();
        t.target_npc_uid = in.read_pod<uint32_t>();
        t.issuer_faction_idx = in.read_pod<uint16_t>();
        t.reward_gold = in.read_pod<int32_t>();
        t.difficulty = in.read_pod<double>();
        t.created_tick = in.read_pod<uint64_t>();
        t.expires_tick = in.read_pod<uint64_t>();
        t.completed_tick = in.read_pod<uint64_t>();
        t.claimed_by_squad_id = in.read_pod<uint32_t>();
        t.claimed_by_player = in.read_bool();
        t.phase_returning = in.read_bool();
        t.treasury_escrowed = in.read_bool();
        t.title_ru = in.read_str();
    }
    w.task_board_.set_state(std::move(tasks), t_next);
    w.task_board_.set_totals(t_comp, t_fail);

    // MigrationManager
    uint32_t m_deaths = in.read_pod<uint32_t>();
    uint32_t sl_cnt = in.read_pod<uint32_t>();
    std::vector<MigrantSlotTemplate> slots(sl_cnt);
    for (uint32_t i = 0; i < sl_cnt; ++i) {
        slots[i].slot_id = in.read_pod<uint32_t>();
        slots[i].form_key = in.read_str();
        slots[i].editor_id = in.read_str();
        slots[i].race = in.read_str();
        slots[i].gender = in.read_pod<char>();
        slots[i].generation = in.read_pod<uint32_t>();
        slots[i].occupied = in.read_bool();
        slots[i].active_npc_uid = in.read_pod<uint32_t>();
    }
    auto m_hist = in.read_pod_vec<MonthlyMigrationRecord>();
    w.migration_.set_state(std::move(slots), m_deaths, std::move(m_hist));
    w.migration_.arrival_reasons_ = in.read_str_vec();

    w.migration_.port_origins_.clear();
    uint32_t po_cnt = in.read_pod<uint32_t>();
    for (uint32_t i = 0; i < po_cnt; ++i) {
        std::string key = in.read_str();
        PortOriginConfig po;
        po.port_terrain_id = in.read_str();
        po.origin_ru = in.read_str();
        uint32_t rw_cnt = in.read_pod<uint32_t>();
        po.race_weights.reserve(rw_cnt);
        for (uint32_t j = 0; j < rw_cnt; ++j) {
            std::string rn = in.read_str();
            int32_t wt = in.read_pod<int32_t>();
            po.race_weights.emplace_back(std::move(rn), wt);
        }
        w.migration_.port_origins_.emplace(std::move(key), std::move(po));
    }

    w.migration_.race_names_.clear();
    uint32_t rn_cnt = in.read_pod<uint32_t>();
    for (uint32_t i = 0; i < rn_cnt; ++i) {
        std::string rname = in.read_str();
        RaceNamePool pool;
        pool.male = in.read_str_vec();
        pool.female = in.read_str_vec();
        pool.surnames = in.read_str_vec();
        w.migration_.race_names_.emplace(std::move(rname), std::move(pool));
    }

    // ChronicleLog
    uint32_t c_next = in.read_pod<uint32_t>();
    uint32_t ce_cnt = in.read_pod<uint32_t>();
    std::vector<ChronicleEntry> entries(ce_cnt);
    for (uint32_t i = 0; i < ce_cnt; ++i) {
        entries[i].id = in.read_pod<uint32_t>();
        entries[i].tick = in.read_pod<uint64_t>();
        entries[i].kind = in.read_pod<EventKind>();
        entries[i].importance = in.read_pod<uint8_t>();
        entries[i].terrain_idx = in.read_pod<uint32_t>();
        entries[i].date_ru = in.read_str();
        entries[i].summary_ru = in.read_str();
        entries[i].involved_npc_uids = in.read_pod_vec<uint32_t>();
    }
    w.chronicle_.set_state(std::move(entries), c_next);
    w.materialize_queue_.clear();
}

void BinarySerializer::save_to_file(const SkyLiveWorld& world, const std::string& path) {
    auto bytes = serialize_to_bytes(world);
    std::ofstream ofs(path, std::ios::binary | std::ios::trunc);
    if (!ofs) throw std::runtime_error("Cannot open output file: " + path);
    ofs.write(reinterpret_cast<const char*>(bytes.data()), static_cast<std::streamsize>(bytes.size()));
}

void BinarySerializer::load_from_file(SkyLiveWorld& world, const std::string& path) {
    std::ifstream ifs(path, std::ios::binary | std::ios::ate);
    if (!ifs) throw std::runtime_error("Cannot open SKLV file: " + path);
    const std::streamsize sz = ifs.tellg();
    ifs.seekg(0, std::ios::beg);
    std::vector<uint8_t> bytes(static_cast<size_t>(sz));
    if (sz > 0) {
        ifs.read(reinterpret_cast<char*>(bytes.data()), sz);
    }
    deserialize_from_bytes(world, bytes);
}

}  // namespace skylive
