#pragma once

#include "skylive/simulation.hpp"

#include <cstdint>
#include <string>
#include <vector>

namespace skylive::skse {

inline constexpr uint32_t kCosavePluginId = 0x534B4C56U;   // 'SKLV'
inline constexpr uint32_t kRecordWorldState = 0x57524C44U; // 'WRLD'
inline constexpr uint32_t kRecordBridgeState = 0x42524447U; // 'BRDG'
inline constexpr uint32_t kRecordPatronState = 0x5054524EU; // 'PTRN'
inline constexpr uint32_t kCodecVersion = 1U;

struct BridgePersistState {
    double last_game_days_passed = 0.0;
    bool world_initialized = false;
    uint64_t worldgen_seed = 2026ULL;
    uint64_t reincarnation_epoch = 0;
    std::vector<uint32_t> online_squad_ids;
    std::vector<uint32_t> swapped_resident_indices;
};

struct PatronPersistState {
    bool initialized = false;
    uint8_t origin = 0;       // 0=none, 1=wintersun_chosen, 2=random_unaligned
    uint8_t faith_state = 0;  // 0=unaligned, 1=faithful, 2=abandoned, 3=apostate
    bool ever_betrayed = false;
    std::string patron_deity_key;
    std::string patron_entity_name;
    std::string patron_display_name_ru;
    std::string rival_deity_key;
    std::string destiny_save_id;
    double last_whisper_game_days = 0.0;
    uint64_t whispers_delivered = 0;
    uint64_t next_whisper_delay_sec = 0;
    double whisper_elapsed_sec = 0.0;
};

class ICosaveWriter {
public:
    virtual ~ICosaveWriter() = default;
    virtual bool write_record(uint32_t type, uint32_t version, const void* buf, uint32_t length) = 0;
};

class ICosaveReader {
public:
    virtual ~ICosaveReader() = default;
    virtual bool get_next_record_info(uint32_t& type, uint32_t& version, uint32_t& length) = 0;
    virtual uint32_t read_record_data(void* buf, uint32_t length) = 0;
};

struct CosaveResult {
    bool ok = false;
    uint32_t bytes_written = 0;
    uint32_t bytes_read = 0;
    std::string error;
    uint64_t world_tick = 0;
};

uint32_t compute_crc32(const void* data, size_t len);

class CosaveCodec {
public:
    static CosaveResult save(
        const SkyLiveWorld& world,
        const BridgePersistState& state,
        ICosaveWriter& writer
    ) noexcept;

    static CosaveResult save(
        const SkyLiveWorld& world,
        const BridgePersistState& state,
        const PatronPersistState& patron,
        ICosaveWriter& writer
    ) noexcept;

    static CosaveResult load(
        SkyLiveWorld& world,
        BridgePersistState& state,
        ICosaveReader& reader
    ) noexcept;

    static CosaveResult load(
        SkyLiveWorld& world,
        BridgePersistState& state,
        PatronPersistState& patron,
        ICosaveReader& reader
    ) noexcept;
};

}  // namespace skylive::skse
