#include "skylive_skse/cosave_codec.hpp"
#include "skylive/serialization.hpp"

#include <cstring>
#include <exception>
#include <string>
#include <vector>

namespace skylive::skse {

namespace {

constexpr uint32_t kChunkMagic = 0x31564B53U;  // 'SKV1'

template <typename T>
void append_pod(std::vector<uint8_t>& out, const T& val) {
    const size_t off = out.size();
    out.resize(off + sizeof(T));
    std::memcpy(out.data() + off, &val, sizeof(T));
}

template <typename T>
bool read_pod(const std::vector<uint8_t>& in, size_t& off, T& out_val) {
    if (off + sizeof(T) > in.size()) return false;
    std::memcpy(&out_val, in.data() + off, sizeof(T));
    off += sizeof(T);
    return true;
}

void append_string(std::vector<uint8_t>& out, const std::string& s) {
    const uint32_t len = static_cast<uint32_t>(s.size());
    append_pod(out, len);
    if (len > 0) {
        const size_t off = out.size();
        out.resize(off + len);
        std::memcpy(out.data() + off, s.data(), len);
    }
}

bool read_string(const std::vector<uint8_t>& in, size_t& off, std::string& out_s) {
    uint32_t len = 0;
    if (!read_pod(in, off, len)) return false;
    if (len > 1048576U || off + len > in.size()) return false;
    out_s.assign(reinterpret_cast<const char*>(in.data() + off), len);
    off += len;
    return true;
}

std::vector<uint8_t> frame_payload(const std::vector<uint8_t>& payload) {
    std::vector<uint8_t> framed;
    framed.reserve(16 + payload.size());
    const uint32_t magic = kChunkMagic;
    const uint32_t ver = kCodecVersion;
    const uint32_t len = static_cast<uint32_t>(payload.size());
    const uint32_t crc = compute_crc32(payload.data(), payload.size());
    append_pod(framed, magic);
    append_pod(framed, ver);
    append_pod(framed, len);
    append_pod(framed, crc);
    framed.insert(framed.end(), payload.begin(), payload.end());
    return framed;
}

bool unframe_payload(
    const std::vector<uint8_t>& raw,
    std::vector<uint8_t>& out_payload,
    std::string& out_error
) {
    if (raw.size() < 16) {
        out_error = "Cosave chunk truncated (< 16 header bytes)";
        return false;
    }
    size_t off = 0;
    uint32_t magic = 0, ver = 0, len = 0, expected_crc = 0;
    read_pod(raw, off, magic);
    read_pod(raw, off, ver);
    read_pod(raw, off, len);
    read_pod(raw, off, expected_crc);
    if (magic != kChunkMagic) {
        out_error = "Cosave chunk bad magic";
        return false;
    }
    if (ver != kCodecVersion) {
        out_error = "Cosave chunk unsupported codec version";
        return false;
    }
    if (off + len != raw.size()) {
        out_error = "Cosave chunk length mismatch";
        return false;
    }
    out_payload.assign(raw.begin() + static_cast<std::ptrdiff_t>(off), raw.end());
    const uint32_t actual_crc = compute_crc32(out_payload.data(), out_payload.size());
    if (actual_crc != expected_crc) {
        out_error = "Cosave chunk CRC32 checksum mismatch";
        return false;
    }
    return true;
}

}  // namespace

uint32_t compute_crc32(const void* data, size_t len) {
    const auto* bytes = static_cast<const uint8_t*>(data);
    uint32_t crc = 0xFFFFFFFFU;
    for (size_t i = 0; i < len; ++i) {
        crc ^= bytes[i];
        for (int b = 0; b < 8; ++b) {
            const uint32_t mask = static_cast<uint32_t>(-(static_cast<int32_t>(crc & 1U)));
            crc = (crc >> 1U) ^ (0xEDB88320U & mask);
        }
    }
    return ~crc;
}

namespace {

CosaveResult save_impl(
    const SkyLiveWorld& world,
    const BridgePersistState& state,
    const PatronPersistState* patron,
    ICosaveWriter& writer
) noexcept {
    try {
        std::vector<uint8_t> world_bytes = BinarySerializer::serialize_to_bytes(world);
        std::vector<uint8_t> framed_world = frame_payload(world_bytes);
        if (!writer.write_record(
                kRecordWorldState,
                kCodecVersion,
                framed_world.data(),
                static_cast<uint32_t>(framed_world.size()))) {
            return CosaveResult{false, 0, 0, "Failed writing WRLD cosave chunk"};
        }

        std::vector<uint8_t> brdg_payload;
        append_pod(brdg_payload, state.last_game_days_passed);
        const uint8_t init_flag = state.world_initialized ? 1 : 0;
        append_pod(brdg_payload, init_flag);
        append_pod(brdg_payload, state.worldgen_seed);
        append_pod(brdg_payload, state.reincarnation_epoch);
        const uint32_t sq_cnt = static_cast<uint32_t>(state.online_squad_ids.size());
        append_pod(brdg_payload, sq_cnt);
        for (uint32_t sq_id : state.online_squad_ids) {
            append_pod(brdg_payload, sq_id);
        }
        const uint32_t swap_cnt = static_cast<uint32_t>(state.swapped_resident_indices.size());
        append_pod(brdg_payload, swap_cnt);
        for (uint32_t ridx : state.swapped_resident_indices) {
            append_pod(brdg_payload, ridx);
        }

        std::vector<uint8_t> framed_brdg = frame_payload(brdg_payload);
        if (!writer.write_record(
                kRecordBridgeState,
                kCodecVersion,
                framed_brdg.data(),
                static_cast<uint32_t>(framed_brdg.size()))) {
            return CosaveResult{false, 0, 0, "Failed writing BRDG cosave chunk"};
        }

        uint32_t total = static_cast<uint32_t>(framed_world.size() + framed_brdg.size());
        if (patron != nullptr) {
            std::vector<uint8_t> ptrn_payload;
            const uint8_t ptrn_init = patron->initialized ? 1 : 0;
            const uint8_t ptrn_betrayed = patron->ever_betrayed ? 1 : 0;
            append_pod(ptrn_payload, ptrn_init);
            append_pod(ptrn_payload, patron->origin);
            append_pod(ptrn_payload, patron->faith_state);
            append_pod(ptrn_payload, ptrn_betrayed);
            append_string(ptrn_payload, patron->patron_deity_key);
            append_string(ptrn_payload, patron->patron_entity_name);
            append_string(ptrn_payload, patron->patron_display_name_ru);
            append_string(ptrn_payload, patron->rival_deity_key);
            append_string(ptrn_payload, patron->destiny_save_id);
            append_pod(ptrn_payload, patron->last_whisper_game_days);
            append_pod(ptrn_payload, patron->whispers_delivered);
            append_pod(ptrn_payload, patron->next_whisper_delay_sec);
            append_pod(ptrn_payload, patron->whisper_elapsed_sec);

            std::vector<uint8_t> framed_ptrn = frame_payload(ptrn_payload);
            if (!writer.write_record(
                    kRecordPatronState,
                    kCodecVersion,
                    framed_ptrn.data(),
                    static_cast<uint32_t>(framed_ptrn.size()))) {
                return CosaveResult{false, 0, 0, "Failed writing PTRN cosave chunk"};
            }
            total += static_cast<uint32_t>(framed_ptrn.size());
        }

        return CosaveResult{true, total, 0, "", world.current_tick()};
    } catch (const std::exception& ex) {
        return CosaveResult{false, 0, 0, ex.what()};
    } catch (...) {
        return CosaveResult{false, 0, 0, "Unknown exception during cosave serialization"};
    }
}

}  // namespace

CosaveResult CosaveCodec::save(
    const SkyLiveWorld& world,
    const BridgePersistState& state,
    ICosaveWriter& writer
) noexcept {
    return save_impl(world, state, nullptr, writer);
}

CosaveResult CosaveCodec::save(
    const SkyLiveWorld& world,
    const BridgePersistState& state,
    const PatronPersistState& patron,
    ICosaveWriter& writer
) noexcept {
    return save_impl(world, state, &patron, writer);
}

CosaveResult CosaveCodec::load(
    SkyLiveWorld& world,
    BridgePersistState& state,
    ICosaveReader& reader
) noexcept {
    PatronPersistState unused_patron;
    return load(world, state, unused_patron, reader);
}

CosaveResult CosaveCodec::load(
    SkyLiveWorld& world,
    BridgePersistState& state,
    PatronPersistState& patron,
    ICosaveReader& reader
) noexcept {
    try {
        bool got_world = false;
        bool got_bridge = false;
        bool got_patron = false;
        uint32_t total_read = 0;

        SkyLiveWorld staged_world;
        BridgePersistState staged_state;
        PatronPersistState staged_patron;
        std::string optional_warn;

        uint32_t type = 0, version = 0, length = 0;
        while (reader.get_next_record_info(type, version, length)) {
            if (length > 128U * 1024U * 1024U) {
                return CosaveResult{false, 0, total_read, "Cosave chunk size exceeds 128MB safety limit"};
            }
            std::vector<uint8_t> raw(length);
            if (length > 0 && reader.read_record_data(raw.data(), length) != length) {
                if (got_world) {
                    optional_warn = "Truncated trailing optional cosave record stream";
                    break;
                }
                return CosaveResult{false, 0, total_read, "Truncated cosave record stream"};
            }
            total_read += length;

            if (type == kRecordWorldState) {
                std::vector<uint8_t> payload;
                std::string err;
                if (!unframe_payload(raw, payload, err)) {
                    return CosaveResult{false, 0, total_read, err};
                }
                BinarySerializer::deserialize_from_bytes(staged_world, payload);
                got_world = true;
            } else if (type == kRecordBridgeState) {
                std::vector<uint8_t> payload;
                std::string err;
                if (!unframe_payload(raw, payload, err)) {
                    optional_warn = "Ignored corrupt BRDG chunk: " + err;
                    staged_state = BridgePersistState{};
                    got_bridge = false;
                    continue;
                }
                size_t off = 0;
                uint8_t init_flag = 0;
                uint32_t sq_cnt = 0;
                if (!read_pod(payload, off, staged_state.last_game_days_passed) ||
                    !read_pod(payload, off, init_flag) ||
                    !read_pod(payload, off, staged_state.worldgen_seed) ||
                    !read_pod(payload, off, staged_state.reincarnation_epoch) ||
                    !read_pod(payload, off, sq_cnt)) {
                    optional_warn = "Ignored corrupt BRDG header layout";
                    staged_state = BridgePersistState{};
                    got_bridge = false;
                    continue;
                }
                staged_state.world_initialized = (init_flag != 0);
                if (sq_cnt > 50000U || off + sq_cnt * sizeof(uint32_t) > payload.size()) {
                    optional_warn = "Ignored corrupt BRDG online_squad_ids list";
                    staged_state = BridgePersistState{};
                    got_bridge = false;
                    continue;
                }
                staged_state.online_squad_ids.resize(sq_cnt);
                for (uint32_t i = 0; i < sq_cnt; ++i) {
                    read_pod(payload, off, staged_state.online_squad_ids[i]);
                }
                staged_state.swapped_resident_indices.clear();
                bool brdg_ok = true;
                if (off < payload.size()) {
                    uint32_t swap_cnt = 0;
                    if (!read_pod(payload, off, swap_cnt)) {
                        optional_warn = "Ignored corrupt BRDG swapped_resident_indices count";
                        brdg_ok = false;
                    } else if (swap_cnt > 50000U || off + swap_cnt * sizeof(uint32_t) != payload.size()) {
                        optional_warn = "Ignored corrupt BRDG swapped_resident_indices list";
                        brdg_ok = false;
                    } else {
                        staged_state.swapped_resident_indices.resize(swap_cnt);
                        for (uint32_t i = 0; i < swap_cnt; ++i) {
                            read_pod(payload, off, staged_state.swapped_resident_indices[i]);
                        }
                    }
                }
                if (brdg_ok) {
                    got_bridge = true;
                } else {
                    staged_state = BridgePersistState{};
                    got_bridge = false;
                }
            } else if (type == kRecordPatronState) {
                std::vector<uint8_t> payload;
                std::string err;
                if (!unframe_payload(raw, payload, err)) {
                    optional_warn = "Ignored corrupt PTRN chunk: " + err;
                    staged_patron = PatronPersistState{};
                    got_patron = false;
                    continue;
                }
                size_t off = 0;
                uint8_t ptrn_init = 0;
                uint8_t ptrn_betrayed = 0;
                if (!read_pod(payload, off, ptrn_init) ||
                    !read_pod(payload, off, staged_patron.origin) ||
                    !read_pod(payload, off, staged_patron.faith_state) ||
                    !read_pod(payload, off, ptrn_betrayed) ||
                    !read_string(payload, off, staged_patron.patron_deity_key) ||
                    !read_string(payload, off, staged_patron.patron_entity_name) ||
                    !read_string(payload, off, staged_patron.patron_display_name_ru) ||
                    !read_string(payload, off, staged_patron.rival_deity_key) ||
                    !read_string(payload, off, staged_patron.destiny_save_id) ||
                    !read_pod(payload, off, staged_patron.last_whisper_game_days) ||
                    !read_pod(payload, off, staged_patron.whispers_delivered)) {
                    optional_warn = "Ignored corrupt PTRN chunk layout";
                    staged_patron = PatronPersistState{};
                    got_patron = false;
                    continue;
                }
                staged_patron.initialized = (ptrn_init != 0);
                staged_patron.ever_betrayed = (ptrn_betrayed != 0);
                bool ptrn_ok = true;
                if (off < payload.size()) {
                    if (!read_pod(payload, off, staged_patron.next_whisper_delay_sec)) {
                        optional_warn = "Ignored corrupt PTRN trailing delay field";
                        ptrn_ok = false;
                    } else if (off < payload.size()) {
                        if (!read_pod(payload, off, staged_patron.whisper_elapsed_sec) || off != payload.size()) {
                            optional_warn = "Ignored corrupt PTRN trailing elapsed field";
                            ptrn_ok = false;
                        }
                    }
                }
                if (ptrn_ok) {
                    got_patron = true;
                } else {
                    staged_patron = PatronPersistState{};
                    got_patron = false;
                }
            }
        }

        if (!got_world) {
            return CosaveResult{false, 0, total_read, "Missing WRLD chunk in cosave"};
        }
        world = std::move(staged_world);
        if (got_bridge) {
            state = std::move(staged_state);
        }
        patron = got_patron ? std::move(staged_patron) : PatronPersistState{};
        return CosaveResult{true, 0, total_read, optional_warn, world.current_tick()};
    } catch (const std::exception& ex) {
        return CosaveResult{false, 0, 0, ex.what()};
    } catch (...) {
        return CosaveResult{false, 0, 0, "Unknown exception during cosave load"};
    }
}

}  // namespace skylive::skse
