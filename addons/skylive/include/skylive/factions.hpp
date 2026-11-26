#pragma once

#include "skylive/types.hpp"

#include <cstdint>
#include <string>
#include <unordered_map>
#include <vector>

namespace skylive {

struct FactionInfo {
    uint16_t index = 0;
    std::string id;
    std::string name_ru;
    std::string kind;
};

class FactionRegistry {
public:
    friend class BinarySerializer;
    void clear();
    void load_from_json(const std::string& json_path);

    uint16_t count() const { return static_cast<uint16_t>(factions_.size()); }
    int32_t find_index(std::string_view id) const;
    const FactionInfo& get(uint16_t idx) const { return factions_[idx]; }
    const std::vector<FactionInfo>& all() const { return factions_; }

    FactionStance stance(uint16_t a, uint16_t b) const;
    void set_stance(uint16_t a, uint16_t b, FactionStance s);
    bool is_hostile(uint16_t a, uint16_t b) const { return stance(a, b) == FactionStance::Hostile; }
    bool is_friendly(uint16_t a, uint16_t b) const {
        FactionStance s = stance(a, b);
        return s == FactionStance::Friendly || s == FactionStance::Allied;
    }

    const std::vector<FactionStance>& raw_matrix() const { return matrix_; }
    void set_raw_matrix(std::vector<FactionStance> mat) { matrix_ = std::move(mat); }

private:
    std::vector<FactionInfo> factions_;
    std::unordered_map<std::string, uint16_t> id_to_idx_;
    std::vector<FactionStance> matrix_;
};

}  // namespace skylive
