#include "skylive_skse/npc_sight.hpp"

#include <algorithm>
#include <cmath>
#include <cstdio>
#include <initializer_list>
#include <sstream>
#include <unordered_set>

namespace skylive::skse {
namespace {

constexpr double kPi = 3.14159265358979323846;

std::string utf8_lower_ru(std::string_view s) {
    std::string out;
    out.reserve(s.size());
    for (size_t i = 0; i < s.size(); ++i) {
        const auto c = static_cast<unsigned char>(s[i]);
        if (c >= 'A' && c <= 'Z') {
            out.push_back(static_cast<char>(c + 32U));
        } else if (c == 0xD0U && i + 1 < s.size()) {
            const auto c2 = static_cast<unsigned char>(s[i + 1]);
            if (c2 >= 0x90U && c2 <= 0x9FU) {
                out.push_back(static_cast<char>(0xD0U));
                out.push_back(static_cast<char>(c2 + 0x20U));
                ++i;
            } else if (c2 >= 0xA0U && c2 <= 0xAFU) {
                out.push_back(static_cast<char>(0xD1U));
                out.push_back(static_cast<char>(c2 - 0x20U));
                ++i;
            } else if (c2 == 0x81U) {
                // Ё -> ё
                out.push_back(static_cast<char>(0xD1U));
                out.push_back(static_cast<char>(0x91U));
                ++i;
            } else {
                out.push_back(static_cast<char>(c));
            }
        } else {
            out.push_back(static_cast<char>(c));
        }
    }
    return out;
}

bool contains_any(std::string_view haystack_lower, std::initializer_list<std::string_view> needles) {
    for (std::string_view needle : needles) {
        if (!needle.empty() && haystack_lower.find(needle) != std::string_view::npos) {
            return true;
        }
    }
    return false;
}

double distance_3d(const SightVec3& a, const SightVec3& b) {
    const double dx = static_cast<double>(b.x) - static_cast<double>(a.x);
    const double dy = static_cast<double>(b.y) - static_cast<double>(a.y);
    const double dz = static_cast<double>(b.z) - static_cast<double>(a.z);
    return std::sqrt(dx * dx + dy * dy + dz * dz);
}

double normalize_180(double deg) {
    double x = std::fmod(deg, 360.0);
    if (x <= -180.0) {
        x += 360.0;
    } else if (x > 180.0) {
        x -= 360.0;
    }
    if (x == -180.0) {
        x = 180.0;
    }
    return x;
}

bool is_visible_from(
    const WorldSightSnapshot& snap,
    uint32_t observer_id,
    uint32_t target_id,
    bool fallback_player_los,
    double dist_u
) {
    if (observer_id == 0 || observer_id == snap.player_form_id) {
        return fallback_player_los || dist_u <= 160.0;
    }
    if (snap.observers_with_los.contains(observer_id)) {
        return snap.visible_pairs.contains(pack_los_key(observer_id, target_id));
    }
    if (snap.observers_with_los.empty()) {
        return fallback_player_los || dist_u <= 220.0;
    }
    return false;
}

std::string format_actor_state_ru(const SightActor& a) {
    std::string out;
    if (a.is_dead) {
        out += ", лежит мёртвым";
    }
    if (a.is_sitting) {
        out += ", сидит";
    } else if (a.is_sleeping) {
        out += ", спит";
    }
    if (!a.is_dead && a.is_in_combat) {
        out += ", в бою";
    }
    if (!a.is_dead && a.is_sneaking) {
        out += ", крадётся";
    }
    return out;
}

bool display_already_names_species(std::string_view display_name, std::string_view species_ru) {
    if (species_ru.empty()) {
        return true;
    }
    const std::string low_name = utf8_lower_ru(display_name);
    const std::string low_sp = utf8_lower_ru(species_ru);
    if (low_name.find(low_sp) != std::string::npos) {
        return true;
    }
    if (species_ru == "собака/пёс" &&
        contains_any(low_name, {"собак", "пёс", "пес", "гонч", "щенок", "щенк"})) {
        return true;
    }
    if (species_ru == "кот/кошка" && contains_any(low_name, {"кошк", "кот", "котён", "котен"})) {
        return true;
    }
    if (species_ru == "лошадь" && contains_any(low_name, {"лошад", "конь", "кобыл", "жереб"})) {
        return true;
    }
    return false;
}

void append_line(std::string& out, std::string_view line) {
    if (line.empty()) {
        return;
    }
    if (!out.empty()) {
        out.push_back('\n');
    }
    out.append(line);
}

bool try_append_capped(std::string& out, std::string_view line, size_t max_bytes) {
    if (line.empty()) {
        return false;
    }
    const size_t extra = line.size() + (out.empty() ? 0U : 1U);
    if (out.size() + extra > max_bytes) {
        return false;
    }
    append_line(out, line);
    return true;
}

}  // namespace

std::string classify_russian_species(
    std::string_view race_edid,
    std::string_view race_name,
    std::string_view display_name,
    bool is_npc_race,
    bool is_animal,
    bool is_creature
) {
    if (is_npc_race && !is_animal && !is_creature) {
        return "";
    }

    std::string merged;
    merged.reserve(race_edid.size() + race_name.size() + display_name.size() + 2U);
    merged.append(race_edid);
    merged.push_back(' ');
    merged.append(race_name);
    merged.push_back(' ');
    merged.append(display_name);
    const std::string low = utf8_lower_ru(merged);

    if (contains_any(low, {"dog", "puppy", "hound", "husky", "barbas", "meeko", "vigilance", "собак", "пёс", "щенок", "щенк"})) {
        return "собака/пёс";
    }
    if (contains_any(low, {"werewolf", "оборотен", "ликантроп"})) {
        return "оборотень";
    }
    if (contains_any(low, {"wolf", "волк", "волч"})) {
        return "волк";
    }
    if (contains_any(low, {"horse", "лошад", "конь"})) {
        return "лошадь";
    }
    if (contains_any(low, {"sabrecat", "саблезуб"})) {
        return "саблезуб";
    }
    if (contains_any(low, {"kitten", "catrace", "housecat", "кот", "кошк"})) {
        return "кот/кошка";
    }
    if (contains_any(low, {"cow", "коров"})) {
        return "корова";
    }
    if (contains_any(low, {"chicken", "куриц"})) {
        return "курица";
    }
    if (contains_any(low, {"goat", "коз"})) {
        return "коза";
    }
    if (contains_any(low, {"deer", "elk", "олен"})) {
        return "олень";
    }
    if (contains_any(low, {"fox", "лис"})) {
        return "лиса";
    }
    if (contains_any(low, {"rabbit", "hare", "заяц", "кролик"})) {
        return "заяц";
    }
    if (contains_any(low, {"bear", "медвед"})) {
        return "медведь";
    }
    if (contains_any(low, {"skeever", "ratrace", "злокрыс", "крыс"})) {
        return "злокрыс";
    }
    if (contains_any(low, {"spider", "паук"})) {
        return "паук";
    }
    if (contains_any(low, {"mudcrab", "грязекраб"})) {
        return "грязекраб";
    }
    if (contains_any(low, {"troll", "тролл"})) {
        return "тролль";
    }
    if (contains_any(low, {"giant", "великан"})) {
        return "великан";
    }
    if (contains_any(low, {"mammoth", "мамонт"})) {
        return "мамонт";
    }
    if (contains_any(low, {"dragon", "дракон"})) {
        return "дракон";
    }
    if (contains_any(low, {"draugr", "драугр"})) {
        return "драугр";
    }
    if (contains_any(low, {"skeleton", "скелет"})) {
        return "скелет";
    }
    if (contains_any(low, {"atronach", "атронах"})) {
        return "атронах";
    }
    if (contains_any(low, {"spriggan", "спригган"})) {
        return "спригган";
    }
    if (contains_any(low, {"horker", "хоркер"})) {
        return "хоркер";
    }
    if (contains_any(low, {"chaurus", "корус"})) {
        return "корус";
    }

    if (!race_name.empty()) {
        return std::string(race_name);
    }
    return is_animal ? "животное" : "существо";
}

std::string describe_relative_direction_ru(
    const SightVec3& from_pos,
    float from_angle_z_rad,
    const SightVec3& to_pos
) {
    const double dx = static_cast<double>(to_pos.x) - static_cast<double>(from_pos.x);
    const double dy = static_cast<double>(to_pos.y) - static_cast<double>(from_pos.y);
    if (dx * dx + dy * dy < 1e-4) {
        return "прямо перед тобой";
    }
    const double facing_deg = static_cast<double>(from_angle_z_rad) * (180.0 / kPi);
    const double bearing_deg = std::atan2(dx, dy) * (180.0 / kPi);
    const double rel = normalize_180(bearing_deg - facing_deg);
    const double arel = std::abs(rel);

    if (arel <= 25.0) {
        return "прямо перед тобой";
    }
    if (arel > 155.0) {
        return "позади тебя";
    }
    if (rel > 0.0) {
        if (rel <= 65.0) {
            return "спереди справа";
        }
        if (rel <= 115.0) {
            return "справа от тебя";
        }
        return "сзади справа";
    }
    if (rel >= -65.0) {
        return "спереди слева";
    }
    if (rel >= -115.0) {
        return "слева от тебя";
    }
    return "сзади слева";
}

int units_to_meters_int(double dist_units) {
    return std::max(1, static_cast<int>(std::lround(dist_units / 70.0)));
}

bool is_notable_furniture_landmark(std::string_view name, std::string_view editor_id) {
    std::string merged;
    merged.reserve(name.size() + editor_id.size() + 1U);
    merged.append(name);
    merged.push_back(' ');
    merged.append(editor_id);
    const std::string low = utf8_lower_ru(merged);
    return contains_any(
        low,
        {"forge", "anvil", "smelter", "workbench", "grindstone", "alchemy", "enchant", "shrine",
         "altar", "throne", "campfire", "cooking", "tanning", "кузн", "наковальн", "плавиль",
         "верстак", "точильн", "алхим", "зачаров", "святилищ", "алтар", "трон", "костёр",
         "костер", "очаг", "котел", "котёл", "дубильн"}
    );
}

bool is_ignored_activator_landmark(std::string_view name, std::string_view editor_id) {
    if (name.empty()) {
        return true;
    }
    const std::string low_name = utf8_lower_ru(name);
    const std::string low_edid = utf8_lower_ru(editor_id);
    if (low_name == "вода" || low_name == "water") {
        return true;
    }
    if (contains_any(low_name, {"trigger", "dummy", "marker", "collision", "триггер", "маркер"})) {
        return true;
    }
    if (!low_edid.empty() && low_name == low_edid &&
        contains_any(low_edid, {"trigger", "fx", "dummy", "marker"})) {
        return true;
    }
    if (contains_any(low_edid, {"triggerbox", "collisionmarker", "xmarker", "dummy"})) {
        return true;
    }
    return false;
}

std::string format_npc_sight_russian(
    const WorldSightSnapshot& snap,
    uint32_t observer_form_id
) {
    const bool player_mode = (observer_form_id == 0U || observer_form_id == snap.player_form_id);

    SightVec3 obs_pos = snap.player_pos;
    float obs_angle = snap.player_angle_z_rad;
    if (!player_mode) {
        for (const auto& a : snap.actors) {
            if (a.form_id == observer_form_id) {
                obs_pos = a.pos;
                obs_angle = a.angle_z_rad;
                break;
            }
        }
    }

    struct ScoredActor {
        const SightActor* actor = nullptr;
        double dist = 0.0;
        std::string species;
    };
    std::vector<ScoredActor> animals;
    std::vector<ScoredActor> npcs;

    for (const auto& a : snap.actors) {
        if (a.form_id == 0U || a.form_id == snap.player_form_id || a.form_id == observer_form_id) {
            continue;
        }
        if (a.display_name.empty()) {
            continue;
        }
        const double d = distance_3d(obs_pos, a.pos);
        const std::string sp = classify_russian_species(
            a.race_editor_id, a.race_name, a.display_name, a.is_npc_race, a.is_animal, a.is_creature
        );
        const bool non_human = !sp.empty();
        const double max_r = non_human ? 1400.0 : 1050.0;
        if (d > max_r) {
            continue;
        }
        if (!is_visible_from(snap, observer_form_id, a.form_id, a.player_los, d)) {
            continue;
        }
        if (non_human) {
            animals.push_back(ScoredActor{&a, d, sp});
        } else {
            npcs.push_back(ScoredActor{&a, d, ""});
        }
    }

    auto by_dist = [](const ScoredActor& lhs, const ScoredActor& rhs) {
        return lhs.dist < rhs.dist;
    };
    std::sort(animals.begin(), animals.end(), by_dist);
    std::sort(npcs.begin(), npcs.end(), [](const ScoredActor& lhs, const ScoredActor& rhs) {
        const int p_l = (lhs.actor->is_dead || lhs.actor->is_in_combat) ? 0 : 1;
        const int p_r = (rhs.actor->is_dead || rhs.actor->is_in_combat) ? 0 : 1;
        if (p_l != p_r) {
            return p_l < p_r;
        }
        return lhs.dist < rhs.dist;
    });

    std::string out;

    if (player_mode) {
        if (!animals.empty()) {
            append_line(out, "Животные и существа в поле зрения:");
            const size_t limit = std::min<size_t>(animals.size(), 5U);
            for (size_t i = 0; i < limit; ++i) {
                const auto& item = animals[i];
                const int m = units_to_meters_int(item.dist);
                const std::string dir = describe_relative_direction_ru(obs_pos, obs_angle, item.actor->pos);
                const std::string st = format_actor_state_ru(*item.actor);
                std::ostringstream os;
                os << "- " << item.actor->display_name;
                if (!display_already_names_species(item.actor->display_name, item.species)) {
                    os << " (" << item.species << ")";
                }
                os << " — в " << m << " м " << dir << st;
                append_line(out, os.str());
            }
        }
        if (snap.crosshair.valid && !snap.crosshair.name.empty() &&
            snap.crosshair.form_id != snap.player_form_id) {
            const double d = distance_3d(obs_pos, snap.crosshair.pos);
            if (d <= 1400.0) {
                const int m = units_to_meters_int(d);
                std::ostringstream os;
                os << "Цель прямо под прицелом игрока: " << snap.crosshair.name;
                if (!snap.crosshair.species_ru.empty() &&
                    !display_already_names_species(snap.crosshair.name, snap.crosshair.species_ru)) {
                    os << " (" << snap.crosshair.species_ru << ")";
                }
                os << " (в " << m << " м)";
                append_line(out, os.str());
            }
        }
        return out;
    }

    // Case 2: NPC perspective
    constexpr size_t kSoftCapBytes = 700U;

    if (!animals.empty()) {
        append_line(out, "Животные и существа рядом:");
        const size_t limit = std::min<size_t>(animals.size(), 5U);
        for (size_t i = 0; i < limit; ++i) {
            const auto& item = animals[i];
            const int m = units_to_meters_int(item.dist);
            const std::string dir = describe_relative_direction_ru(obs_pos, obs_angle, item.actor->pos);
            const std::string st = format_actor_state_ru(*item.actor);
            std::ostringstream os;
            os << "- " << item.actor->display_name;
            if (!display_already_names_species(item.actor->display_name, item.species)) {
                os << " (" << item.species << ")";
            }
            os << " — в " << m << " м " << dir << st;
            append_line(out, os.str());
        }
    }

    if (snap.crosshair.valid && !snap.crosshair.name.empty() &&
        snap.crosshair.form_id != observer_form_id &&
        snap.crosshair.form_id != snap.player_form_id) {
        const double d = distance_3d(obs_pos, snap.crosshair.pos);
        if (d <= 1400.0 &&
            is_visible_from(snap, observer_form_id, snap.crosshair.form_id, false, d)) {
            const int m = units_to_meters_int(d);
            const std::string dir = describe_relative_direction_ru(obs_pos, obs_angle, snap.crosshair.pos);
            std::ostringstream os;
            os << "На что сейчас смотрит собеседник (игрок): " << snap.crosshair.name;
            if (!snap.crosshair.species_ru.empty() &&
                !display_already_names_species(snap.crosshair.name, snap.crosshair.species_ru)) {
                os << " (" << snap.crosshair.species_ru << ")";
            }
            os << " (в " << m << " м " << dir << ")";
            append_line(out, os.str());
        }
    }

    if (!npcs.empty() && out.size() + 40U <= kSoftCapBytes) {
        const std::string header = "Другие люди рядом:";
        bool wrote_header = false;
        const size_t limit = std::min<size_t>(npcs.size(), 4U);
        for (size_t i = 0; i < limit; ++i) {
            const auto& item = npcs[i];
            const int m = units_to_meters_int(item.dist);
            const std::string dir = describe_relative_direction_ru(obs_pos, obs_angle, item.actor->pos);
            const std::string st = format_actor_state_ru(*item.actor);
            std::ostringstream os;
            os << "- " << item.actor->display_name << " — в " << m << " м " << dir << st;
            const std::string line = os.str();
            if (!wrote_header) {
                if (out.size() + header.size() + line.size() + 4U > kSoftCapBytes) {
                    break;
                }
                append_line(out, header);
                wrote_header = true;
            }
            if (!try_append_capped(out, line, kSoftCapBytes)) {
                break;
            }
        }
    }

    struct ScoredLandmark {
        const SightLandmark* lm = nullptr;
        double dist = 0.0;
        std::string label;
    };
    std::vector<ScoredLandmark> lms;
    for (const auto& lm : snap.landmarks) {
        if (lm.form_id == 0U || lm.name.empty()) {
            continue;
        }
        const double d = distance_3d(obs_pos, lm.pos);
        if (d > 1050.0) {
            continue;
        }
        if (!is_visible_from(snap, observer_form_id, lm.form_id, lm.player_los, d)) {
            continue;
        }
        std::string label = lm.name;
        if (lm.category == "вход" && !lm.destination_cell.empty()) {
            label = "Вход (" + lm.destination_cell + ")";
        }
        lms.push_back(ScoredLandmark{&lm, d, std::move(label)});
    }
    std::sort(lms.begin(), lms.end(), [](const ScoredLandmark& lhs, const ScoredLandmark& rhs) {
        return lhs.dist < rhs.dist;
    });

    if (!lms.empty() && out.size() + 50U <= kSoftCapBytes) {
        const std::string header = "Заметные ориентиры и входы рядом:";
        bool wrote_header = false;
        std::unordered_set<std::string> seen_labels;
        size_t added = 0;
        for (const auto& item : lms) {
            if (added >= 3U) {
                break;
            }
            const std::string key = utf8_lower_ru(item.label);
            if (!seen_labels.insert(key).second) {
                continue;
            }
            const int m = units_to_meters_int(item.dist);
            const std::string dir = describe_relative_direction_ru(obs_pos, obs_angle, item.lm->pos);
            std::ostringstream os;
            os << "- " << item.label << " — в " << m << " м " << dir;
            const std::string line = os.str();
            if (!wrote_header) {
                if (out.size() + header.size() + line.size() + 4U > kSoftCapBytes) {
                    break;
                }
                append_line(out, header);
                wrote_header = true;
            }
            if (!try_append_capped(out, line, kSoftCapBytes)) {
                break;
            }
            ++added;
        }
    }

    return out;
}

namespace {

std::string json_escape_sight(std::string_view s) {
    std::string out;
    out.reserve(s.size() + 8U);
    for (unsigned char c : s) {
        switch (c) {
            case '"': out += "\\\""; break;
            case '\\': out += "\\\\"; break;
            case '\b': out += "\\b"; break;
            case '\f': out += "\\f"; break;
            case '\n': out += "\\n"; break;
            case '\r': out += "\\r"; break;
            case '\t': out += "\\t"; break;
            default:
                if (c < 0x20U) {
                    char buf[8];
                    std::snprintf(buf, sizeof(buf), "\\u%04x", static_cast<unsigned int>(c));
                    out += buf;
                } else {
                    out.push_back(static_cast<char>(c));
                }
                break;
        }
    }
    return out;
}

}  // namespace

std::string format_pointable_entities_json(const WorldSightSnapshot& snap) {
    struct PointableItem {
        uint32_t form_id = 0;
        std::string name;
        std::string category;
        std::string species_ru;
        double dist = 0.0;
        int distance_m = 1;
        std::string direction_ru;
        bool is_crosshair = false;
        std::string label;
        std::string prompt_desc;
    };

    std::vector<PointableItem> items;
    std::unordered_set<uint32_t> seen_form_ids;

    // 1. Player crosshair target (if valid and visible)
    if (snap.crosshair.valid && !snap.crosshair.name.empty() &&
        snap.crosshair.form_id != 0U && snap.crosshair.form_id != snap.player_form_id) {
        const double d = distance_3d(snap.player_pos, snap.crosshair.pos);
        if (d <= 2200.0) {
            PointableItem item;
            item.form_id = snap.crosshair.form_id;
            item.name = snap.crosshair.name;
            item.species_ru = snap.crosshair.species_ru;
            item.category = snap.crosshair.is_animal_or_creature ? "animal"
                : (snap.crosshair.is_actor ? "npc" : "landmark");
            item.dist = d;
            item.distance_m = units_to_meters_int(d);
            item.direction_ru = describe_relative_direction_ru(
                snap.player_pos, snap.player_angle_z_rad, snap.crosshair.pos);
            item.is_crosshair = true;
            std::ostringstream lbl;
            lbl << "[Взгляд] " << item.name;
            if (!item.species_ru.empty() &&
                !display_already_names_species(item.name, item.species_ru)) {
                lbl << " (" << item.species_ru << ")";
            }
            lbl << " — " << item.distance_m << " м";
            item.label = lbl.str();
            std::ostringstream pdesc;
            pdesc << item.name;
            if (!item.species_ru.empty() &&
                !display_already_names_species(item.name, item.species_ru)) {
                pdesc << " (" << item.species_ru << ")";
            }
            pdesc << " (в " << item.distance_m << " м " << item.direction_ru << ")";
            item.prompt_desc = pdesc.str();
            seen_form_ids.insert(item.form_id);
            items.push_back(std::move(item));
        }
    }

    // 2. Visible actors (NPCs and animals)
    for (const auto& a : snap.actors) {
        if (a.form_id == 0U || a.form_id == snap.player_form_id || a.display_name.empty()) {
            continue;
        }
        if (seen_form_ids.contains(a.form_id)) {
            continue;
        }
        const double d = distance_3d(snap.player_pos, a.pos);
        if (d > 1800.0) {
            continue;
        }
        if (!a.player_los && d > 160.0) {
            continue;
        }
        const std::string sp = classify_russian_species(
            a.race_editor_id, a.race_name, a.display_name, a.is_npc_race, a.is_animal, a.is_creature);
        PointableItem item;
        item.form_id = a.form_id;
        item.name = a.display_name;
        item.species_ru = sp;
        item.category = sp.empty() ? "npc" : "animal";
        item.dist = d;
        item.distance_m = units_to_meters_int(d);
        item.direction_ru = describe_relative_direction_ru(
            snap.player_pos, snap.player_angle_z_rad, a.pos);
        const std::string st = format_actor_state_ru(a);

        std::ostringstream lbl;
        lbl << item.name;
        if (!sp.empty() && !display_already_names_species(item.name, sp)) {
            lbl << " (" << sp << ")";
        }
        lbl << " — " << item.distance_m << " м, " << item.direction_ru << st;
        item.label = lbl.str();
        item.prompt_desc = item.label;
        seen_form_ids.insert(item.form_id);
        items.push_back(std::move(item));
    }

    // 3. Visible landmarks, doors, shrines, statues
    std::unordered_set<std::string> seen_lm_labels;
    std::vector<const SightLandmark*> sorted_lms;
    sorted_lms.reserve(snap.landmarks.size());
    for (const auto& lm : snap.landmarks) {
        if (lm.form_id == 0U || lm.name.empty()) continue;
        const double d = distance_3d(snap.player_pos, lm.pos);
        if (d > 2200.0) continue;
        if (!lm.player_los) continue;
        sorted_lms.push_back(&lm);
    }
    std::sort(sorted_lms.begin(), sorted_lms.end(), [&](const SightLandmark* l, const SightLandmark* r) {
        return distance_3d(snap.player_pos, l->pos) < distance_3d(snap.player_pos, r->pos);
    });
    for (const SightLandmark* lm : sorted_lms) {
        if (seen_form_ids.contains(lm->form_id)) continue;
        std::string label_name = lm->name;
        if (lm->category == "вход" && !lm->destination_cell.empty()) {
            label_name = "Вход (" + lm->destination_cell + ")";
        }
        const std::string lm_key = utf8_lower_ru(label_name);
        if (!seen_lm_labels.insert(lm_key).second) {
            continue;
        }
        const double d = distance_3d(snap.player_pos, lm->pos);
        PointableItem item;
        item.form_id = lm->form_id;
        item.name = label_name;
        item.category = (lm->category == "вход") ? "door"
            : ((utf8_lower_ru(label_name).find("святилищ") != std::string::npos ||
                utf8_lower_ru(label_name).find("стату") != std::string::npos ||
                utf8_lower_ru(label_name).find("алтар") != std::string::npos) ? "statue" : "landmark");
        item.dist = d;
        item.distance_m = units_to_meters_int(d);
        item.direction_ru = describe_relative_direction_ru(
            snap.player_pos, snap.player_angle_z_rad, lm->pos);
        std::ostringstream lbl;
        lbl << label_name << " — " << item.distance_m << " м, " << item.direction_ru;
        item.label = lbl.str();
        item.prompt_desc = item.label;
        seen_form_ids.insert(item.form_id);
        items.push_back(std::move(item));
    }

    std::sort(items.begin(), items.end(), [](const PointableItem& l, const PointableItem& r) {
        if (l.is_crosshair != r.is_crosshair) return l.is_crosshair;
        auto rank = [](const std::string& cat) -> int {
            if (cat == "animal") return 0;
            if (cat == "npc") return 1;
            if (cat == "statue") return 2;
            if (cat == "door") return 3;
            return 4;
        };
        if (std::abs(l.dist - r.dist) > 210.0) {
            return l.dist < r.dist;
        }
        const int rl = rank(l.category);
        const int rr = rank(r.category);
        if (rl != rr) return rl < rr;
        return l.dist < r.dist;
    });

    if (items.size() > 28U) {
        items.resize(28U);
    }

    std::ostringstream out;
    out << '[';
    for (size_t i = 0; i < items.size(); ++i) {
        const auto& it = items[i];
        if (i > 0U) out << ',';
        out << "{\"form_id\":" << it.form_id
            << ",\"name\":\"" << json_escape_sight(it.name) << "\""
            << ",\"category\":\"" << json_escape_sight(it.category) << "\""
            << ",\"distance_m\":" << it.distance_m
            << ",\"direction_ru\":\"" << json_escape_sight(it.direction_ru) << "\""
            << ",\"is_crosshair\":" << (it.is_crosshair ? "true" : "false")
            << ",\"label\":\"" << json_escape_sight(it.label) << "\""
            << ",\"prompt_desc\":\"" << json_escape_sight(it.prompt_desc) << "\"}";
    }
    out << ']';
    return out.str();
}

}  // namespace skylive::skse
