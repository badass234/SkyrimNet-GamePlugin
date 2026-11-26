#include "skylive/factions.hpp"
#include "skylive/json.hpp"

#include <stdexcept>

namespace skylive {

void FactionRegistry::clear() {
    factions_.clear();
    id_to_idx_.clear();
    matrix_.clear();
}

void FactionRegistry::load_from_json(const std::string& json_path) {
    clear();
    JsonValue root = JsonValue::parse_file(json_path);
    const auto& facs = root.get("factions")->as_array();
    factions_.reserve(facs.size());
    for (const auto& f : facs) {
        FactionInfo info;
        info.index = static_cast<uint16_t>(factions_.size());
        info.id = f.get_string("id");
        info.name_ru = f.get_string("name_ru");
        info.kind = f.get_string("kind", "civil");
        id_to_idx_[info.id] = info.index;
        factions_.push_back(std::move(info));
    }

    const size_t n = factions_.size();
    matrix_.assign(n * n, FactionStance::Neutral);
    for (size_t i = 0; i < n; ++i) {
        matrix_[i * n + i] = FactionStance::Allied;
    }

    if (const auto* rels = root.get("relations")) {
        for (const auto& r : rels->as_array()) {
            int32_t ia = find_index(r.get_string("a"));
            int32_t ib = find_index(r.get_string("b"));
            if (ia >= 0 && ib >= 0) {
                set_stance(static_cast<uint16_t>(ia), static_cast<uint16_t>(ib), parse_faction_stance(r.get_string("stance")));
            }
        }
    }
}

int32_t FactionRegistry::find_index(std::string_view id) const {
    auto it = id_to_idx_.find(std::string(id));
    return it == id_to_idx_.end() ? -1 : static_cast<int32_t>(it->second);
}

FactionStance FactionRegistry::stance(uint16_t a, uint16_t b) const {
    if (a >= factions_.size() || b >= factions_.size()) return FactionStance::Neutral;
    return matrix_[static_cast<size_t>(a) * factions_.size() + b];
}

void FactionRegistry::set_stance(uint16_t a, uint16_t b, FactionStance s) {
    if (a >= factions_.size() || b >= factions_.size()) return;
    matrix_[static_cast<size_t>(a) * factions_.size() + b] = s;
    matrix_[static_cast<size_t>(b) * factions_.size() + a] = s;
}

}  // namespace skylive
