#include "skylive_skse/patron_voice.hpp"
#include "skylive/json.hpp"

#include <algorithm>
#include <cctype>
#include <cmath>
#include <format>
#include <fstream>
#include <sstream>
#include <unordered_map>
#include <utility>

namespace skylive::skse {

namespace {

std::string ascii_lower(std::string_view sv) {
    std::string out;
    out.reserve(sv.size());
    for (unsigned char ch : sv) {
        out.push_back(static_cast<char>(std::tolower(ch)));
    }
    return out;
}

std::string trim_sv(std::string_view sv) {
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

bool ascii_istarts_with(std::string_view s, std::string_view prefix) {
    if (s.size() < prefix.size()) return false;
    return ascii_iequals(s.substr(0, prefix.size()), prefix);
}

std::string canonical_token(std::string_view raw) {
    std::string trimmed = trim_sv(raw);
    std::string out;
    out.reserve(trimmed.size());
    bool last_sep = false;
    for (unsigned char ch : trimmed) {
        if (ch == '\'' || ch == '.') {
            continue;
        }
        if (std::isalnum(ch)) {
            out.push_back(static_cast<char>(std::tolower(ch)));
            last_sep = false;
        } else if (ch >= 0x80U) {
            out.push_back(static_cast<char>(ch));
            last_sep = false;
        } else if (!out.empty() && !last_sep) {
            out.push_back('_');
            last_sep = true;
        }
    }
    while (!out.empty() && out.back() == '_') {
        out.pop_back();
    }
    return out;
}

uint64_t fnv1a_64(uint64_t h, std::string_view sv) {
    for (unsigned char c : sv) {
        h ^= static_cast<uint64_t>(c);
        h *= 1099511628211ULL;
    }
    h ^= 0xFFULL;
    h *= 1099511628211ULL;
    return h;
}

uint64_t fnv1a_u64(uint64_t h, uint64_t v) {
    for (int i = 0; i < 8; ++i) {
        h ^= (v >> (i * 8)) & 0xFFULL;
        h *= 1099511628211ULL;
    }
    return h;
}

uint64_t splitmix64(uint64_t x) {
    x += 0x9E3779B97F4A7C15ULL;
    x = (x ^ (x >> 30)) * 0xBF58476D1CE4E5B9ULL;
    x = (x ^ (x >> 27)) * 0x94D049BB133111EBULL;
    return x ^ (x >> 31);
}

std::string build_destiny_save_id(
    uint64_t worldgen_seed,
    std::string_view player_name,
    std::string_view race_edid,
    bool is_female,
    std::string_view cell_edid,
    std::string_view patron_key,
    uint8_t origin
) {
    uint64_t h = 14695981039346656037ULL;
    h = fnv1a_u64(h, worldgen_seed);
    h = fnv1a_64(h, player_name);
    h = fnv1a_64(h, race_edid);
    h = fnv1a_u64(h, is_female ? 1ULL : 0ULL);
    h = fnv1a_64(h, cell_edid);
    h = fnv1a_64(h, patron_key);
    h = fnv1a_u64(h, origin);
    const uint64_t mixed = splitmix64(h);
    return std::format("{:016x}", mixed);
}

const std::vector<DeityInfo>& build_base_registry() {
    static const std::vector<DeityInfo> kBase = {
        {"akatosh", "Akatosh", "Акатош", "malecondescending", false},
        {"arkay", "Arkay", "Аркей", "malecondescending", false},
        {"auriel", "Auriel", "Ауриэль", "malecondescending", false},
        {"azura", "Azura", "Азура", "femalecondescending", false},
        {"boethiah", "Boethiah", "Боэтия", "femalecondescending", false},
        {"clavicus_vile", "Clavicus Vile", "Клавикус Вайл", "malecondescending", false},
        {"dibella", "Dibella", "Дибелла", "femalecondescending", false},
        {"hermaeus_mora", "Hermaeus Mora", "Хермеус Мора", "malecondescending", false},
        {"hircine", "Hircine", "Хирсин", "malecondescending", false},
        {"julianos", "Julianos", "Юлианос", "malecondescending", false},
        {"jyggalag", "Jyggalag", "Джиггалаг", "malecondescending", false},
        {"kynareth", "Kynareth", "Кинарет", "femalecondescending", false},
        {"magnus", "Magnus", "Магнус", "malecondescending", false},
        {"malacath", "Malacath", "Малакат", "malecondescending", false},
        {"mara", "Mara", "Мара", "femalecondescending", false},
        {"mehrunes_dagon", "Mehrunes Dagon", "Мехрунес Дагон", "malecondescending", false},
        {"mephala", "Mephala", "Мефала", "femalecondescending", false},
        {"meridia", "Meridia", "Меридия", "femalecondescending", false},
        {"molag_bal", "Molag Bal", "Молаг Бал", "malecondescending", false},
        {"namira", "Namira", "Намира", "femalecondescending", false},
        {"nocturnal", "Nocturnal", "Ноктюрнал", "femalecondescending", false},
        {"peryite", "Peryite", "Периит", "malecondescending", false},
        {"sanguine", "Sanguine", "Сангвин", "malecondescending", false},
        {"sheogorath", "Sheogorath", "Шеогорат", "malecondescending", false},
        {"shor", "Shor", "Шор", "malecondescending", false},
        {"sithis", "Sithis", "Ситис", "malecondescending", false},
        {"stendarr", "Stendarr", "Стандарр", "malecondescending", false},
        {"talos", "Talos", "Талос", "malecondescending", false},
        {"vaermina", "Vaermina", "Ваэрмина", "femalecondescending", false},
        {"yffre", "Yffre", "И'ффре", "malecondescending", false},
        {"zenithar", "Zenithar", "Зенитар", "malecondescending", false},
    };
    return kBase;
}

const std::vector<DeityInfo>& build_all_registry() {
    static const std::vector<DeityInfo> kAll = [] {
        std::vector<DeityInfo> v = build_base_registry();
        const std::vector<DeityInfo> rare = {
            {"syrabane", "Syrabane", "Сирабейн", "malecondescending", true},
            {"phynaster", "Phynaster", "Финастер", "malecondescending", true},
            {"trinimac", "Trinimac", "Тринимак", "malecondescending", true},
            {"xarxes", "Xarxes", "Зарксес", "malecondescending", true},
            {"zen", "Z'en", "З'ен", "malecondescending", true},
            {"tall_papa", "Tall Papa", "Высокий Папа", "malecondescending", true},
            {"hoon_ding", "HoonDing", "ХунДинг", "malecondescending", true},
            {"ebonarm", "Ebonarm", "Эбонарм", "malecondescending", true},
            {"baan_dar", "Baan Dar", "Баан Дар", "malecondescending", true},
            {"rajhin", "Rajhin", "Раджин", "malecondescending", true},
            {"morwha", "Morwha", "Морва", "femalecondescending", true},
            {"totems", "The Old Ways", "Древние Пути", "malecondescending", true},
            {"riddle_thar", "Riddle'Thar", "Риддл'Тар", "malecondescending", true},
            {"satakal", "Satakal", "Сатакал", "malecondescending", true},
            {"sai", "Sai", "Сай", "malecondescending", true},
            {"leki", "Leki", "Леки", "femalecondescending", true},
            {"the_hist", "The Hist", "Хист", "malecondescending", true},
            {"st_alessia", "St. Alessia", "Святая Алессия", "femalecondescending", true},
            {"mannimarco", "Mannimarco", "Маннимарко", "malecondescending", true},
            {"the_all_maker", "The All-Maker", "Создатель Всего", "malecondescending", true},
            {"the_magna_ge", "The Magna-Ge", "Магна-Ге", "femalecondescending", true},
        };
        v.insert(v.end(), rare.begin(), rare.end());
        return v;
    }();
    return kAll;
}

const std::unordered_map<std::string, size_t>& build_alias_index() {
    static const std::unordered_map<std::string, size_t> kMap = [] {
        std::unordered_map<std::string, size_t> m;
        const auto& all = build_all_registry();
        for (size_t i = 0; i < all.size(); ++i) {
            m[canonical_token(all[i].deity_key)] = i;
            m[canonical_token(all[i].entity_name)] = i;
            m[all[i].display_name_ru] = i;
        }
        auto add_alias = [&](std::string_view alias, std::string_view target_key) {
            auto it = m.find(canonical_token(target_key));
            if (it != m.end()) {
                m[canonical_token(alias)] = it->second;
            }
        };
        // Wintersun WSN_DeityName and lore aliases
        add_alias("Jephre", "yffre");
        add_alias("Y'ffre", "yffre");
        add_alias("Auri-El", "auriel");
        add_alias("Z'en", "zen");
        add_alias("Zen", "zen");
        add_alias("the HoonDing", "hoon_ding");
        add_alias("Hoon Ding", "hoon_ding");
        add_alias("HoonDing", "hoon_ding");
        add_alias("the Animal Gods", "totems");
        add_alias("Animal Gods", "totems");
        add_alias("Old Ways", "totems");
        add_alias("The Old Ways", "totems");
        add_alias("Totems", "totems");
        add_alias("the Hist", "the_hist");
        add_alias("Hist", "the_hist");
        add_alias("St. Alessia", "st_alessia");
        add_alias("St Alessia", "st_alessia");
        add_alias("Saint Alessia", "st_alessia");
        add_alias("Alessia", "st_alessia");
        add_alias("the All-Maker", "the_all_maker");
        add_alias("All-Maker", "the_all_maker");
        add_alias("All Maker", "the_all_maker");
        add_alias("the Magna-Ge'", "the_magna_ge");
        add_alias("the Magna-Ge", "the_magna_ge");
        add_alias("Magna-Ge", "the_magna_ge");
        add_alias("Magna Ge", "the_magna_ge");
        add_alias("Riddle'Thar", "riddle_thar");
        add_alias("Riddle Thar", "riddle_thar");
        add_alias("RiddleThar", "riddle_thar");
        add_alias("BaanDar", "baan_dar");
        add_alias("TallPapa", "tall_papa");
        add_alias("HermaMora", "hermaeus_mora");
        add_alias("HermaeusMora", "hermaeus_mora");
        add_alias("ClavicusVile", "clavicus_vile");
        add_alias("MehrunesDagon", "mehrunes_dagon");
        add_alias("MolagBal", "molag_bal");
        return m;
    }();
    return kMap;
}

bool contains_ci_in_list(std::string_view needle, const std::vector<std::string>& haystack) {
    if (needle.empty()) return false;
    for (const auto& item : haystack) {
        if (!item.empty() && ascii_iequals(needle, item)) {
            return true;
        }
    }
    return false;
}

bool contains_exact_in_list(std::string_view needle, const std::vector<std::string>& haystack) {
    if (needle.empty()) return false;
    for (const auto& item : haystack) {
        if (!item.empty() && needle == item) {
            return true;
        }
    }
    return false;
}

}  // namespace

const std::vector<DeityInfo>& canonical_deity_registry() {
    return build_all_registry();
}

const std::vector<DeityInfo>& base_deity_registry() {
    return build_base_registry();
}

const DeityInfo* find_deity_info(std::string_view key_or_alias) {
    const std::string trimmed = trim_sv(key_or_alias);
    if (trimmed.empty()) return nullptr;
    const auto& idx_map = build_alias_index();
    const auto& all = build_all_registry();
    if (auto it = idx_map.find(trimmed); it != idx_map.end()) {
        return &all[it->second];
    }
    const std::string tok = canonical_token(trimmed);
    if (tok.empty()) return nullptr;
    if (auto it = idx_map.find(tok); it != idx_map.end()) {
        return &all[it->second];
    }
    return nullptr;
}

std::string normalize_deity_key(std::string_view raw) {
    if (const DeityInfo* info = find_deity_info(raw)) {
        return info->deity_key;
    }
    return {};
}

bool is_rare_wintersun_deity_key(std::string_view deity_key) {
    if (const DeityInfo* info = find_deity_info(deity_key)) {
        return info->is_rare_wintersun_deity;
    }
    return false;
}

std::string_view patron_origin_to_string(uint8_t origin) {
    switch (static_cast<PatronOrigin>(origin)) {
        case PatronOrigin::WintersunChosen: return "chosen";
        case PatronOrigin::RandomUnaligned: return "random";
        default: return "none";
    }
}

std::string_view faith_state_to_string(uint8_t faith_state) {
    switch (static_cast<PatronFaithState>(faith_state)) {
        case PatronFaithState::Faithful: return "faithful";
        case PatronFaithState::Abandoned: return "abandoned";
        case PatronFaithState::Apostate: return "apostate";
        default: return "unaligned";
    }
}

PatronFavorTier classify_favor_tier(double favor_pct) {
    if (favor_pct >= 100.0) return PatronFavorTier::Devoted;
    if (favor_pct >= 25.0) return PatronFavorTier::Moderate;
    return PatronFavorTier::Low;
}

bool is_lal_prison_context(const PlayerContextSnapshot& ctx) {
    if (ctx.in_lal_prison) return true;
    return ascii_istarts_with(trim_sv(ctx.cell_edid), "AbandonedPrison");
}

bool load_patron_runtime_hints_json(
    const std::string& path,
    PatronRuntimeHints& out,
    std::string* out_error
) {
    out = PatronRuntimeHints{};
    if (path.empty()) {
        if (out_error) *out_error = "Empty hints path";
        return false;
    }
    std::string raw;
    {
        std::ifstream ifs(path, std::ios::binary);
        if (!ifs) {
            if (out_error) *out_error = "Cannot open patron hints JSON";
            return false;
        }
        std::ostringstream oss;
        oss << ifs.rdbuf();
        raw = oss.str();
    }
    if (raw.size() >= 3 &&
        static_cast<unsigned char>(raw[0]) == 0xEF &&
        static_cast<unsigned char>(raw[1]) == 0xBB &&
        static_cast<unsigned char>(raw[2]) == 0xBF) {
        raw.erase(0, 3);
    }

    JsonValue root;
    try {
        root = JsonValue::parse(raw);
    } catch (const std::exception& ex) {
        if (out_error) *out_error = ex.what();
        return false;
    } catch (...) {
        if (out_error) *out_error = "Unknown JSON parse error";
        return false;
    }
    if (!root.is_object()) {
        if (out_error) *out_error = "Root is not a JSON object";
        return false;
    }

    auto read_str_array = [&](std::string_view key, std::vector<std::string>& dst) {
        dst.clear();
        if (const auto* arr = root.get(key); arr && arr->is_array()) {
            for (const auto& elem : arr->as_array()) {
                if (elem.is_string()) {
                    std::string s = elem.as_string();
                    if (!s.empty()) dst.push_back(std::move(s));
                }
            }
        }
    };

    out.destiny_save_id = root.get_string("destiny_save_id");
    out.patron_deity_key = normalize_deity_key(root.get_string("patron_deity_key"));
    out.patron_entity_name = root.get_string("patron_entity_name");
    out.patron_display_name_ru = root.get_string("patron_display_name_ru");
    out.patron_voice_id = root.get_string("patron_voice_id");
    out.current_chapter_index = static_cast<uint32_t>(std::max<int64_t>(1, root.get_int("current_chapter_index", 1)));
    out.dossier_ready = root.get_bool("dossier_ready", false);
    read_str_array("anchor_location_edids", out.anchor_location_edids);
    read_str_array("anchor_location_names_ru", out.anchor_location_names_ru);
    read_str_array("anchor_terrain_ids", out.anchor_terrain_ids);
    out.cue_faithful_ru = root.get_string("cue_faithful_ru");
    out.cue_unaligned_ru = root.get_string("cue_unaligned_ru");
    out.cue_abandoned_ru = root.get_string("cue_abandoned_ru");
    out.cue_apostate_ru = root.get_string("cue_apostate_ru");
    out.loaded = true;
    return true;
}

void PatronVoiceController::configure(
    const BridgeConfig& cfg,
    std::unordered_map<std::string, std::string> overlay_deity_to_entity,
    std::string hints_json_path
) {
    config_ = cfg;
    overlay_deity_to_entity_ = std::move(overlay_deity_to_entity);
    hints_path_ = std::move(hints_json_path);
    hints_ = PatronRuntimeHints{};
    hints_loaded_ = false;
    hints_has_stat_ = false;
    hints_last_size_ = 0;
    reload_hints_if_changed();
}

void PatronVoiceController::set_overlay_entities(std::unordered_map<std::string, std::string> overlay_deity_to_entity) {
    overlay_deity_to_entity_ = std::move(overlay_deity_to_entity);
}

void PatronVoiceController::update_config(const BridgeConfig& cfg) {
    config_.enable_patron_voice = cfg.enable_patron_voice;
    config_.patron_answer_solitude_speech = cfg.patron_answer_solitude_speech;
    config_.patron_whisper_min_minutes = std::max<uint32_t>(1U, cfg.patron_whisper_min_minutes);
    config_.patron_whisper_max_minutes = std::max<uint32_t>(
        config_.patron_whisper_min_minutes, cfg.patron_whisper_max_minutes);
    config_.patron_dialog_window_seconds = std::max<uint32_t>(1U, cfg.patron_dialog_window_seconds);
    config_.patron_anchor_cooldown_minutes = cfg.patron_anchor_cooldown_minutes;
    config_.patron_solitude_radius = cfg.patron_solitude_radius;
    config_.patron_interrupt_npc_radius = cfg.patron_interrupt_npc_radius;
    config_.patron_effect_normal = cfg.patron_effect_normal;
    config_.patron_effect_apostate = cfg.patron_effect_apostate;

    if (state_.initialized) {
        const uint64_t min_sec = static_cast<uint64_t>(config_.patron_whisper_min_minutes) * 60ULL;
        const uint64_t max_sec = static_cast<uint64_t>(config_.patron_whisper_max_minutes) * 60ULL;
        if (state_.next_whisper_delay_sec < min_sec || state_.next_whisper_delay_sec > max_sec) {
            state_.next_whisper_delay_sec = std::clamp(state_.next_whisper_delay_sec, min_sec, max_sec);
        }
    }
}

void PatronVoiceController::reset(bool is_loaded_save) {
    state_ = PatronPersistState{};
    is_loaded_save_ = is_loaded_save;
    rare_npc_registered_ = false;
    window_open_ = false;
    has_grace_start_ = false;
    prev_paused_ = false;
    has_last_step_tp_ = false;
    last_step_tp_ = {};
    window_idle_sec_ = 0.0;
    grace_start_tp_ = {};
    last_whisper_tp_ = now();
    has_anchor_triggered_ = false;
    last_anchor_trigger_tp_ = {};
    window_opened_tp_ = {};
    window_last_activity_tp_ = {};
    prev_in_dungeon_ = false;
    last_probed_cell_edid_.clear();
    last_probed_location_edid_.clear();
    last_anchor_match_sig_.clear();
    pending_anchor_trigger_ = false;
    prev_is_recording_input_ = false;
    prev_speech_queue_size_ = 0;
    prev_ms_since_last_audio_ended_ = 0;
    last_emitted_favor_tier_ = PatronFavorTier::Low;
}

void PatronVoiceController::restore_state(const PatronPersistState& state, bool is_loaded_save) {
    reset(is_loaded_save);
    state_ = state;
    if (!std::isfinite(state_.whisper_elapsed_sec) || state_.whisper_elapsed_sec < 0.0) {
        state_.whisper_elapsed_sec = 0.0;
    }
    if (state_.initialized) {
        if (state_.next_whisper_delay_sec == 0) {
            state_.next_whisper_delay_sec = sample_whisper_delay_sec();
        }
        last_whisper_tp_ = now();
    }
}

void PatronVoiceController::set_clock_for_testing(PatronClockFn fn) {
    custom_clock_fn_ = std::move(fn);
    has_synthetic_clock_ = false;
}

void PatronVoiceController::set_synthetic_now_for_testing(std::chrono::steady_clock::time_point tp) {
    custom_clock_fn_ = {};
    has_synthetic_clock_ = true;
    synthetic_now_ = tp;
}

void PatronVoiceController::advance_test_clock_seconds(uint64_t seconds) {
    if (!has_synthetic_clock_) {
        synthetic_now_ = now();
        has_synthetic_clock_ = true;
        custom_clock_fn_ = {};
    }
    synthetic_now_ += std::chrono::seconds(seconds);
}

std::chrono::steady_clock::time_point PatronVoiceController::now() const {
    if (custom_clock_fn_) {
        return custom_clock_fn_();
    }
    if (has_synthetic_clock_) {
        return synthetic_now_;
    }
    return std::chrono::steady_clock::now();
}

void PatronVoiceController::reload_hints_if_changed() {
    if (hints_path_.empty()) {
        return;
    }
    std::error_code ec;
    const std::filesystem::path hp(hints_path_);
    if (!std::filesystem::exists(hp, ec) || !std::filesystem::is_regular_file(hp, ec)) {
        return;
    }
    const auto mtime = std::filesystem::last_write_time(hp, ec);
    if (ec) return;
    const auto sz = std::filesystem::file_size(hp, ec);
    if (ec) return;

    if (hints_loaded_ && hints_has_stat_ && mtime == hints_last_mtime_ && sz == hints_last_size_) {
        return;
    }
    PatronRuntimeHints parsed;
    if (load_patron_runtime_hints_json(hints_path_, parsed)) {
        hints_ = std::move(parsed);
        hints_loaded_ = true;
        hints_has_stat_ = true;
        hints_last_mtime_ = mtime;
        hints_last_size_ = sz;
    }
}

bool PatronVoiceController::hints_match_current_patron() const {
    if (!hints_loaded_ || !hints_.loaded || !state_.initialized) {
        return false;
    }
    if (!hints_.destiny_save_id.empty() && hints_.destiny_save_id != state_.destiny_save_id) {
        return false;
    }
    if (!hints_.patron_deity_key.empty() && hints_.patron_deity_key != state_.patron_deity_key) {
        return false;
    }
    return true;
}

std::string PatronVoiceController::compute_matching_anchor_sig(
    const PlayerContextSnapshot& player,
    std::string_view resolved_terrain_id
) const {
    if (!hints_match_current_patron()) {
        return {};
    }
    if (contains_ci_in_list(player.location_edid, hints_.anchor_location_edids)) {
        return "loc:" + ascii_lower(player.location_edid);
    }
    if (contains_ci_in_list(player.cell_edid, hints_.anchor_location_edids)) {
        return "cell:" + ascii_lower(player.cell_edid);
    }
    if (contains_ci_in_list(resolved_terrain_id, hints_.anchor_terrain_ids)) {
        return "terrain:" + ascii_lower(resolved_terrain_id);
    }
    if (contains_exact_in_list(player.location_ru, hints_.anchor_location_names_ru)) {
        return "ru:" + player.location_ru;
    }
    return {};
}

uint64_t PatronVoiceController::sample_whisper_delay_sec() const {
    const uint64_t min_s = static_cast<uint64_t>(config_.patron_whisper_min_minutes) * 60ULL;
    const uint64_t max_s = static_cast<uint64_t>(
        std::max(config_.patron_whisper_min_minutes, config_.patron_whisper_max_minutes)
    ) * 60ULL;
    if (max_s <= min_s) {
        return min_s;
    }
    uint64_t h = 14695981039346656037ULL;
    h = fnv1a_64(h, state_.destiny_save_id);
    h = fnv1a_64(h, state_.patron_deity_key);
    h = fnv1a_u64(h, state_.whispers_delivered);
    const uint64_t span = (max_s - min_s) + 1ULL;
    return min_s + (splitmix64(h) % span);
}

std::string PatronVoiceController::select_cue_ru(
    std::string_view trigger_kind,
    const PlayerContextSnapshot& player,
    std::string_view nearest_live_event_ru
) const {
    const auto faith = static_cast<PatronFaithState>(state_.faith_state);
    const DeityInfo* pinfo = find_deity_info(state_.patron_deity_key);
    const bool is_female_deity = pinfo ? (pinfo->default_voice_id == "femalecondescending") : false;
    const std::string_view deity_nom = is_female_deity ? "богиня" : "покровитель";
    const std::string_view deity_gen = is_female_deity ? "богини" : "покровителя";
    const std::string_view deity_pron = is_female_deity ? "она" : "он";
    const std::string_view deity_past_verb = is_female_deity ? "приняла" : "принял";
    const std::string_view deity_forgot_verb = is_female_deity ? "забыла" : "забыл";
    const std::string_view deity_dat_pron = is_female_deity ? "ей" : "ему";
    const std::string live_tail = (!nearest_live_event_ru.empty() && faith != PatronFaithState::Apostate)
        ? std::format(" Также до твоих мыслей долетает живое эхо мира SkyLive: {}.", nearest_live_event_ru)
        : std::string{};

    if (hints_match_current_patron()) {
        std::string hint_cue;
        switch (faith) {
            case PatronFaithState::Faithful: hint_cue = hints_.cue_faithful_ru; break;
            case PatronFaithState::Unaligned: hint_cue = hints_.cue_unaligned_ru; break;
            case PatronFaithState::Abandoned: hint_cue = hints_.cue_abandoned_ru; break;
            case PatronFaithState::Apostate: hint_cue = hints_.cue_apostate_ru; break;
        }
        if (!hint_cue.empty()) {
            return hint_cue + live_tail;
        }
    }

    const std::string& goddess_ru = state_.patron_display_name_ru.empty()
        ? state_.patron_entity_name
        : state_.patron_display_name_ru;
    const std::string loc_phrase = !player.location_ru.empty()
        ? player.location_ru
        : (player.in_dungeon ? "сырые своды подземелья" : "дорожную тишину");

    if (faith == PatronFaithState::Apostate) {
        std::string rival_ru = state_.rival_deity_key;
        if (const DeityInfo* rinfo = find_deity_info(state_.rival_deity_key)) {
            rival_ru = rinfo->display_name_ru;
        }
        return std::format(
            "Холодный, режущий голос {} {} звучит в твоей голове без тени жалости: "
            "ты {} {} и склонил{} колени перед чужим алтарём ({}). "
            "Пока на тебе печать измены, {} отказывает тебе в любой помощи, в каждом намёке на путь "
            "и в единой крупице забытого прошлого — жди расплаты и искупления.",
            deity_gen,
            goddess_ru,
            player.is_female ? "изменила" : "изменил",
            deity_dat_pron,
            player.is_female ? "а" : "",
            rival_ru.empty() ? "иного покровителя" : rival_ru,
            deity_pron
        );
    }

    if (faith == PatronFaithState::Abandoned) {
        return std::format(
            "Далёкий, отстранённый шёпот {} {} касается памяти среди {}: "
            "обеты брошены, тепло очага остыло, и лишь старые привычки тела ещё помнят то, от чего ты {}.{}",
            deity_gen,
            goddess_ru,
            loc_phrase,
            player.is_female ? "отвернулась" : "отвернулся",
            live_tail
        );
    }

    if (faith == PatronFaithState::Faithful) {
        if (state_.ever_betrayed) {
            return std::format(
                "Голос {} {} сдержан и колюч, словно лёд под золой: "
                "{} {} твоё возвращение и видит {}, но прошлую измену не {}. "
                "Вспомни старый след, пока он ещё не выветрился.{}",
                deity_gen,
                goddess_ru,
                deity_pron,
                deity_past_verb,
                loc_phrase,
                deity_forgot_verb,
                live_tail
            );
        }
        if (trigger_kind == "solitude_speech") {
            return std::format(
                "Когда в округе нет чужих ушей, {} {} тихо откликается на твои слова: "
                "прислушайся к собственной дрожи в руках и к тому, зачем судьба привела тебя в {}.{}",
                deity_nom,
                goddess_ru,
                loc_phrase,
                live_tail
            );
        }
        if (trigger_kind == "anchor") {
            return std::format(
                "В камне и воздухе {} дрожит старое эхо — {} {} напоминает, "
                "что твои пальцы знают эту дорогу лучше, чем твой разум.{}",
                loc_phrase,
                deity_nom,
                goddess_ru,
                live_tail
            );
        }
        return std::format(
            "В тишине, где никто не слышит, {} {} касается твоих мыслей: "
            "вглядись в собственные шрамы и привычки — за ними прячется нить твоей прежней жизни.{}",
            deity_nom,
            goddess_ru,
            live_tail
        );
    }

    // Unaligned
    if (trigger_kind == "solitude_speech") {
        return std::format(
            "На твои слова в пустоте неожиданно отзывается неведомый голос {} {}: "
            "ты не звал{} его, но {} давно наблюдает за тем, как ты идёшь вслепую сквозь {}.{}",
            deity_gen,
            goddess_ru,
            player.is_female ? "а" : "",
            deity_pron,
            loc_phrase,
            live_tail
        );
    }
    return std::format(
        "Тихий незваный шёпот {} {} просачивается в мысли сквозь {}: "
        "ты не помнишь своего прошлого, но кто-то за твоей спиной помнит его до мельчайшей трещины.{}",
        deity_gen,
        goddess_ru,
        loc_phrase,
        live_tail
    );
}

PatronStepOutput PatronVoiceController::step(const PatronStepInput& in) {
    PatronStepOutput out;
    const auto cur_now = now();

    double dt_sec = 0.0;
    if (has_last_step_tp_) {
        dt_sec = std::max(0.0, std::chrono::duration<double>(cur_now - last_step_tp_).count());
    }
    has_last_step_tp_ = true;
    last_step_tp_ = cur_now;

    const bool paused =
        in.player.blocking_menu_open || in.player.race_menu_open || in.player.message_box_open;
    const bool count_elapsed = !prev_paused_;
    prev_paused_ = paused;

    auto update_prev_speech = [&]() {
        if (in.speech.valid) {
            prev_is_recording_input_ = in.speech.is_recording_input;
            prev_speech_queue_size_ = in.speech.speech_queue_size;
            prev_ms_since_last_audio_ended_ = in.speech.ms_since_last_audio_ended;
        }
    };

    if (!config_.enable_patron_voice) {
        if (window_open_) {
            window_open_ = false;
            window_idle_sec_ = 0.0;
            out.hold_changed = true;
            out.hold_value = false;
            out.hold_deity_key = state_.patron_deity_key;
            out.need_disable_patron_entity = true;
            out.disable_entity_name = state_.patron_entity_name;
            out.need_clear_voice_effect = true;
            out.clear_voice_effect_entity_name = state_.patron_entity_name;
        }
        update_prev_speech();
        return out;
    }

    if (!in.player.valid) {
        return out;
    }

    reload_hints_if_changed();

    // 1. One-time permanent patron initialization
    if (!state_.initialized) {
        if (!in.allow_init) {
            update_prev_speech();
            return out;
        }
        if (is_lal_prison_context(in.player) || in.player.race_menu_open) {
            has_grace_start_ = false;
            update_prev_speech();
            return out;
        }

        const std::string ws_deity = normalize_deity_key(in.wintersun.current_deity_key);
        bool choose_wintersun = false;
        if (in.wintersun.mod_loaded) {
            if (in.wintersun.initial_pick_in_progress) {
                has_grace_start_ = false;
                update_prev_speech();
                return out;
            }
            if (in.wintersun.is_committed && !ws_deity.empty()) {
                choose_wintersun = true;
            } else {
                if (!has_grace_start_) {
                    has_grace_start_ = true;
                    grace_start_tp_ = cur_now;
                    if (config_.patron_wintersun_grace_seconds > 0) {
                        update_prev_speech();
                        return out;
                    }
                }
                const auto elapsed = cur_now - grace_start_tp_;
                if (elapsed < std::chrono::seconds(config_.patron_wintersun_grace_seconds)) {
                    update_prev_speech();
                    return out;
                }
            }
        }

        const DeityInfo* chosen_info = nullptr;
        if (choose_wintersun) {
            chosen_info = find_deity_info(ws_deity);
        }

        if (chosen_info != nullptr) {
            state_.origin = static_cast<uint8_t>(PatronOrigin::WintersunChosen);
            state_.faith_state = static_cast<uint8_t>(PatronFaithState::Faithful);
        } else {
            const auto& base = base_deity_registry();
            uint64_t h = 14695981039346656037ULL;
            h = fnv1a_u64(h, in.worldgen_seed);
            h = fnv1a_64(h, in.player.player_name);
            h = fnv1a_64(h, in.player.player_race_edid);
            h = fnv1a_u64(h, in.player.is_female ? 1ULL : 0ULL);
            h = fnv1a_64(h, in.player.cell_edid);
            h = fnv1a_64(h, in.player.location_edid);
            const size_t pick_idx = static_cast<size_t>(splitmix64(h) % base.size());
            chosen_info = &base[pick_idx];
            state_.origin = static_cast<uint8_t>(PatronOrigin::RandomUnaligned);
            state_.faith_state = static_cast<uint8_t>(PatronFaithState::Unaligned);
        }

        state_.initialized = true;
        state_.ever_betrayed = false;
        state_.patron_deity_key = chosen_info->deity_key;
        if (!chosen_info->is_rare_wintersun_deity) {
            if (auto it = overlay_deity_to_entity_.find(chosen_info->deity_key);
                it != overlay_deity_to_entity_.end() && !it->second.empty()) {
                state_.patron_entity_name = it->second;
            } else {
                state_.patron_entity_name = chosen_info->entity_name;
            }
        } else {
            state_.patron_entity_name = chosen_info->entity_name;
        }
        state_.patron_display_name_ru = chosen_info->display_name_ru;
        state_.rival_deity_key.clear();
        state_.destiny_save_id = build_destiny_save_id(
            in.worldgen_seed,
            in.player.player_name,
            in.player.player_race_edid,
            in.player.is_female,
            in.player.cell_edid,
            state_.patron_deity_key,
            state_.origin
        );
        state_.whispers_delivered = 0;
        state_.last_whisper_game_days = in.current_game_days;
        state_.next_whisper_delay_sec = sample_whisper_delay_sec();
        last_whisper_tp_ = cur_now;
        last_emitted_favor_tier_ = classify_favor_tier(in.wintersun.favor_pct);
        last_probed_cell_edid_ = in.player.cell_edid;
        last_probed_location_edid_ = in.player.location_edid;
        prev_in_dungeon_ = in.player.in_dungeon;
        last_anchor_match_sig_ = compute_matching_anchor_sig(in.player, in.resolved_terrain_id);

        out.need_ensure_statue_mapping = true;
        out.ensure_deity_key = state_.patron_deity_key;
        out.ensure_entity_name = state_.patron_entity_name;

        PatronPendingEvent init_ev;
        init_ev.kind = PatronPendingEvent::Kind::DestinyInit;
        init_ev.favor_pct = in.wintersun.favor_pct;
        init_ev.is_rare_wintersun_deity = chosen_info->is_rare_wintersun_deity;
        init_ev.player_snapshot = in.player;
        init_ev.resolved_terrain_id = in.resolved_terrain_id;
        out.events.push_back(std::move(init_ev));

        update_prev_speech();
        return out;
    }

    // 2. Track Wintersun faith / betrayal / favor tier transitions (never mutate patron_deity_key)
    if (in.wintersun.mod_loaded && !in.wintersun.initial_pick_in_progress) {
        const std::string curr_ws = normalize_deity_key(in.wintersun.current_deity_key);
        PatronFaithState next_faith = static_cast<PatronFaithState>(state_.faith_state);
        bool next_betrayed = state_.ever_betrayed;
        std::string next_rival = state_.rival_deity_key;

        if (in.wintersun.is_committed && !curr_ws.empty()) {
            if (curr_ws == state_.patron_deity_key) {
                next_faith = PatronFaithState::Faithful;
                next_rival.clear();
            } else {
                next_faith = PatronFaithState::Apostate;
                next_betrayed = true;
                next_rival = curr_ws;
            }
        } else if (!in.wintersun.is_committed) {
            next_rival.clear();
            if (state_.origin == static_cast<uint8_t>(PatronOrigin::RandomUnaligned) &&
                state_.faith_state == static_cast<uint8_t>(PatronFaithState::Unaligned) &&
                !state_.ever_betrayed) {
                next_faith = PatronFaithState::Unaligned;
            } else {
                next_faith = PatronFaithState::Abandoned;
            }
        }

        const PatronFavorTier next_tier = classify_favor_tier(in.wintersun.favor_pct);
        const bool state_changed =
            (static_cast<uint8_t>(next_faith) != state_.faith_state) ||
            (next_betrayed != state_.ever_betrayed) ||
            (next_rival != state_.rival_deity_key) ||
            (next_faith == PatronFaithState::Faithful && next_tier != last_emitted_favor_tier_);

        if (state_changed) {
            state_.faith_state = static_cast<uint8_t>(next_faith);
            state_.ever_betrayed = next_betrayed;
            state_.rival_deity_key = std::move(next_rival);
            last_emitted_favor_tier_ = next_tier;

            PatronPendingEvent upd_ev;
            upd_ev.kind = PatronPendingEvent::Kind::StateUpdate;
            upd_ev.favor_pct = in.wintersun.favor_pct;
            upd_ev.is_rare_wintersun_deity = is_rare_wintersun_deity_key(state_.patron_deity_key);
            upd_ev.player_snapshot = in.player;
            upd_ev.resolved_terrain_id = in.resolved_terrain_id;
            out.events.push_back(std::move(upd_ev));
        }
    }

    // 3. Emit player_location_probe on cell/location change + detect dungeon/anchor entry
    if ((in.player.cell_edid != last_probed_cell_edid_ || in.player.location_edid != last_probed_location_edid_) &&
        (!in.player.cell_edid.empty() || !in.player.location_edid.empty())) {
        last_probed_cell_edid_ = in.player.cell_edid;
        last_probed_location_edid_ = in.player.location_edid;

        PatronPendingEvent loc_ev;
        loc_ev.kind = PatronPendingEvent::Kind::LocationProbe;
        loc_ev.player_snapshot = in.player;
        loc_ev.resolved_terrain_id = in.resolved_terrain_id;
        out.events.push_back(std::move(loc_ev));
    }

    const bool entered_dungeon = (!prev_in_dungeon_ && in.player.in_dungeon);
    const std::string anchor_sig = compute_matching_anchor_sig(in.player, in.resolved_terrain_id);
    const bool entered_anchor = (!anchor_sig.empty() && anchor_sig != last_anchor_match_sig_);
    prev_in_dungeon_ = in.player.in_dungeon;
    last_anchor_match_sig_ = anchor_sig;
    if (entered_dungeon || entered_anchor) {
        pending_anchor_trigger_ = true;
    } else if (!in.player.in_dungeon && anchor_sig.empty()) {
        pending_anchor_trigger_ = false;
    }

    const bool speech_finished =
        in.speech.valid && prev_is_recording_input_ && !in.speech.is_recording_input;

    // 4. Manage active conversation window
    if (window_open_) {
        const bool interrupt_close =
            in.player.in_combat ||
            in.player.dialogue_menu_open ||
            in.player.nearby_npcs_interrupt > 0 ||
            is_lal_prison_context(in.player);
        bool active_now = false;
        if (in.speech.valid) {
            const bool active_speech = (in.speech.speech_queue_size > 0) || in.speech.is_recording_input;
            const bool audio_ended =
                (prev_speech_queue_size_ > 0 && in.speech.speech_queue_size == 0) ||
                (in.speech.ms_since_last_audio_ended < prev_ms_since_last_audio_ended_);
            if (active_speech || audio_ended || speech_finished) {
                window_last_activity_tp_ = cur_now;
                window_idle_sec_ = 0.0;
                active_now = true;
            }
        }
        if (!active_now && count_elapsed) {
            window_idle_sec_ += dt_sec;
        }
        const double window_limit_sec = static_cast<double>(std::max<uint32_t>(1U, config_.patron_dialog_window_seconds));
        const bool timeout_close = window_idle_sec_ >= window_limit_sec;

        if (interrupt_close || timeout_close) {
            window_open_ = false;
            window_idle_sec_ = 0.0;
            out.hold_changed = true;
            out.hold_value = false;
            out.hold_deity_key = state_.patron_deity_key;
            out.need_disable_patron_entity = true;
            out.disable_entity_name = state_.patron_entity_name;
            out.need_clear_voice_effect = true;
            out.clear_voice_effect_entity_name = state_.patron_entity_name;
        }
        update_prev_speech();
        return out;
    }

    if (count_elapsed && state_.next_whisper_delay_sec > 0) {
        state_.whisper_elapsed_sec += dt_sec;
    }

    // 5. Evaluate solitude & wake triggers while asleep
    const bool solitude_ok =
        in.allow_wake &&
        !is_lal_prison_context(in.player) &&
        !in.player.blocking_menu_open &&
        !in.player.dialogue_menu_open &&
        !in.player.race_menu_open &&
        !in.player.message_box_open &&
        !in.player.in_combat &&
        in.player.nearby_npcs_solitude == 0 &&
        in.speech.valid &&
        in.speech.speech_queue_size == 0 &&
        in.speech.ms_since_last_audio_ended >= 25000ULL &&
        !in.speech.is_recording_input;

    update_prev_speech();
    if (!solitude_ok) {
        return out;
    }

    std::string trigger_kind;
    if (config_.patron_answer_solitude_speech && speech_finished) {
        trigger_kind = "solitude_speech";
    } else if (pending_anchor_trigger_) {
        const auto cooldown = std::chrono::minutes(config_.patron_anchor_cooldown_minutes);
        if (!has_anchor_triggered_ || (cur_now - last_anchor_trigger_tp_) >= cooldown) {
            trigger_kind = "anchor";
            pending_anchor_trigger_ = false;
        }
    }
    if (trigger_kind.empty() &&
        state_.whisper_elapsed_sec >= static_cast<double>(state_.next_whisper_delay_sec)) {
        trigger_kind = "ambient";
    }

    if (trigger_kind.empty()) {
        return out;
    }

    // 6. Wake patron for solitude whisper + open conversation window
    const DeityInfo* pinfo = find_deity_info(state_.patron_deity_key);
    const bool is_rare = pinfo ? pinfo->is_rare_wintersun_deity : false;
    if (is_rare && !rare_npc_registered_) {
        out.need_register_rare_npc = true;
        out.register_spec.name = state_.patron_entity_name;
        out.register_spec.display_name = state_.patron_display_name_ru;
        out.register_spec.voice_id =
            (hints_match_current_patron() && !hints_.patron_voice_id.empty())
                ? hints_.patron_voice_id
                : (pinfo ? pinfo->default_voice_id : std::string("malecondescending"));
        out.register_spec.conversation_mode = "private";
        out.register_spec.language = "ru";
        rare_npc_registered_ = true;
    }

    out.need_ensure_statue_mapping = true;
    out.ensure_deity_key = state_.patron_deity_key;
    out.ensure_entity_name = state_.patron_entity_name;

    out.hold_changed = true;
    out.hold_value = true;
    out.hold_deity_key = state_.patron_deity_key;

    if (!in.patron_already_active_in_tracker) {
        out.need_enable_patron_entity = true;
        out.enable_entity_name = state_.patron_entity_name;
    }

    out.fire_narration = true;
    out.narration_entity_name = state_.patron_entity_name;
    out.narration_voice_effect_id =
        (state_.faith_state == static_cast<uint8_t>(PatronFaithState::Apostate))
            ? config_.patron_effect_apostate
            : config_.patron_effect_normal;
    out.narration_cue_ru = select_cue_ru(trigger_kind, in.player, in.nearest_live_event_ru);

    ++state_.whispers_delivered;
    state_.last_whisper_game_days = in.current_game_days;
    last_whisper_tp_ = cur_now;
    state_.whisper_elapsed_sec = 0.0;
    state_.next_whisper_delay_sec = sample_whisper_delay_sec();
    if (trigger_kind == "anchor") {
        last_anchor_trigger_tp_ = cur_now;
        has_anchor_triggered_ = true;
    }
    window_open_ = true;
    window_opened_tp_ = cur_now;
    window_last_activity_tp_ = cur_now;
    window_idle_sec_ = 0.0;

    PatronPendingEvent wh_ev;
    wh_ev.kind = PatronPendingEvent::Kind::WhisperFired;
    wh_ev.trigger_kind = std::move(trigger_kind);
    wh_ev.favor_pct = in.wintersun.favor_pct;
    wh_ev.is_rare_wintersun_deity = is_rare;
    wh_ev.player_snapshot = in.player;
    wh_ev.resolved_terrain_id = in.resolved_terrain_id;
    out.events.push_back(std::move(wh_ev));

    return out;
}

}  // namespace skylive::skse
