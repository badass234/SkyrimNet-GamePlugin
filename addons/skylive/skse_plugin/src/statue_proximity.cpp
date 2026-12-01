#include "skylive_skse/statue_proximity.hpp"
#include "skylive/json.hpp"

#include <algorithm>
#include <array>
#include <cctype>
#include <filesystem>
#include <fstream>
#include <limits>
#include <map>
#include <sstream>
#include <utility>

namespace skylive::skse {

namespace {

std::string normalize_ascii_lower(std::string_view s) {
    std::string out;
    out.reserve(s.size());
    for (unsigned char ch : s) {
        if (ch == '\\') {
            out.push_back('/');
        } else {
            out.push_back(static_cast<char>(std::tolower(ch)));
        }
    }
    return out;
}

std::string trim_copy(std::string_view s) {
    size_t b = 0;
    while (b < s.size() && (s[b] == ' ' || s[b] == '\t' || s[b] == '\r' || s[b] == '\n')) {
        ++b;
    }
    size_t e = s.size();
    while (e > b && (s[e - 1] == ' ' || s[e - 1] == '\t' || s[e - 1] == '\r' || s[e - 1] == '\n')) {
        --e;
    }
    return std::string(s.substr(b, e - b));
}

std::string strip_yaml_quotes(std::string s) {
    s = trim_copy(s);
    if (s.size() >= 2 && ((s.front() == '"' && s.back() == '"') || (s.front() == '\'' && s.back() == '\''))) {
        return s.substr(1, s.size() - 2);
    }
    return s;
}

bool contains_any(std::string_view haystack, std::initializer_list<const char*> needles) {
    for (const char* needle : needles) {
        if (haystack.find(needle) != std::string_view::npos) {
            return true;
        }
    }
    return false;
}

struct SubstringMapping {
    const char* pattern;
    const char* deity_key;
};

constexpr std::array<SubstringMapping, 27> kExactModelMappings = {{
    {"statuetalos01", "talos"},
    {"whstatuetalos02", "talos"},
    {"psboss/statuettes/talos", "talos"},
    {"statuemara01", "mara"},
    {"psboss/statuettes/mara", "mara"},
    {"statuedibella", "dibella"},
    {"tg01dibellastatue", "dibella"},
    {"shrineofazura01", "azura"},
    {"psboss/statuettes/azura", "azura"},
    {"shrineofboethiah01", "boethiah"},
    {"shrineofhircine", "hircine"},
    {"malacathstatue01", "malacath"},
    {"shrinemehrunes01", "mehrunes_dagon"},
    {"mehrunesdagonaltar01", "mehrunes_dagon"},
    {"statueofmeridia01", "meridia"},
    {"psboss/statuettes/meridia", "meridia"},
    {"shrineofmolagbal01", "molag_bal"},
    {"altarofmolagbal01", "molag_bal"},
    {"statuenamira", "namira"},
    {"nocturnalstatue", "nocturnal"},
    {"nocturnalaltar01", "nocturnal"},
    {"clothes/nocturnal/statue.nif", "nocturnal"},
    {"psboss/statuettes/nocturnal", "nocturnal"},
    {"peyritepillar01", "peryite"},
    {"peryitepillar01", "peryite"},
    {"statuevaermina", "vaermina"},
    {"psboss/vaermina/vaermina.nif", "vaermina"},
}};

constexpr std::array<SubstringMapping, 4> kExtraExactMappings = {{
    {"statueofauriel", "auriel"},
    {"apohmshrine01", "hermaeus_mora"},
    {"apotentaclestatue01", "hermaeus_mora"},
    {"clavicusvileshrine", "clavicus_vile"},
}};

constexpr std::array<SubstringMapping, 34> kGenericDeityKeywords = {{
    {"akatosh", "akatosh"},
    {"arkay", "arkay"},
    {"dibella", "dibella"},
    {"julianos", "julianos"},
    {"kynareth", "kynareth"},
    {"mara", "mara"},
    {"stendarr", "stendarr"},
    {"talos", "talos"},
    {"zenithar", "zenithar"},
    {"azura", "azura"},
    {"boethiah", "boethiah"},
    {"clavicus", "clavicus_vile"},
    {"hermaeus", "hermaeus_mora"},
    {"hircine", "hircine"},
    {"jyggalag", "jyggalag"},
    {"malacath", "malacath"},
    {"mehrunes", "mehrunes_dagon"},
    {"dagon", "mehrunes_dagon"},
    {"mephala", "mephala"},
    {"meridia", "meridia"},
    {"molag", "molag_bal"},
    {"namira", "namira"},
    {"nocturnal", "nocturnal"},
    {"peryite", "peryite"},
    {"peyrite", "peryite"},
    {"sanguine", "sanguine"},
    {"sheogorath", "sheogorath"},
    {"vaermina", "vaermina"},
    {"auriel", "auriel"},
    {"shor", "shor"},
    {"sithis", "sithis"},
    {"magnus", "magnus"},
    {"yffre", "yffre"},
    {"jephre", "yffre"},
}};

}  // namespace

std::string classify_statue_deity_key(std::string_view model_path, std::string_view editor_id) {
    const std::string model = normalize_ascii_lower(model_path);
    const std::string edid = normalize_ascii_lower(editor_id);
    if (model.empty() && edid.empty()) {
        return {};
    }

    std::string combined;
    combined.reserve(model.size() + 1 + edid.size());
    combined.append(model);
    combined.push_back(' ');
    combined.append(edid);

    // Reject inventory/weapon/clothing items, plinth bases without the statue,
    // temple building shells, loadscreens, triggers, markers, and FX meshes.
    if (contains_any(combined, {
            "loadscreen",
            "weapons/",
            "armor/",
            "amuletsandrings",
            "clothes/monk",
            "clothes/aom",
            "statuetalosbase",
            "nocturnalbasin",
            "nocturnalschamber",
            "azurafloor",
            "azuralargefloor",
            "azurasphere",
            "azurastar",
            "sunpedestal",
            "rttempleofmara",
            "templetalos",
            "bowl",
            "platform",
            "banner",
            "signage",
            "roadsign",
            "marker",
            "trigger",
            "/art/",
            "art_",
            "swordglow",
            "crystalglow",
            "brokenstar",
            "da09meridiastatuefx",
            "shrinebase",
            "sshrine",
            "slggtrashrine",
            "mrkshrinedoorway"
        })) {
        return {};
    }

    for (const auto& entry : kExactModelMappings) {
        if (combined.find(entry.pattern) != std::string::npos) {
            return entry.deity_key;
        }
    }
    for (const auto& entry : kExtraExactMappings) {
        if (combined.find(entry.pattern) != std::string::npos) {
            return entry.deity_key;
        }
    }
    if (combined.find("sithis_scenery_circle") != std::string::npos) {
        return "sithis";
    }

    // Generic fallback for future modded statues (must visibly identify as a statue/shrine
    // and not as architectural masonry, puzzle/wayshrine statuary, or standing stones).
    if (!contains_any(combined, {"statue", "shrine"})) {
        return {};
    }
    if (contains_any(combined, {
            "floor",
            "wall",
            "roof",
            "door",
            "ruinsdragonstatue",
            "sovngardestatue",
            "magestatue",
            "statueysgramor",
            "statuefalmer",
            "gargoyle",
            "dwestatue",
            "powshrine",
            "doomstone",
            "wayshrine",
            "mqpathtohhshrine",
            "mrkblockstatue",
            "whouterwallstatue"
        })) {
        return {};
    }

    for (const auto& kw : kGenericDeityKeywords) {
        if (std::string_view(kw.pattern) == "shor") {
            size_t pos = 0;
            while ((pos = combined.find("shor", pos)) != std::string::npos) {
                const bool left_ok = (pos == 0) ||
                    !std::isalnum(static_cast<unsigned char>(combined[pos - 1]));
                const size_t end_pos = pos + 4U;
                const bool right_ok = (end_pos >= combined.size()) ||
                    !std::isalnum(static_cast<unsigned char>(combined[end_pos]));
                if (left_ok && right_ok) {
                    return kw.deity_key;
                }
                pos += 4U;
            }
            continue;
        }
        if (combined.find(kw.pattern) != std::string::npos) {
            return kw.deity_key;
        }
    }
    return {};
}

namespace {

struct ScannedEntityYaml {
    std::string deity_key;
    std::string entity_name;
    std::string filename;
};

std::string strip_yaml_inline_comment(std::string raw_val) {
    bool in_sq = false;
    bool in_dq = false;
    for (size_t i = 0; i < raw_val.size(); ++i) {
        const char ch = raw_val[i];
        if (ch == '\'' && !in_dq) {
            in_sq = !in_sq;
        } else if (ch == '"' && !in_sq) {
            in_dq = !in_dq;
        } else if (ch == '#' && !in_sq && !in_dq &&
                   (i == 0 || std::isspace(static_cast<unsigned char>(raw_val[i - 1])))) {
            return trim_copy(std::string_view(raw_val).substr(0, i));
        }
    }
    return trim_copy(raw_val);
}

bool is_system_deity_key(std::string_view deity_key) {
    return deity_key.empty() ||
           deity_key == "player_thoughts" ||
           deity_key == "system_voice" ||
           deity_key == "game_master" ||
           deity_key == "narrator";
}

std::vector<ScannedEntityYaml> scan_skyrimnet_virtual_entities_detailed(const std::string& entities_dir) {
    std::vector<ScannedEntityYaml> out;
    if (entities_dir.empty()) {
        return out;
    }

    std::error_code ec;
    const std::filesystem::path dir_path(entities_dir);
    if (!std::filesystem::exists(dir_path, ec) || !std::filesystem::is_directory(dir_path, ec)) {
        return out;
    }

    constexpr std::string_view kSuffix = ".entity.yaml";
    constexpr std::string_view kVirtualSuffix = "_virtual";

    for (const auto& entry : std::filesystem::directory_iterator(dir_path, ec)) {
        if (ec) break;
        if (!entry.is_regular_file(ec)) continue;
        const std::string fname = entry.path().filename().string();
        if (fname.size() <= kSuffix.size()) continue;
        if (fname.compare(fname.size() - kSuffix.size(), kSuffix.size(), kSuffix) != 0) continue;

        std::string deity_key = normalize_ascii_lower(
            std::string_view(fname).substr(0, fname.size() - kSuffix.size())
        );
        while (deity_key.size() > kVirtualSuffix.size() &&
               deity_key.compare(deity_key.size() - kVirtualSuffix.size(), kVirtualSuffix.size(), kVirtualSuffix) == 0) {
            deity_key.resize(deity_key.size() - kVirtualSuffix.size());
        }
        if (is_system_deity_key(deity_key)) {
            continue;
        }

        std::ifstream in(entry.path());
        if (!in.is_open()) continue;

        std::string entity_name;
        std::string conversation_mode;
        std::string line;
        while (std::getline(in, line)) {
            // Strip UTF-8 BOM if present on the first line
            if (line.size() >= 3 &&
                static_cast<unsigned char>(line[0]) == 0xEF &&
                static_cast<unsigned char>(line[1]) == 0xBB &&
                static_cast<unsigned char>(line[2]) == 0xBF) {
                line.erase(0, 3);
            }
            const bool is_top_level = !line.empty() && line[0] != ' ' && line[0] != '\t';
            const std::string trimmed = trim_copy(line);
            if (trimmed.empty() || trimmed[0] == '#') continue;
            if (!is_top_level) continue;

            constexpr std::string_view kEntityNameKey = "entityName:";
            constexpr std::string_view kConvModeKey = "conversationMode:";
            if (trimmed.size() > kEntityNameKey.size() &&
                trimmed.compare(0, kEntityNameKey.size(), kEntityNameKey) == 0) {
                entity_name = strip_yaml_quotes(strip_yaml_inline_comment(trimmed.substr(kEntityNameKey.size())));
            } else if (trimmed.size() > kConvModeKey.size() &&
                       trimmed.compare(0, kConvModeKey.size(), kConvModeKey) == 0) {
                conversation_mode = normalize_ascii_lower(
                    strip_yaml_quotes(strip_yaml_inline_comment(trimmed.substr(kConvModeKey.size())))
                );
            }
        }

        if (conversation_mode == "system") {
            continue;
        }
        if (!entity_name.empty()) {
            out.push_back(ScannedEntityYaml{std::move(deity_key), std::move(entity_name), fname});
        }
    }

    return out;
}

}  // namespace

std::unordered_map<std::string, std::string> scan_skyrimnet_virtual_entities(const std::string& entities_dir) {
    std::unordered_map<std::string, std::string> out;
    for (auto& item : scan_skyrimnet_virtual_entities_detailed(entities_dir)) {
        out[std::move(item.deity_key)] = std::move(item.entity_name);
    }
    return out;
}

std::unordered_map<std::string, std::string> scan_skyrimnet_virtual_entity_files(const std::string& entities_dir) {
    std::unordered_map<std::string, std::string> out;
    for (auto& item : scan_skyrimnet_virtual_entities_detailed(entities_dir)) {
        out[std::move(item.deity_key)] = std::move(item.filename);
    }
    return out;
}

std::string derive_skyrimnet_content_registry_path(const std::string& entities_dir) {
    if (entities_dir.empty()) {
        return {};
    }
    std::filesystem::path p(entities_dir);
    p = p.lexically_normal();
    while (p.filename().empty() && p.has_parent_path() && p != p.parent_path()) {
        p = p.parent_path();
    }
    if (normalize_ascii_lower(p.filename().string()) == "entities" && p.has_parent_path()) {
        auto parent = p.parent_path();
        if (normalize_ascii_lower(parent.filename().string()) == "overlay" && parent.has_parent_path()) {
            return (parent.parent_path() / "content-registry.json").string();
        }
        return (parent / "content-registry.json").string();
    }
    if (p.has_parent_path() && p.parent_path().has_parent_path()) {
        return (p.parent_path().parent_path() / "content-registry.json").string();
    }
    return {};
}

size_t sanitize_skyrimnet_content_registry(
    const std::string& registry_json_path,
    const std::string& entities_dir
) {
    if (registry_json_path.empty() || entities_dir.empty()) {
        return 0;
    }

    std::error_code ec;
    const std::filesystem::path reg_path(registry_json_path);
    if (!std::filesystem::exists(reg_path, ec) || !std::filesystem::is_regular_file(reg_path, ec)) {
        return 0;
    }

    const auto scanned_files = scan_skyrimnet_virtual_entity_files(entities_dir);
    if (scanned_files.empty()) {
        return 0;
    }

    std::unordered_set<std::string> statue_item_paths_lower;
    statue_item_paths_lower.reserve(scanned_files.size());
    for (const auto& [_, fname] : scanned_files) {
        statue_item_paths_lower.insert("entities/" + normalize_ascii_lower(fname));
    }

    std::string raw_json;
    {
        std::ifstream ifs(reg_path, std::ios::binary);
        if (!ifs) {
            return 0;
        }
        std::ostringstream oss;
        oss << ifs.rdbuf();
        raw_json = oss.str();
    }
    if (raw_json.size() >= 3 &&
        static_cast<unsigned char>(raw_json[0]) == 0xEF &&
        static_cast<unsigned char>(raw_json[1]) == 0xBB &&
        static_cast<unsigned char>(raw_json[2]) == 0xBF) {
        raw_json.erase(0, 3);
    }

    skylive::JsonValue root;
    try {
        root = skylive::JsonValue::parse(raw_json);
    } catch (...) {
        return 0;
    }
    if (!root.is_object()) {
        return 0;
    }

    auto& root_obj = root.as_object_mut();
    auto items_it = root_obj.find("items");
    if (items_it == root_obj.end() || !items_it->second.is_object()) {
        return 0;
    }

    auto& items_obj = items_it->second.as_object_mut();
    size_t removed = 0;
    for (auto it = items_obj.begin(); it != items_obj.end(); ) {
        const std::string key_low = normalize_ascii_lower(it->first);
        if (statue_item_paths_lower.contains(key_low) &&
            it->second.is_string() &&
            normalize_ascii_lower(it->second.as_string()) == "enabled") {
            it = items_obj.erase(it);
            ++removed;
        } else {
            ++it;
        }
    }

    if (removed == 0) {
        return 0;
    }

    const std::string serialized = root.dump(2) + "\n";
    const std::filesystem::path tmp_path = reg_path.string() + ".skylive.tmp";
    {
        std::ofstream ofs(tmp_path, std::ios::binary | std::ios::trunc);
        if (!ofs) {
            return 0;
        }
        ofs.write(serialized.data(), static_cast<std::streamsize>(serialized.size()));
        ofs.flush();
        if (!ofs) {
            std::filesystem::remove(tmp_path, ec);
            return 0;
        }
    }

    std::filesystem::rename(tmp_path, reg_path, ec);
    if (ec) {
        // Fallback for filesystems where rename over existing target fails
        std::error_code ec2;
        std::filesystem::copy_file(tmp_path, reg_path, std::filesystem::copy_options::overwrite_existing, ec2);
        std::filesystem::remove(tmp_path, ec);
        if (ec2) {
            return 0;
        }
    }
    return removed;
}

bool parse_skyrimnet_active_virtual_npc_names(
    std::string_view json_text,
    std::vector<std::string>& out_names
) {
    out_names.clear();
    if (json_text.size() >= 3 &&
        static_cast<unsigned char>(json_text[0]) == 0xEF &&
        static_cast<unsigned char>(json_text[1]) == 0xBB &&
        static_cast<unsigned char>(json_text[2]) == 0xBF) {
        json_text.remove_prefix(3);
    }

    skylive::JsonValue root;
    try {
        root = skylive::JsonValue::parse(json_text);
    } catch (...) {
        return false;
    }
    if (!root.is_array()) {
        return false;
    }

    for (const auto& entry : root.as_array()) {
        if (!entry.is_object()) {
            continue;
        }
        std::string name = entry.get_string("name");
        if (!name.empty()) {
            out_names.push_back(std::move(name));
        }
    }
    return true;
}

void StatueProximityTracker::configure(
    double enter_radius,
    double exit_radius,
    std::unordered_map<std::string, std::string> deity_to_entity_name
) {
    enter_radius_ = std::max(1.0, enter_radius);
    exit_radius_ = std::max(enter_radius_, exit_radius);
    deity_to_entity_ = std::move(deity_to_entity_name);
    active_deity_keys_.clear();
    held_deity_keys_.clear();
    pending_disable_keys_.clear();
    pending_enable_keys_.clear();
    enable_exhausted_keys_.clear();
    disable_backoff_pumps_.clear();
    in_flight_.clear();
    retry_counts_.clear();
}

void StatueProximityTracker::ensure_entity_mapping(const std::string& deity_key, const std::string& entity_name) {
    if (deity_key.empty() || entity_name.empty()) {
        return;
    }
    deity_to_entity_.try_emplace(deity_key, entity_name);
}

void StatueProximityTracker::set_external_hold_deity(const std::string& deity_key, bool held) {
    if (deity_key.empty()) {
        return;
    }
    if (held) {
        held_deity_keys_.insert(deity_key);
        pending_disable_keys_.erase(deity_key);
        enable_exhausted_keys_.erase(deity_key);
        retry_counts_.erase(deity_key);
        if (deity_to_entity_.contains(deity_key)) {
            active_deity_keys_.insert(deity_key);
        }
    } else {
        held_deity_keys_.erase(deity_key);
    }
}

void StatueProximityTracker::set_entity_map(std::unordered_map<std::string, std::string> deity_to_entity_name) {
    deity_to_entity_ = std::move(deity_to_entity_name);
    auto prune_set = [&](std::unordered_set<std::string>& s) {
        for (auto it = s.begin(); it != s.end(); ) {
            if (!deity_to_entity_.contains(*it)) {
                it = s.erase(it);
            } else {
                ++it;
            }
        }
    };
    prune_set(held_deity_keys_);
    prune_set(pending_disable_keys_);
    prune_set(pending_enable_keys_);
    prune_set(enable_exhausted_keys_);
    for (auto it = in_flight_.begin(); it != in_flight_.end(); ) {
        if (!deity_to_entity_.contains(it->first)) {
            it = in_flight_.erase(it);
        } else {
            ++it;
        }
    }
    for (auto it = retry_counts_.begin(); it != retry_counts_.end(); ) {
        if (!deity_to_entity_.contains(it->first)) {
            it = retry_counts_.erase(it);
        } else {
            ++it;
        }
    }
}

std::string StatueProximityTracker::find_deity_key_by_entity_name(std::string_view entity_name) const {
    if (entity_name.empty()) {
        return {};
    }
    for (const auto& [key, name] : deity_to_entity_) {
        if (name == entity_name) {
            return key;
        }
    }
    const std::string target_low = normalize_ascii_lower(entity_name);
    for (const auto& [key, name] : deity_to_entity_) {
        if (normalize_ascii_lower(name) == target_low) {
            return key;
        }
    }
    return {};
}

void StatueProximityTracker::reconcile_startup_active_entities(
    const std::vector<std::string>& currently_enabled_entity_names,
    const std::vector<NearbyStatueSample>& nearby
) {
    std::map<std::string, double> min_dist_by_key;
    for (const auto& s : nearby) {
        if (s.deity_key.empty()) continue;
        auto it = min_dist_by_key.find(s.deity_key);
        if (it == min_dist_by_key.end()) {
            min_dist_by_key.emplace(s.deity_key, s.surface_distance);
        } else if (s.surface_distance < it->second) {
            it->second = s.surface_distance;
        }
    }

    for (const auto& entity_name : currently_enabled_entity_names) {
        const std::string key = find_deity_key_by_entity_name(entity_name);
        if (key.empty()) {
            continue;
        }
        auto it = min_dist_by_key.find(key);
        if (held_deity_keys_.contains(key) ||
            (it != min_dist_by_key.end() && it->second <= enter_radius_)) {
            // Already enabled in SkyrimNet and externally held or player is within enter_radius:
            // adopt as active directly with zero Papyrus toggle!
            active_deity_keys_.insert(key);
            pending_disable_keys_.erase(key);
            pending_enable_keys_.erase(key);
            enable_exhausted_keys_.erase(key);
            retry_counts_.erase(key);
        } else if (!active_deity_keys_.contains(key)) {
            pending_disable_keys_.insert(key);
        }
    }
}

std::vector<VirtualNpcToggleCommand> StatueProximityTracker::update(
    const std::vector<NearbyStatueSample>& nearby,
    size_t max_disables_per_pump
) {
    std::vector<VirtualNpcToggleCommand> cmds;
    if (deity_to_entity_.empty() &&
        active_deity_keys_.empty() &&
        pending_disable_keys_.empty() &&
        pending_enable_keys_.empty() &&
        in_flight_.empty()) {
        return cmds;
    }

    // Expire any stale in-flight Papyrus toggles whose callbacks never returned
    std::vector<std::pair<std::string, bool>> timed_out;
    for (auto it = in_flight_.begin(); it != in_flight_.end(); ) {
        if (++it->second.pumps_waited >= kDefaultInFlightTimeoutPumps) {
            timed_out.emplace_back(it->first, it->second.target_enabled);
            it = in_flight_.erase(it);
        } else {
            ++it;
        }
    }
    for (const auto& [tkey, was_enable] : timed_out) {
        if (was_enable) {
            if (active_deity_keys_.contains(tkey)) {
                mark_toggle_failed(tkey, true);
            }
        } else {
            if (!active_deity_keys_.contains(tkey)) {
                mark_toggle_failed(tkey, false);
            }
        }
    }

    std::map<std::string, double> min_dist_by_key;
    for (const auto& s : nearby) {
        if (s.deity_key.empty()) continue;
        auto it = min_dist_by_key.find(s.deity_key);
        if (it == min_dist_by_key.end()) {
            min_dist_by_key.emplace(s.deity_key, s.surface_distance);
        } else if (s.surface_distance < it->second) {
            it->second = s.surface_distance;
        }
    }

    // Reset enable-exhaustion once the player leaves exit_radius so approaching again retries cleanly
    for (auto it = enable_exhausted_keys_.begin(); it != enable_exhausted_keys_.end(); ) {
        auto dit = min_dist_by_key.find(*it);
        if (dit == min_dist_by_key.end() || dit->second > exit_radius_) {
            retry_counts_.erase(*it);
            it = enable_exhausted_keys_.erase(it);
        } else {
            ++it;
        }
    }

    // Proximity exits -> transition desired state from active to pending disable
    std::vector<std::string> exited_keys;
    for (const auto& active_key : active_deity_keys_) {
        if (held_deity_keys_.contains(active_key)) {
            continue;
        }
        auto it = min_dist_by_key.find(active_key);
        if (it == min_dist_by_key.end() || it->second > exit_radius_) {
            exited_keys.push_back(active_key);
        }
    }
    for (const auto& key : exited_keys) {
        active_deity_keys_.erase(key);
        pending_enable_keys_.erase(key);
        retry_counts_.erase(key);
        pending_disable_keys_.insert(key);
    }

    // Proximity entries -> transition desired state to active + pending enable
    // (also cancels any pending startup/retry disable to avoid a same-frame disable/enable race)
    for (const auto& [key, min_dist] : min_dist_by_key) {
        if (min_dist <= enter_radius_ &&
            deity_to_entity_.contains(key) &&
            !active_deity_keys_.contains(key) &&
            !enable_exhausted_keys_.contains(key)) {
            active_deity_keys_.insert(key);
            pending_disable_keys_.erase(key);
            pending_enable_keys_.insert(key);
        }
    }

    // Tick disable retry backoff counters
    for (auto it = disable_backoff_pumps_.begin(); it != disable_backoff_pumps_.end(); ) {
        if (it->second <= 1U) {
            it = disable_backoff_pumps_.erase(it);
        } else {
            --(it->second);
            ++it;
        }
    }

    // Emit disables deterministically, skipping any deity with an in-flight toggle, external hold, or backoff
    std::vector<std::string> disable_candidates;
    disable_candidates.reserve(pending_disable_keys_.size());
    for (const auto& key : pending_disable_keys_) {
        if (active_deity_keys_.contains(key) ||
            held_deity_keys_.contains(key) ||
            in_flight_.contains(key) ||
            disable_backoff_pumps_.contains(key)) {
            continue;
        }
        disable_candidates.push_back(key);
    }
    std::sort(disable_candidates.begin(), disable_candidates.end());
    if (max_disables_per_pump > 0 && disable_candidates.size() > max_disables_per_pump) {
        disable_candidates.resize(max_disables_per_pump);
    }
    for (const auto& key : disable_candidates) {
        pending_disable_keys_.erase(key);
        if (auto eit = deity_to_entity_.find(key); eit != deity_to_entity_.end()) {
            cmds.push_back(VirtualNpcToggleCommand{key, eit->second, false});
        }
    }

    // Emit enables deterministically, skipping any deity with an in-flight toggle
    std::vector<std::string> enable_candidates;
    enable_candidates.reserve(pending_enable_keys_.size());
    for (const auto& key : pending_enable_keys_) {
        if (!active_deity_keys_.contains(key) || in_flight_.contains(key)) {
            continue;
        }
        enable_candidates.push_back(key);
    }
    std::sort(enable_candidates.begin(), enable_candidates.end());
    for (const auto& key : enable_candidates) {
        pending_enable_keys_.erase(key);
        if (auto eit = deity_to_entity_.find(key); eit != deity_to_entity_.end()) {
            cmds.push_back(VirtualNpcToggleCommand{key, eit->second, true});
        }
    }

    return cmds;
}

std::vector<VirtualNpcToggleCommand> StatueProximityTracker::reset() {
    std::vector<VirtualNpcToggleCommand> cmds;
    held_deity_keys_.clear();
    pending_disable_keys_.clear();
    pending_enable_keys_.clear();
    enable_exhausted_keys_.clear();
    disable_backoff_pumps_.clear();
    in_flight_.clear();
    retry_counts_.clear();
    if (active_deity_keys_.empty()) {
        return cmds;
    }

    std::vector<std::string> active_sorted(active_deity_keys_.begin(), active_deity_keys_.end());
    std::sort(active_sorted.begin(), active_sorted.end());
    active_deity_keys_.clear();

    for (const auto& key : active_sorted) {
        if (auto eit = deity_to_entity_.find(key); eit != deity_to_entity_.end()) {
            cmds.push_back(VirtualNpcToggleCommand{key, eit->second, false});
        }
    }
    return cmds;
}

std::vector<VirtualNpcToggleCommand> StatueProximityTracker::disable_all_known() {
    std::vector<VirtualNpcToggleCommand> cmds;
    active_deity_keys_.clear();
    held_deity_keys_.clear();
    pending_disable_keys_.clear();
    pending_enable_keys_.clear();
    enable_exhausted_keys_.clear();
    disable_backoff_pumps_.clear();
    in_flight_.clear();
    retry_counts_.clear();
    if (deity_to_entity_.empty()) {
        return cmds;
    }

    std::vector<std::string> all_keys;
    all_keys.reserve(deity_to_entity_.size());
    for (const auto& [key, _] : deity_to_entity_) {
        all_keys.push_back(key);
    }
    std::sort(all_keys.begin(), all_keys.end());

    cmds.reserve(all_keys.size());
    for (const auto& key : all_keys) {
        cmds.push_back(VirtualNpcToggleCommand{key, deity_to_entity_.at(key), false});
    }
    return cmds;
}

void StatueProximityTracker::mark_pending_disable(const std::string& deity_key) {
    if (deity_key.empty() || !deity_to_entity_.contains(deity_key)) {
        return;
    }
    if (!active_deity_keys_.contains(deity_key) && !held_deity_keys_.contains(deity_key)) {
        pending_disable_keys_.insert(deity_key);
    }
}

void StatueProximityTracker::mark_toggle_dispatched(const std::string& deity_key, bool enable) {
    if (!async_outcomes_enabled_ || deity_key.empty() || !deity_to_entity_.contains(deity_key)) {
        return;
    }
    in_flight_[deity_key] = InFlightToggle{enable, 0U};
}

void StatueProximityTracker::record_toggle_outcome(
    const VirtualNpcToggleOutcome& outcome,
    uint32_t max_retries
) {
    const std::string key = find_deity_key_by_entity_name(outcome.entity_name);
    if (key.empty()) {
        return;
    }
    in_flight_.erase(key);

    if (outcome.succeeded) {
        retry_counts_.erase(key);
        enable_exhausted_keys_.erase(key);
        disable_backoff_pumps_.erase(key);
        // Reconcile the actually applied state against our current desired state:
        // if an out-of-order or pre-transition callback left SkyrimNet in the wrong
        // state (e.g. Enable finished after the player already walked away), schedule
        // the correcting toggle immediately on the next update().
        const bool desired_active = active_deity_keys_.contains(key) || held_deity_keys_.contains(key);
        if (outcome.enabled && !desired_active) {
            pending_disable_keys_.insert(key);
        } else if (!outcome.enabled && desired_active) {
            pending_enable_keys_.insert(key);
        }
        return;
    }

    // Failure: only count retries if the failed operation still matches current desired state
    const bool desired_active = active_deity_keys_.contains(key) || held_deity_keys_.contains(key);
    if (outcome.enabled) {
        if (desired_active) {
            mark_toggle_failed(key, true, max_retries);
        }
    } else {
        if (!desired_active) {
            mark_toggle_failed(key, false, max_retries);
        }
    }
}

void StatueProximityTracker::mark_toggle_failed(
    const std::string& deity_key,
    bool attempted_enable,
    uint32_t max_retries
) {
    if (deity_key.empty() || !deity_to_entity_.contains(deity_key)) {
        return;
    }
    in_flight_.erase(deity_key);
    const uint32_t count = ++retry_counts_[deity_key];
    if (attempted_enable) {
        // Always roll back active state on Enable failure, even when retry cap is reached,
        // so active_deity_keys_ never falsely claims an un-enabled goddess is active.
        active_deity_keys_.erase(deity_key);
        pending_enable_keys_.erase(deity_key);
        if (count > max_retries) {
            enable_exhausted_keys_.insert(deity_key);
        }
    } else {
        if (!active_deity_keys_.contains(deity_key) && !held_deity_keys_.contains(deity_key)) {
            pending_disable_keys_.insert(deity_key);
            if (count > max_retries) {
                disable_backoff_pumps_[deity_key] = 32U;
            }
        }
    }
}

void StatueProximityTracker::mark_toggle_failed_by_entity_name(
    const std::string& entity_name,
    bool attempted_enable,
    uint32_t max_retries
) {
    const std::string key = find_deity_key_by_entity_name(entity_name);
    if (!key.empty()) {
        mark_toggle_failed(key, attempted_enable, max_retries);
    }
}

void StatueProximityTracker::mark_toggle_succeeded_by_entity_name(
    const std::string& entity_name,
    bool applied_enabled
) {
    record_toggle_outcome(VirtualNpcToggleOutcome{entity_name, applied_enabled, true});
}

void StatueProximityTracker::mark_toggle_succeeded_by_entity_name(const std::string& entity_name) {
    const std::string key = find_deity_key_by_entity_name(entity_name);
    if (!key.empty()) {
        in_flight_.erase(key);
        retry_counts_.erase(key);
        enable_exhausted_keys_.erase(key);
    }
}

bool StatueProximityTracker::is_active(const std::string& deity_key) const {
    return active_deity_keys_.contains(deity_key);
}

}  // namespace skylive::skse
