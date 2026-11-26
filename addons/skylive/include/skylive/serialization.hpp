#pragma once

#include <cstdint>
#include <string>
#include <vector>

namespace skylive {

class SkyLiveWorld;

class BinarySerializer {
public:
    static constexpr uint32_t kMagic = 0x564C4B53U;  // "SKLV" little-endian
    static constexpr uint32_t kFormatVersion = 4U;

    static std::vector<uint8_t> serialize_to_bytes(const SkyLiveWorld& world);
    static void deserialize_from_bytes(SkyLiveWorld& world, const std::vector<uint8_t>& bytes);

    static void save_to_file(const SkyLiveWorld& world, const std::string& path);
    static void load_from_file(SkyLiveWorld& world, const std::string& path);
};

}  // namespace skylive
