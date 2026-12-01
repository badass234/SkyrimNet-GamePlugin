#include "skylive_skse/bridge_config.hpp"
#include "skylive/json.hpp"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <filesystem>
#include <format>
#include <fstream>
#include <stdexcept>
#include <string>

namespace skylive::skse {

namespace {

std::string trim(std::string_view sv) {
    size_t b = 0;
    while (b < sv.size() && std::isspace(static_cast<unsigned char>(sv[b]))) ++b;
    size_t e = sv.size();
    while (e > b && std::isspace(static_cast<unsigned char>(sv[e - 1]))) --e;
    return std::string(sv.substr(b, e - b));
}

bool ascii_iequals(std::string_view a, std::string_view b) {
    if (a.size() != b.size()) return false;
    for (size_t i = 0; i < a.size(); ++i) {
        if (std::tolower(static_cast<unsigned char>(a[i])) !=
            std::tolower(static_cast<unsigned char>(b[i]))) {
            return false;
        }
    }
    return true;
}

std::string normalize_plugin_case(std::string_view raw, std::string_view sandbox_plugin) {
    std::string s = trim(raw);
    if (ascii_iequals(s, "skylive_sandbox.esp") || ascii_iequals(s, "skylivesandbox.esp")) {
        return std::string(sandbox_plugin);
    }
    if (ascii_iequals(s, "skyrim.esm")) return "Skyrim.esm";
    if (ascii_iequals(s, "update.esm")) return "Update.esm";
    if (ascii_iequals(s, "dawnguard.esm")) return "Dawnguard.esm";
    if (ascii_iequals(s, "hearthfires.esm")) return "HearthFires.esm";
    if (ascii_iequals(s, "dragonborn.esm")) return "Dragonborn.esm";
    if (ascii_iequals(s, "3dnpc.esp")) return "3DNPC.esp";
    if (ascii_iequals(s, "wintersun - faiths of skyrim.esp")) return "Wintersun - Faiths of Skyrim.esp";
    return s;
}

std::string derive_patron_hints_from_event_log(std::string_view event_log_path) {
    if (event_log_path.empty()) {
        return {};
    }
    const std::filesystem::path p(event_log_path);
    const auto parent = p.parent_path();
    if (parent.empty()) {
        return "patron_runtime_hints.json";
    }
    return (parent / "patron_runtime_hints.json").string();
}

uint32_t parse_hex_u32(std::string_view sv) {
    std::string t = trim(sv);
    if (t.rfind("0x", 0) == 0 || t.rfind("0X", 0) == 0) {
        t = t.substr(2);
    }
    if (t.empty()) return 0;
    try {
        const unsigned long raw = std::stoul(t, nullptr, 16);
        const uint32_t val = static_cast<uint32_t>(raw);
        if ((val >> 24U) == 0xFEU) {
            return val & 0x00000FFFU;
        }
        return val & 0x00FFFFFFU;
    } catch (...) {
        return 0;
    }
}

std::string strip_ini_comment(std::string_view line) {
    bool in_quotes = false;
    for (size_t i = 0; i < line.size(); ++i) {
        const char ch = line[i];
        if (ch == '"') {
            in_quotes = !in_quotes;
        } else if (!in_quotes && (ch == ';' || ch == '#')) {
            if (i == 0 || std::isspace(static_cast<unsigned char>(line[i - 1]))) {
                return std::string(line.substr(0, i));
            }
        }
    }
    return std::string(line);
}

bool try_parse_double(std::string_view sv, double& out) {
    try {
        std::string s = trim(sv);
        if (s.empty()) return false;
        size_t pos = 0;
        const double val = std::stod(s, &pos);
        if (pos != s.size() || !std::isfinite(val)) return false;
        out = val;
        return true;
    } catch (...) {
        return false;
    }
}

bool try_parse_u32(std::string_view sv, uint32_t& out) {
    try {
        std::string s = trim(sv);
        if (s.empty() || s.front() == '-') return false;
        size_t pos = 0;
        const unsigned long val = std::stoul(s, &pos, 10);
        if (pos != s.size()) return false;
        out = static_cast<uint32_t>(val);
        return true;
    } catch (...) {
        return false;
    }
}

std::string unquote_yaml(std::string_view sv) {
    std::string s = trim(sv);
    if (s.size() >= 2 &&
        ((s.front() == '"' && s.back() == '"') || (s.front() == '\'' && s.back() == '\''))) {
        return s.substr(1, s.size() - 2);
    }
    return s;
}

}  // namespace

std::string EngineFormKey::to_string() const {
    return std::format("{}:{:06X}", plugin, local_id & 0x00FFFFFFU);
}

bool EngineFormKey::operator==(const EngineFormKey& other) const {
    return local_id == other.local_id && ascii_iequals(plugin, other.plugin);
}

EngineFormKey EngineFormKey::parse(std::string_view text, std::string_view sandbox_plugin) {
    EngineFormKey out;
    size_t colon = text.find(':');
    if (colon == std::string_view::npos) {
        colon = text.find('|');
    }
    if (colon == std::string_view::npos) {
        out.local_id = parse_hex_u32(text);
        return out;
    }
    out.plugin = normalize_plugin_case(text.substr(0, colon), sandbox_plugin);
    out.local_id = parse_hex_u32(text.substr(colon + 1));
    return out;
}

BridgeConfig load_bridge_config_ini(const std::string& ini_path) {
    BridgeConfig cfg;
    std::ifstream ifs(ini_path);
    if (!ifs) {
        throw std::runtime_error("Cannot open SkyLiveSKSE INI: " + ini_path);
    }
    std::string line;
    bool first_line = true;
    while (std::getline(ifs, line)) {
        if (first_line) {
            first_line = false;
            if (line.size() >= 3 &&
                static_cast<unsigned char>(line[0]) == 0xEF &&
                static_cast<unsigned char>(line[1]) == 0xBB &&
                static_cast<unsigned char>(line[2]) == 0xBF) {
                line.erase(0, 3);
            }
        }
        line = strip_ini_comment(line);
        std::string s = trim(line);
        if (s.empty() || s.front() == '[') continue;
        size_t eq = s.find('=');
        if (eq == std::string::npos) continue;
        std::string k = trim(std::string_view(s).substr(0, eq));
        std::string v = trim(std::string_view(s).substr(eq + 1));

        double dval = 0.0;
        uint32_t uval = 0;
        if (k == "sDataDir") cfg.data_dir = v;
        else if (k == "sConfigDir") cfg.config_dir = v;
        else if (k == "sWorldgenSklvPath") cfg.worldgen_sklv_path = v;
        else if (k == "sSandboxManifestPath") cfg.sandbox_manifest_path = v;
        else if (k == "sRuntimeEventLogPath") cfg.runtime_event_log_path = v;
        else if (k == "sLiveStateJsonPath") cfg.live_state_json_path = v;
        else if (k == "fOnlineRadius" && try_parse_double(v, dval)) {
            cfg.online_radius = std::max(512.0, dval);
        }
        else if (k == "fOfflineRadius" && try_parse_double(v, dval)) {
            cfg.offline_radius = std::max(512.0, dval);
        }
        else if (k == "fTimeScale" && try_parse_double(v, dval)) {
            cfg.time_scale = (dval <= 0.0) ? 0.0 : std::clamp(dval, 1.0, 100.0);
        }
        else if (k == "uMaxMaterializationsPerPump" && try_parse_u32(v, uval)) {
            cfg.max_materializations_per_pump = std::max<uint32_t>(1U, uval);
        }
        else if (k == "uMaxTicksPerPump" && try_parse_u32(v, uval)) {
            cfg.max_ticks_per_pump = std::max<uint32_t>(1U, uval);
        }
        else if (k == "uWorkerPollMs" && try_parse_u32(v, uval)) {
            cfg.worker_poll_ms = std::clamp<uint32_t>(uval, 25U, 10000U);
        }
        else if (k == "uLiveStateExportIntervalTicks" && try_parse_u32(v, uval)) {
            cfg.live_state_export_interval_ticks = std::max<uint32_t>(1U, uval);
        }
        else if (k == "bEnableHudNotifications") cfg.enable_hud_notifications = (v == "1" || ascii_iequals(v, "true"));
        else if (k == "bEnableStatueProximity") cfg.enable_statue_proximity = (v == "1" || ascii_iequals(v, "true"));
        else if (k == "fStatueProximityRadius" && try_parse_double(v, dval)) {
            cfg.statue_proximity_radius = std::clamp(dval, 35.0, 2048.0);
        }
        else if (k == "fStatueExitRadius" && try_parse_double(v, dval)) {
            cfg.statue_exit_radius = std::clamp(dval, 35.0, 4096.0);
        }
        else if (k == "sSkyrimNetEntitiesDir") cfg.skyrimnet_entities_dir = v;
        else if (k == "bEnablePatronVoice") cfg.enable_patron_voice = (v == "1" || ascii_iequals(v, "true"));
        else if (k == "bAllowInitOnExistingSave") cfg.allow_init_on_existing_save = (v == "1" || ascii_iequals(v, "true"));
        else if (k == "fPatronSolitudeRadius" && try_parse_double(v, dval)) {
            cfg.patron_solitude_radius = std::clamp(dval, 100.0, 10000.0);
        }
        else if (k == "fPatronInterruptNpcRadius" && try_parse_double(v, dval)) {
            cfg.patron_interrupt_npc_radius = std::clamp(dval, 50.0, 10000.0);
        }
        else if (k == "uPatronWhisperMinMinutes" && try_parse_u32(v, uval)) {
            cfg.patron_whisper_min_minutes = std::max<uint32_t>(1U, uval);
        }
        else if (k == "uPatronWhisperMaxMinutes" && try_parse_u32(v, uval)) {
            cfg.patron_whisper_max_minutes = std::max<uint32_t>(1U, uval);
        }
        else if (k == "uPatronAnchorCooldownMinutes" && try_parse_u32(v, uval)) {
            cfg.patron_anchor_cooldown_minutes = uval;
        }
        else if (k == "uPatronDialogWindowSeconds" && try_parse_u32(v, uval)) {
            cfg.patron_dialog_window_seconds = std::max<uint32_t>(1U, uval);
        }
        else if (k == "uPatronWintersunGraceSeconds" && try_parse_u32(v, uval)) {
            cfg.patron_wintersun_grace_seconds = uval;
        }
        else if (k == "bPatronAnswerSolitudeSpeech") {
            cfg.patron_answer_solitude_speech = (v == "1" || ascii_iequals(v, "true"));
        }
        else if (k == "sPatronEffectNormal") cfg.patron_effect_normal = v;
        else if (k == "sPatronEffectApostate") cfg.patron_effect_apostate = v;
        else if (k == "sPatronHintsJsonPath") cfg.patron_hints_json_path = v;
    }
    if (cfg.offline_radius <= cfg.online_radius) {
        cfg.offline_radius = cfg.online_radius * 1.25;
    }
    cfg.statue_exit_radius = std::max(cfg.statue_exit_radius, cfg.statue_proximity_radius);
    cfg.patron_whisper_max_minutes = std::max(cfg.patron_whisper_max_minutes, cfg.patron_whisper_min_minutes);
    if (cfg.patron_hints_json_path.empty() && !cfg.runtime_event_log_path.empty()) {
        cfg.patron_hints_json_path = derive_patron_hints_from_event_log(cfg.runtime_event_log_path);
        cfg.patron_hints_auto_default_ = cfg.patron_hints_json_path;
    }
    return cfg;
}

std::string BridgeConfig::effective_patron_hints_json_path() const {
    if (!patron_hints_json_path.empty() && patron_hints_json_path != patron_hints_auto_default_) {
        return patron_hints_json_path;
    }
    return derive_patron_hints_from_event_log(runtime_event_log_path);
}

std::string derive_skyrimnet_skylive_settings_yaml_path(const BridgeConfig& cfg) {
    if (!cfg.skyrimnet_entities_dir.empty()) {
        std::filesystem::path p = std::filesystem::path(cfg.skyrimnet_entities_dir).lexically_normal();
        if (p.filename().empty()) {
            p = p.parent_path();
        }
        // Expected .../SkyrimNet/overlay/entities -> .../SkyrimNet
        if (p.filename() == "entities") {
            p = p.parent_path();
            if (p.filename() == "overlay") {
                p = p.parent_path();
            }
            if (!p.empty()) {
                return (p / "config" / "plugins" / "SkyLive" / "settings.yaml").string();
            }
        }
    }
    return "Data/SKSE/Plugins/SkyrimNet/config/plugins/SkyLive/settings.yaml";
}

bool apply_skyrimnet_skylive_settings_yaml(const std::string& settings_yaml_path, BridgeConfig& cfg) {
    if (settings_yaml_path.empty()) {
        return false;
    }
    std::ifstream ifs(settings_yaml_path);
    if (!ifs) {
        return false;
    }

    std::string section;
    std::string line;
    bool first_line = true;
    bool any_applied = false;
    while (std::getline(ifs, line)) {
        if (first_line) {
            first_line = false;
            if (line.size() >= 3 &&
                static_cast<unsigned char>(line[0]) == 0xEF &&
                static_cast<unsigned char>(line[1]) == 0xBB &&
                static_cast<unsigned char>(line[2]) == 0xBF) {
                line.erase(0, 3);
            }
        }
        // Strip inline # comments (outside quotes)
        bool in_sq = false;
        bool in_dq = false;
        for (size_t i = 0; i < line.size(); ++i) {
            const char ch = line[i];
            if (ch == '\'' && !in_dq) in_sq = !in_sq;
            else if (ch == '"' && !in_sq) in_dq = !in_dq;
            else if (ch == '#' && !in_sq && !in_dq &&
                     (i == 0 || std::isspace(static_cast<unsigned char>(line[i - 1])))) {
                line.resize(i);
                break;
            }
        }

        size_t indent = 0;
        while (indent < line.size() && (line[indent] == ' ' || line[indent] == '\t')) {
            ++indent;
        }
        std::string trimmed = trim(std::string_view(line).substr(indent));
        if (trimmed.empty()) {
            continue;
        }
        const size_t colon = trimmed.find(':');
        if (colon == std::string::npos) {
            continue;
        }
        std::string key = unquote_yaml(std::string_view(trimmed).substr(0, colon));
        std::string val = unquote_yaml(std::string_view(trimmed).substr(colon + 1));

        if (indent == 0 && val.empty()) {
            section = key;
            continue;
        }
        std::string full_key = key;
        if (indent > 0 && !section.empty() && key.find('.') == std::string::npos) {
            full_key = section + "." + key;
        }

        auto parse_bool_val = [&](bool& dst) {
            if (ascii_iequals(val, "true") || val == "1" || ascii_iequals(val, "yes") || ascii_iequals(val, "on")) {
                dst = true;
                any_applied = true;
            } else if (ascii_iequals(val, "false") || val == "0" || ascii_iequals(val, "no") || ascii_iequals(val, "off")) {
                dst = false;
                any_applied = true;
            }
        };

        uint32_t uval = 0;
        double dval = 0.0;
        if (full_key == "patron_voice.enabled" || (section == "patron_voice" && key == "enabled")) {
            parse_bool_val(cfg.enable_patron_voice);
        } else if (full_key == "patron_voice.answer_solitude_speech" ||
                   (section == "patron_voice" && key == "answer_solitude_speech")) {
            parse_bool_val(cfg.patron_answer_solitude_speech);
        } else if (full_key == "patron_voice.whisper_min_minutes" ||
                   (section == "patron_voice" && key == "whisper_min_minutes")) {
            if (try_parse_u32(val, uval) || (try_parse_double(val, dval) && dval >= 0.0)) {
                const uint32_t v = try_parse_u32(val, uval) ? uval : static_cast<uint32_t>(std::lround(dval));
                cfg.patron_whisper_min_minutes = std::clamp<uint32_t>(v, 1U, 1440U);
                any_applied = true;
            }
        } else if (full_key == "patron_voice.whisper_max_minutes" ||
                   (section == "patron_voice" && key == "whisper_max_minutes")) {
            if (try_parse_u32(val, uval) || (try_parse_double(val, dval) && dval >= 0.0)) {
                const uint32_t v = try_parse_u32(val, uval) ? uval : static_cast<uint32_t>(std::lround(dval));
                cfg.patron_whisper_max_minutes = std::clamp<uint32_t>(v, 1U, 1440U);
                any_applied = true;
            }
        } else if (full_key == "patron_voice.dialog_window_seconds" ||
                   (section == "patron_voice" && key == "dialog_window_seconds")) {
            if (try_parse_u32(val, uval) || (try_parse_double(val, dval) && dval >= 0.0)) {
                const uint32_t v = try_parse_u32(val, uval) ? uval : static_cast<uint32_t>(std::lround(dval));
                cfg.patron_dialog_window_seconds = std::clamp<uint32_t>(v, 5U, 3600U);
                any_applied = true;
            }
        }
    }
    cfg.patron_whisper_max_minutes = std::max(cfg.patron_whisper_max_minutes, cfg.patron_whisper_min_minutes);
    return any_applied;
}

SandboxManifestData load_sandbox_manifest_json(const std::string& json_path) {
    JsonValue root = JsonValue::parse_file(json_path);
    SandboxManifestData m;
    m.plugin_name = root.get_string("plugin_name", "SkyLiveSandbox.esp");

    if (const auto* hc = root.get("holding_cell"); hc && hc->is_object()) {
        m.holding_cell_local_id = parse_hex_u32(hc->get_string("form_id", "0x01000950"));
    }
    if (const auto* kws = root.get("keywords"); kws && kws->is_object()) {
        m.package_target_kw_local_id = parse_hex_u32(kws->get_string("SkyLive_PackageTarget", "0x01000971"));
    }
    if (const auto* pkgs = root.get("packages"); pkgs && pkgs->is_object()) {
        m.package_local_ids[static_cast<size_t>(PackageKind::Work)] =
            parse_hex_u32(pkgs->get_string("SkyLive_Pkg_Work", "0x01000980"));
        m.package_local_ids[static_cast<size_t>(PackageKind::Patrol)] =
            parse_hex_u32(pkgs->get_string("SkyLive_Pkg_Patrol", "0x01000981"));
        m.package_local_ids[static_cast<size_t>(PackageKind::ContractTravel)] =
            parse_hex_u32(pkgs->get_string("SkyLive_Pkg_ContractTravel", "0x01000982"));
        m.package_local_ids[static_cast<size_t>(PackageKind::TavernRest)] =
            parse_hex_u32(pkgs->get_string("SkyLive_Pkg_TavernRest", "0x01000983"));
        m.package_local_ids[static_cast<size_t>(PackageKind::AttackTarget)] =
            parse_hex_u32(pkgs->get_string("SkyLive_Pkg_AttackTarget", "0x01000984"));
        m.package_local_ids[static_cast<size_t>(PackageKind::FleeToSafety)] =
            parse_hex_u32(pkgs->get_string("SkyLive_Pkg_FleeToSafety", "0x01000985"));
    }
    if (const auto* slots = root.get("migrant_slots"); slots && slots->is_array()) {
        const auto& arr = slots->as_array();
        m.migrant_ref_local_ids.resize(arr.size(), 0U);
        for (const auto& entry : arr) {
            int64_t sid = entry.get_int("slot_id", -1);
            if (sid >= 0 && static_cast<size_t>(sid) < m.migrant_ref_local_ids.size()) {
                m.migrant_ref_local_ids[static_cast<size_t>(sid)] =
                    parse_hex_u32(entry.get_string("ref_fid", "0"));
            }
        }
    }
    if (const auto* dlc = root.get("runtime_dlc_quests_to_stop"); dlc && dlc->is_array()) {
        for (const auto& item : dlc->as_array()) {
            DlcQuestStopTarget t;
            t.edid = item.get_string("edid");
            t.form_key = EngineFormKey::parse(item.get_string("form_key"), m.plugin_name);
            if (!t.form_key.empty()) {
                m.runtime_dlc_quests_to_stop.push_back(std::move(t));
            }
        }
    }
    if (const auto* doors = root.get("runtime_unlock_doors"); doors && doors->is_object()) {
        if (const auto* targets = doors->get("stage4_targets"); targets && targets->is_array()) {
            for (const auto& t : targets->as_array()) {
                std::string s = t.as_string();
                if (!s.empty()) m.runtime_unlock_doors.push_back(std::move(s));
            }
        }
    }
    if (const auto* res = root.get("resident_replacements"); res && res->is_array()) {
        const auto& arr = res->as_array();
        m.resident_replacements.reserve(arr.size());
        auto parse_nested = [&](const JsonValue& parent, std::string_view key) -> EngineFormKey {
            if (const auto* sub = parent.get(key); sub && sub->is_object()) {
                return EngineFormKey::parse(sub->get_string("form_key"), m.plugin_name);
            }
            return {};
        };
        for (const auto& entry : arr) {
            if (!entry.is_object()) continue;
            ResidentReplacementSpec spec;
            spec.resident_index = static_cast<uint32_t>(
                std::max<int64_t>(0, entry.get_int("resident_index", 0))
            );
            spec.stock_npc = parse_nested(entry, "stock_npc");
            spec.stock_achr = parse_nested(entry, "stock_achr");
            spec.new_npc = parse_nested(entry, "new_npc");
            spec.new_achr = parse_nested(entry, "new_achr");
            spec.new_name_ru = entry.get_string("new_name_ru");
            spec.is_child = entry.get_bool("is_child", false);
            if (!spec.stock_achr.empty() && !spec.new_achr.empty()) {
                m.resident_replacements.push_back(std::move(spec));
            }
        }
    }
    if (const auto* ban = root.get("banish_stock_refs"); ban && ban->is_array()) {
        const auto& arr = ban->as_array();
        m.banish_stock_refs.reserve(arr.size());
        for (const auto& item : arr) {
            EngineFormKey fk;
            if (item.is_object()) {
                fk = EngineFormKey::parse(item.get_string("form_key"), m.plugin_name);
            } else if (item.is_string()) {
                fk = EngineFormKey::parse(item.as_string(), m.plugin_name);
            }
            if (!fk.empty()) {
                m.banish_stock_refs.push_back(std::move(fk));
            }
        }
    }
    return m;
}

}  // namespace skylive::skse
