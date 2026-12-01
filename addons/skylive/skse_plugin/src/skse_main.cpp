#ifdef SKYLIVE_WITH_COMMONLIB

#include "commonlib_backend.hpp"
#include "skylive_skse/bridge_config.hpp"
#include "skylive_skse/cosave_codec.hpp"
#include "skylive_skse/npc_sight.hpp"
#include "skylive_skse/runtime_bridge.hpp"

#include <RE/Skyrim.h>
#include <SKSE/SKSE.h>
#include <spdlog/sinks/basic_file_sink.h>

#include <algorithm>
#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <exception>
#include <filesystem>
#include <memory>
#include <mutex>
#include <string>
#include <thread>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace {

using namespace skylive::skse;

struct SkseCosaveWriterAdapter final : ICosaveWriter {
    SKSE::SerializationInterface* intfc = nullptr;
    explicit SkseCosaveWriterAdapter(SKSE::SerializationInterface* a_intfc) : intfc(a_intfc) {}
    bool write_record(uint32_t type, uint32_t version, const void* buf, uint32_t length) override {
        return intfc && intfc->WriteRecord(type, version, buf, length);
    }
};

struct SkseCosaveReaderAdapter final : ICosaveReader {
    SKSE::SerializationInterface* intfc = nullptr;
    explicit SkseCosaveReaderAdapter(SKSE::SerializationInterface* a_intfc) : intfc(a_intfc) {}
    bool get_next_record_info(uint32_t& type, uint32_t& version, uint32_t& length) override {
        return intfc && intfc->GetNextRecordInfo(type, version, length);
    }
    uint32_t read_record_data(void* buf, uint32_t length) override {
        return intfc ? intfc->ReadRecordData(buf, length) : 0U;
    }
};

EngineFormKey extract_form_key(const RE::TESForm* form) {
    if (!form) return {};
    const uint32_t raw_id = form->GetFormID();
    const uint32_t mod_idx = (raw_id >> 24) & 0xFFU;
    if (mod_idx == 0xFFU) {
        return {};
    }
    const auto* file = form->GetFile(0);
    if (!file) {
        return {};
    }
    const uint32_t local_id = (mod_idx == 0xFEU) ? (raw_id & 0x00000FFFU) : (raw_id & 0x00FFFFFFU);
    return EngineFormKey{std::string(file->GetFilename()), local_id};
}

std::string safe_cstr_main(const char* s) {
    return s ? std::string(s) : std::string();
}

double dist3_sq(const SightVec3& a, const SightVec3& b) {
    const double dx = static_cast<double>(b.x) - static_cast<double>(a.x);
    const double dy = static_cast<double>(b.y) - static_cast<double>(a.y);
    const double dz = static_cast<double>(b.z) - static_cast<double>(a.z);
    return dx * dx + dy * dy + dz * dz;
}

std::vector<RE::TESObjectCELL*> collect_attached_cells_for_sight(
    RE::PlayerCharacter* player,
    float broad_radius
) {
    std::vector<RE::TESObjectCELL*> cells;
    if (!player) {
        return cells;
    }
    auto* parent_cell = player->GetParentCell();
    if (!parent_cell) {
        return cells;
    }
    if (parent_cell->IsInteriorCell()) {
        cells.push_back(parent_cell);
        return cells;
    }
    cells.reserve(10);
    auto add_cell = [&cells](RE::TESObjectCELL* cell) {
        if (!cell || cell->IsInteriorCell() || !cell->IsAttached()) {
            return;
        }
        if (std::find(cells.begin(), cells.end(), cell) == cells.end()) {
            cells.push_back(cell);
        }
    };
    add_cell(parent_cell);
    if (auto* ws = player->GetWorldspace()) {
        add_cell(ws->persistentCell);
    }
    if (auto* tes = RE::TES::GetSingleton()) {
        const RE::NiPoint3 ppos = player->GetPosition();
        const float step = std::min(broad_radius, 4096.0f);
        for (int sx = -1; sx <= 1; ++sx) {
            for (int sy = -1; sy <= 1; ++sy) {
                if (sx == 0 && sy == 0) {
                    continue;
                }
                const RE::NiPoint3 probe{
                    ppos.x + static_cast<float>(sx) * step,
                    ppos.y + static_cast<float>(sy) * step,
                    ppos.z
                };
                add_cell(tes->GetCell(probe));
            }
        }
    }
    return cells;
}

class SkyLivePluginHost final :
    public RE::BSTEventSink<RE::TESDeathEvent>,
    public RE::BSTEventSink<RE::TESContainerChangedEvent>,
    public RE::BSTEventSink<RE::TESCellFullyLoadedEvent> {
public:
    static SkyLivePluginHost& get() {
        static auto* inst = new SkyLivePluginHost();
        return *inst;
    }

    ~SkyLivePluginHost() override {
        stop_pump_loop(false);
    }

    void init_on_data_loaded() {
        try {
            const std::string ini_path = "Data/SKSE/Plugins/SkyLiveSKSE.ini";
            BridgeConfig cfg;
            if (std::filesystem::exists(ini_path)) {
                cfg = load_bridge_config_ini(ini_path);
            } else {
                cfg.data_dir = "src/skylive/data";
                cfg.config_dir = "src/skylive/configs";
                cfg.worldgen_sklv_path = "Data/SKSE/Plugins/SkyLive/worldgen_state.sklv";
                cfg.sandbox_manifest_path = "Data/SKSE/Plugins/SkyLive/skylive_sandbox_manifest.json";
            }
            SandboxManifestData manifest{};
            if (std::filesystem::exists(cfg.sandbox_manifest_path)) {
                manifest = load_sandbox_manifest_json(cfg.sandbox_manifest_path);
            }

            manifest_ = manifest;
            backend_ = std::make_unique<CommonLibBackend>(manifest_);
            bridge_ = std::make_unique<SkyLiveRuntimeBridge>(*backend_);
            bridge_->initialize(cfg, manifest_);
            bridge_->start_worker();
            pump_interval_ms_ = std::max<uint32_t>(250U, cfg.worker_poll_ms * 2U);

            if (auto* holder = RE::ScriptEventSourceHolder::GetSingleton()) {
                holder->AddEventSink<RE::TESDeathEvent>(this);
                holder->AddEventSink<RE::TESContainerChangedEvent>(this);
                holder->AddEventSink<RE::TESCellFullyLoadedEvent>(this);
            }
            start_pump_loop();
        } catch (const std::exception& ex) {
            SKSE::log::critical("SkyLive init_on_data_loaded failed: {}", ex.what());
        } catch (...) {
            SKSE::log::critical("SkyLive init_on_data_loaded failed with unknown exception");
        }
    }

    void on_new_game() {
        schedule_sight_refresh();
        if (!bridge_) return;
        double days = 0.0;
        if (auto* cal = RE::Calendar::GetSingleton()) {
            days = static_cast<double>(cal->GetDaysPassed());
        }
        bridge_->on_new_game(days);
    }

    void on_post_load_game(bool load_ok) {
        if (!load_ok) return;
        schedule_sight_refresh();
        if (!bridge_) return;
        if (!bridge_->is_world_initialized()) {
            on_new_game();
        } else {
            bridge_->sync_loaded_resident_replacements();
        }
    }

    void on_save(SKSE::SerializationInterface* a_intfc) {
        if (!bridge_ || !a_intfc) return;
        SkseCosaveWriterAdapter writer{a_intfc};
        (void)bridge_->on_save(writer);
    }

    void on_load(SKSE::SerializationInterface* a_intfc) {
        if (!bridge_ || !a_intfc) return;
        SkseCosaveReaderAdapter reader{a_intfc};
        (void)bridge_->on_load(reader);
    }

    void on_revert() {
        {
            std::lock_guard<std::mutex> lk(sight_mtx_);
            sight_snap_.reset();
        }
        if (bridge_) bridge_->on_revert();
    }

    void schedule_sight_refresh() {
        if (auto* tasks = SKSE::GetTaskInterface()) {
            tasks->AddTask([] {
                auto* ui = RE::UI::GetSingleton();
                if (!ui || ui->IsMenuOpen(RE::MainMenu::MENU_NAME) || ui->IsMenuOpen(RE::LoadingMenu::MENU_NAME)) {
                    return;
                }
                if (!RE::PlayerCharacter::GetSingleton()) {
                    return;
                }
                SkyLivePluginHost::get().refresh_sight_on_main_thread();
            });
        }
    }

    std::shared_ptr<const WorldSightSnapshot> get_sight_snapshot() const {
        std::lock_guard<std::mutex> lk(sight_mtx_);
        return sight_snap_;
    }

    void refresh_sight_on_main_thread() {
        auto* player = RE::PlayerCharacter::GetSingleton();
        if (!player || !player->GetParentCell()) {
            return;
        }

        auto snap = std::make_shared<WorldSightSnapshot>();
        snap->player_form_id = player->GetFormID();
        const RE::NiPoint3 ppos = player->GetPosition();
        snap->player_pos = SightVec3{ppos.x, ppos.y, ppos.z};
        snap->player_angle_z_rad = player->GetAngleZ();

        std::unordered_map<uint32_t, RE::TESObjectREFR*> ref_by_id;
        std::unordered_set<uint32_t> seen_actors;
        std::unordered_set<uint32_t> seen_landmarks;

        auto* pcell = player->GetParentCell();
        auto* pws = player->GetWorldspace();
        const bool p_interior = pcell && pcell->IsInteriorCell();

        auto ingest_actor = [&](RE::Actor* actor) {
            if (!actor || actor->IsPlayerRef()) {
                return;
            }
            const uint32_t fid = actor->GetFormID();
            if (fid == 0U || !seen_actors.insert(fid).second) {
                return;
            }
            if (actor->IsDisabled() || actor->IsDeleted() || !actor->Get3D()) {
                return;
            }
            auto* acell = actor->GetParentCell();
            if (!acell || !acell->IsAttached()) {
                return;
            }
            if (p_interior) {
                if (acell != pcell) {
                    return;
                }
            } else {
                if (acell->IsInteriorCell()) {
                    return;
                }
                if (pws && actor->GetWorldspace() != pws) {
                    return;
                }
            }
            if (auto* race = actor->GetRace()) {
                if ((race->GetFormID() & 0x00FFFFFFU) == 0x0010760AU) {
                    return;
                }
                const std::string red = safe_cstr_main(race->GetFormEditorID());
                if (red == "ManakinRace" || red == "MannequinRace") {
                    return;
                }
            }
            const RE::NiPoint3 apos = actor->GetPosition();
            const SightVec3 svec{apos.x, apos.y, apos.z};
            if (dist3_sq(snap->player_pos, svec) > (1800.0 * 1800.0)) {
                return;
            }
            std::string dname = safe_cstr_main(actor->GetDisplayFullName());
            if (dname.empty()) {
                return;
            }

            SightActor sa{};
            sa.form_id = fid;
            sa.display_name = std::move(dname);
            if (auto* race = actor->GetRace()) {
                sa.race_editor_id = safe_cstr_main(race->GetFormEditorID());
                sa.race_name = safe_cstr_main(race->GetFullName());
            }
            sa.pos = svec;
            sa.angle_z_rad = actor->GetAngleZ();
            sa.is_npc_race = actor->HasKeywordString("ActorTypeNPC");
            sa.is_animal = actor->HasKeywordString("ActorTypeAnimal");
            sa.is_creature = actor->HasKeywordString("ActorTypeCreature");
            sa.is_dead = actor->IsDead(true);
            sa.is_in_combat = actor->IsInCombat();
            sa.is_sneaking = actor->IsSneaking();
            if (const auto* st = actor->AsActorState()) {
                const auto ss = st->GetSitSleepState();
                sa.is_sitting = (ss == RE::SIT_SLEEP_STATE::kIsSitting);
                sa.is_sleeping = (ss == RE::SIT_SLEEP_STATE::kIsSleeping);
            }
            ref_by_id.emplace(fid, actor);
            snap->actors.push_back(std::move(sa));
        };

        if (auto* plists = RE::ProcessLists::GetSingleton()) {
            for (const auto& handle : plists->highActorHandles) {
                if (auto actor_ptr = handle.get()) {
                    ingest_actor(actor_ptr.get());
                }
            }
        }

        const auto cells = collect_attached_cells_for_sight(player, 2200.0f);
        auto visit_ref = [&](RE::TESObjectREFR& ref) -> RE::BSContainer::ForEachResult {
            if (ref.IsDisabled() || ref.IsDeleted() || !ref.Get3D()) {
                return RE::BSContainer::ForEachResult::kContinue;
            }
            if (auto* actor = ref.As<RE::Actor>()) {
                ingest_actor(actor);
                return RE::BSContainer::ForEachResult::kContinue;
            }
            const uint32_t fid = ref.GetFormID();
            if (fid == 0U || seen_landmarks.contains(fid)) {
                return RE::BSContainer::ForEachResult::kContinue;
            }
            const RE::NiPoint3 rpos = ref.GetPosition();
            const SightVec3 svec{rpos.x, rpos.y, rpos.z};
            if (dist3_sq(snap->player_pos, svec) > (2200.0 * 2200.0)) {
                return RE::BSContainer::ForEachResult::kContinue;
            }

            const auto ftype = ref.GetFormType();
            auto* base = ref.GetBaseObject();
            const std::string edid = base ? safe_cstr_main(base->GetFormEditorID()) : std::string();
            const std::string dname = safe_cstr_main(ref.GetDisplayFullName());
            if (dname.empty()) {
                return RE::BSContainer::ForEachResult::kContinue;
            }

            if (ftype == RE::FormType::Door) {
                std::string dest_cell;
                bool has_tp = false;
                if (const auto* tp = ref.extraList.GetByType<RE::ExtraTeleport>()) {
                    if (tp->teleportData) {
                        has_tp = true;
                        if (auto linked = tp->teleportData->linkedDoor.get()) {
                            if (auto* lcell = linked->GetParentCell()) {
                                dest_cell = safe_cstr_main(lcell->GetFullName());
                            }
                        }
                    }
                }
                if (has_tp || (dname != "Дверь" && dname != "Door")) {
                    seen_landmarks.insert(fid);
                    ref_by_id.emplace(fid, &ref);
                    snap->landmarks.push_back(SightLandmark{
                        fid, dname, "вход", std::move(dest_cell), svec, false
                    });
                }
            } else if (ftype == RE::FormType::Activator) {
                if (!is_ignored_activator_landmark(dname, edid)) {
                    seen_landmarks.insert(fid);
                    ref_by_id.emplace(fid, &ref);
                    snap->landmarks.push_back(SightLandmark{
                        fid, dname, "святилище", "", svec, false
                    });
                }
            } else if (ftype == RE::FormType::Furniture) {
                if (is_notable_furniture_landmark(dname, edid)) {
                    seen_landmarks.insert(fid);
                    ref_by_id.emplace(fid, &ref);
                    snap->landmarks.push_back(SightLandmark{
                        fid, dname, "объект", "", svec, false
                    });
                }
            }
            return RE::BSContainer::ForEachResult::kContinue;
        };

        for (RE::TESObjectCELL* cell : cells) {
            cell->ForEachReferenceInRange(ppos, 1400.0f, visit_ref);
        }

        // Crosshair target
        if (auto* pick = RE::CrosshairPickData::GetSingleton()) {
            RE::TESObjectREFRPtr target = pick->targetActor.get();
            if (!target) {
                target = pick->target.get();
            }
            if (target && !target->IsDisabled() && !target->IsDeleted() && target->Get3D()) {
                auto* t_actor = target->As<RE::Actor>();
                if (!t_actor || !t_actor->IsPlayerRef()) {
                    const RE::NiPoint3 tpos = target->GetPosition();
                    const SightVec3 svec{tpos.x, tpos.y, tpos.z};
                    if (dist3_sq(snap->player_pos, svec) <= (1600.0 * 1600.0)) {
                        const std::string tname = safe_cstr_main(target->GetDisplayFullName());
                        if (!tname.empty()) {
                            snap->crosshair.valid = true;
                            snap->crosshair.form_id = target->GetFormID();
                            snap->crosshair.name = tname;
                            snap->crosshair.pos = svec;
                            snap->crosshair.is_actor = (t_actor != nullptr);
                            if (t_actor) {
                                std::string r_edid;
                                std::string r_name;
                                if (auto* r = t_actor->GetRace()) {
                                    r_edid = safe_cstr_main(r->GetFormEditorID());
                                    r_name = safe_cstr_main(r->GetFullName());
                                }
                                snap->crosshair.species_ru = classify_russian_species(
                                    r_edid,
                                    r_name,
                                    tname,
                                    t_actor->HasKeywordString("ActorTypeNPC"),
                                    t_actor->HasKeywordString("ActorTypeAnimal"),
                                    t_actor->HasKeywordString("ActorTypeCreature")
                                );
                                snap->crosshair.is_animal_or_creature = !snap->crosshair.species_ru.empty();
                            }
                            ref_by_id.emplace(snap->crosshair.form_id, target.get());
                        }
                    }
                }
            }
        }

        // Sort actors and landmarks by distance to player before capped LOS raycasts
        std::sort(snap->actors.begin(), snap->actors.end(), [&](const SightActor& a, const SightActor& b) {
            return dist3_sq(snap->player_pos, a.pos) < dist3_sq(snap->player_pos, b.pos);
        });
        std::sort(snap->landmarks.begin(), snap->landmarks.end(), [&](const SightLandmark& a, const SightLandmark& b) {
            return dist3_sq(snap->player_pos, a.pos) < dist3_sq(snap->player_pos, b.pos);
        });

        // Player LOS for up to 32 closest actors (within 1800u) and 28 closest landmarks (within 2200u)
        size_t p_actor_los = 0;
        for (auto& sa : snap->actors) {
            if (p_actor_los >= 32U) break;
            if (dist3_sq(snap->player_pos, sa.pos) > (1800.0 * 1800.0)) continue;
            if (auto it = ref_by_id.find(sa.form_id); it != ref_by_id.end() && it->second) {
                bool arg2 = false;
                sa.player_los = player->HasLineOfSight(it->second, arg2);
                if (sa.player_los) {
                    snap->visible_pairs.insert(pack_los_key(snap->player_form_id, sa.form_id));
                }
                ++p_actor_los;
            }
        }
        snap->observers_with_los.insert(snap->player_form_id);

        size_t p_lm_los = 0;
        for (auto& lm : snap->landmarks) {
            if (p_lm_los >= 28U) break;
            if (auto it = ref_by_id.find(lm.form_id); it != ref_by_id.end() && it->second) {
                bool arg2 = false;
                lm.player_los = player->HasLineOfSight(it->second, arg2);
                if (lm.player_los) {
                    snap->visible_pairs.insert(pack_los_key(snap->player_form_id, lm.form_id));
                }
                ++p_lm_los;
            }
        }
        if (snap->crosshair.valid) {
            if (auto it = ref_by_id.find(snap->crosshair.form_id); it != ref_by_id.end() && it->second) {
                bool arg2 = false;
                if (player->HasLineOfSight(it->second, arg2)) {
                    snap->visible_pairs.insert(pack_los_key(snap->player_form_id, snap->crosshair.form_id));
                }
            }
        }

        // Per-NPC true LOS: up to 10 closest living ActorTypeNPC within 1050u,
        // each checking closest targets relative to that observer
        size_t obs_cnt = 0;
        for (const auto& obs : snap->actors) {
            if (obs_cnt >= 10U) break;
            if (!obs.is_npc_race || obs.is_dead) continue;
            if (dist3_sq(snap->player_pos, obs.pos) > (1050.0 * 1050.0)) continue;
            auto oit = ref_by_id.find(obs.form_id);
            if (oit == ref_by_id.end() || !oit->second) continue;
            auto* obs_actor = oit->second->As<RE::Actor>();
            if (!obs_actor) continue;

            struct ObsTarget {
                uint32_t id = 0;
                double d2 = 0.0;
            };
            std::vector<ObsTarget> obs_targets;
            obs_targets.reserve(24U);
            std::unordered_set<uint32_t> obs_seen;
            for (const auto& sa : snap->actors) {
                if (sa.form_id == 0U || sa.form_id == obs.form_id) continue;
                const double d2 = dist3_sq(obs.pos, sa.pos);
                if (d2 <= (1450.0 * 1450.0) && obs_seen.insert(sa.form_id).second) {
                    obs_targets.push_back(ObsTarget{sa.form_id, d2});
                }
            }
            if (snap->crosshair.valid && snap->crosshair.form_id != 0U &&
                snap->crosshair.form_id != obs.form_id &&
                obs_seen.insert(snap->crosshair.form_id).second) {
                obs_targets.push_back(ObsTarget{
                    snap->crosshair.form_id, dist3_sq(obs.pos, snap->crosshair.pos)});
            }
            std::sort(obs_targets.begin(), obs_targets.end(), [](const ObsTarget& l, const ObsTarget& r) {
                return l.d2 < r.d2;
            });
            if (obs_targets.size() > 14U) {
                obs_targets.resize(14U);
            }

            std::vector<ObsTarget> obs_lms;
            obs_lms.reserve(snap->landmarks.size());
            for (const auto& lm : snap->landmarks) {
                if (lm.form_id == 0U) continue;
                const double d2 = dist3_sq(obs.pos, lm.pos);
                if (d2 <= (1100.0 * 1100.0) && obs_seen.insert(lm.form_id).second) {
                    obs_lms.push_back(ObsTarget{lm.form_id, d2});
                }
            }
            std::sort(obs_lms.begin(), obs_lms.end(), [](const ObsTarget& l, const ObsTarget& r) {
                return l.d2 < r.d2;
            });
            if (obs_lms.size() > 8U) {
                obs_lms.resize(8U);
            }

            snap->observers_with_los.insert(obs.form_id);
            for (const auto& ot : obs_targets) {
                auto tit = ref_by_id.find(ot.id);
                if (tit == ref_by_id.end() || !tit->second) continue;
                bool arg2 = false;
                if (obs_actor->HasLineOfSight(tit->second, arg2)) {
                    snap->visible_pairs.insert(pack_los_key(obs.form_id, ot.id));
                }
            }
            for (const auto& ol : obs_lms) {
                auto tit = ref_by_id.find(ol.id);
                if (tit == ref_by_id.end() || !tit->second) continue;
                bool arg2 = false;
                if (obs_actor->HasLineOfSight(tit->second, arg2)) {
                    snap->visible_pairs.insert(pack_los_key(obs.form_id, ol.id));
                }
            }
            ++obs_cnt;
        }

        {
            std::lock_guard<std::mutex> lk(sight_mtx_);
            sight_snap_ = std::move(snap);
        }
    }

    RE::BSEventNotifyControl ProcessEvent(
        const RE::TESDeathEvent* a_event,
        RE::BSTEventSource<RE::TESDeathEvent>*
    ) override {
        if (!bridge_ || !a_event || !a_event->dead) return RE::BSEventNotifyControl::kContinue;
        auto victim_handle = a_event->actorDying;
        auto killer_handle = a_event->actorKiller;
        if (auto* tasks = SKSE::GetTaskInterface()) {
            tasks->AddTask([victim_handle, killer_handle]() {
                auto& host = SkyLivePluginHost::get();
                if (!host.bridge_) return;
                auto* victim_ref = victim_handle.get();
                auto* victim_actor = victim_ref ? victim_ref->As<RE::Actor>() : nullptr;
                if (!victim_actor || victim_actor->IsPlayerRef()) {
                    return;
                }
                auto* base_form = victim_actor->GetActorBase();
                EngineFormKey vkey = extract_form_key(base_form);
                if (vkey.empty()) {
                    vkey = extract_form_key(victim_actor);
                }
                if (vkey.empty()) {
                    return;
                }
                EngineFormKey kkey{};
                std::string killer_desc;
                if (auto* killer_ref = killer_handle.get()) {
                    if (auto* k_actor = killer_ref->As<RE::Actor>()) {
                        if (k_actor->IsPlayerRef()) {
                            killer_desc = "Путник (Игрок)";
                        } else {
                            kkey = extract_form_key(k_actor->GetActorBase());
                            if (kkey.empty()) {
                                kkey = extract_form_key(k_actor);
                            }
                            const char* kname = k_actor->GetDisplayFullName();
                            killer_desc = kname ? kname : "";
                        }
                    }
                }
                const auto pos = victim_actor->GetPosition();
                bool sol = false;
                if (auto* ws = victim_actor->GetWorldspace()) {
                    const char* wsedid = ws->GetFormEditorID();
                    sol = (wsedid && std::string_view(wsedid) == "DLC2SolstheimWorld") ||
                          ((ws->GetFormID() >> 24U) == 0x04U);
                }
                host.bridge_->on_engine_npc_death(vkey, kkey, killer_desc, pos.x, pos.y, sol);
            });
        }
        return RE::BSEventNotifyControl::kContinue;
    }

    RE::BSEventNotifyControl ProcessEvent(
        const RE::TESContainerChangedEvent* a_event,
        RE::BSTEventSource<RE::TESContainerChangedEvent>*
    ) override {
        if (!bridge_ || !a_event) return RE::BSEventNotifyControl::kContinue;
        // Track gold loot pickups (`0x0000000F`) into tracked online squads
        if (a_event->baseObj == 0x0000000FU && a_event->itemCount > 0) {
            if (auto* dst_form = RE::TESForm::LookupByID(a_event->newContainer)) {
                if (auto* dst_actor = dst_form->As<RE::Actor>()) {
                    auto* base = dst_actor->GetActorBase();
                    EngineFormKey akey = extract_form_key(base);
                    if (akey.empty()) {
                        akey = extract_form_key(dst_actor);
                    }
                    if (akey.empty()) {
                        return RE::BSEventNotifyControl::kContinue;
                    }
                    uint32_t sq_id = 0;
                    bridge_->with_world_read([&](const skylive::SkyLiveWorld& w) {
                        if (const auto* n = w.find_active_npc_by_form_key(akey.to_string())) {
                            sq_id = n->squad_id;
                        }
                    });
                    if (sq_id != 0) {
                        bridge_->on_engine_squad_loot(sq_id, a_event->itemCount, 0);
                    }
                }
            }
        }
        return RE::BSEventNotifyControl::kContinue;
    }

    RE::BSEventNotifyControl ProcessEvent(
        const RE::TESCellFullyLoadedEvent* a_event,
        RE::BSTEventSource<RE::TESCellFullyLoadedEvent>*
    ) override {
        if (!a_event || !a_event->cell || !bridge_ || !bridge_->is_world_initialized()) {
            return RE::BSEventNotifyControl::kContinue;
        }
        if (auto* tasks = SKSE::GetTaskInterface()) {
            tasks->AddTask([] {
                auto* ui = RE::UI::GetSingleton();
                if (!ui || ui->IsMenuOpen(RE::MainMenu::MENU_NAME) || ui->IsMenuOpen(RE::LoadingMenu::MENU_NAME)) {
                    return;
                }
                if (!RE::PlayerCharacter::GetSingleton()) {
                    return;
                }
                auto& host = SkyLivePluginHost::get();
                if (host.bridge_ && host.bridge_->is_world_initialized()) {
                    host.bridge_->sync_loaded_resident_replacements();
                }
            });
        }
        return RE::BSEventNotifyControl::kContinue;
    }

private:
    SandboxManifestData manifest_{};
    std::unique_ptr<CommonLibBackend> backend_;
    std::unique_ptr<SkyLiveRuntimeBridge> bridge_;

    mutable std::mutex sight_mtx_;
    std::shared_ptr<const WorldSightSnapshot> sight_snap_;

    std::mutex pump_mtx_;
    std::condition_variable pump_cv_;
    std::thread pump_thread_;
    bool pump_running_ = false;
    std::atomic<bool> pump_in_flight_{false};
    uint32_t pump_interval_ms_ = 500;

    void start_pump_loop() {
        stop_pump_loop(true);
        {
            std::lock_guard<std::mutex> lk(pump_mtx_);
            pump_running_ = true;
        }
        pump_thread_ = std::thread([this] { pump_scheduler_loop(); });
    }

    void stop_pump_loop(bool join_thread = true) {
        {
            std::lock_guard<std::mutex> lk(pump_mtx_);
            if (!pump_running_) return;
            pump_running_ = false;
        }
        pump_cv_.notify_all();
        if (pump_thread_.joinable()) {
            if (join_thread) {
                pump_thread_.join();
            } else {
                pump_thread_.detach();
            }
        }
    }

    void pump_scheduler_loop() {
        std::unique_lock<std::mutex> lk(pump_mtx_);
        while (pump_running_) {
            pump_cv_.wait_for(lk, std::chrono::milliseconds(pump_interval_ms_), [this] {
                return !pump_running_;
            });
            if (!pump_running_) break;
            if (pump_in_flight_.exchange(true)) continue;

            if (auto* tasks = SKSE::GetTaskInterface()) {
                tasks->AddTask([] {
                    struct FlightResetGuard {
                        std::atomic<bool>& flag;
                        ~FlightResetGuard() { flag.store(false); }
                    } guard{SkyLivePluginHost::get().pump_in_flight_};

                    auto* ui = RE::UI::GetSingleton();
                    if (!ui || ui->IsMenuOpen(RE::MainMenu::MENU_NAME) || ui->IsMenuOpen(RE::LoadingMenu::MENU_NAME) || ui->GameIsPaused()) {
                        return;
                    }
                    if (!RE::PlayerCharacter::GetSingleton()) {
                        return;
                    }
                    auto& host = SkyLivePluginHost::get();
                    host.refresh_sight_on_main_thread();
                    if (host.bridge_ && host.bridge_->is_world_initialized()) {
                        host.bridge_->pump_main_thread();
                    }
                });
            } else {
                pump_in_flight_.store(false);
            }
        }
    }
};

RE::BSFixedString papyrus_describe_npc_sight(RE::StaticFunctionTag*, RE::Actor* a_observer) {
    const uint32_t obs_id = a_observer ? a_observer->GetFormID() : 0U;
    auto snap = SkyLivePluginHost::get().get_sight_snapshot();
    if (!snap) {
        return RE::BSFixedString("");
    }
    const std::string text = skylive::skse::format_npc_sight_russian(*snap, obs_id);
    return RE::BSFixedString(text.c_str());
}

RE::BSFixedString papyrus_get_pointable_entities_json(RE::StaticFunctionTag*) {
    auto snap = SkyLivePluginHost::get().get_sight_snapshot();
    if (!snap) {
        return RE::BSFixedString("[]");
    }
    const std::string json = skylive::skse::format_pointable_entities_json(*snap);
    return RE::BSFixedString(json.c_str());
}

bool register_skylive_sight_papyrus(RE::BSScript::IVirtualMachine* a_vm) {
    if (!a_vm) {
        return false;
    }
    a_vm->RegisterFunction("DescribeNpcSight", "SkyLiveSight", papyrus_describe_npc_sight, true);
    a_vm->RegisterFunction("GetPointableEntitiesJson", "SkyLiveSight", papyrus_get_pointable_entities_json, true);
    SKSE::log::info("SkyLiveSight Papyrus native registered (DescribeNpcSight, GetPointableEntitiesJson)");
    return true;
}

void skse_msg_callback(SKSE::MessagingInterface::Message* a_msg) {
    if (!a_msg) return;
    switch (a_msg->type) {
        case SKSE::MessagingInterface::kDataLoaded:
            SkyLivePluginHost::get().init_on_data_loaded();
            break;
        case SKSE::MessagingInterface::kNewGame:
            SkyLivePluginHost::get().on_new_game();
            break;
        case SKSE::MessagingInterface::kPostLoadGame:
            SkyLivePluginHost::get().on_post_load_game(a_msg->data != nullptr);
            break;
        default:
            break;
    }
}

void skse_save_callback(SKSE::SerializationInterface* a_intfc) {
    SkyLivePluginHost::get().on_save(a_intfc);
}

void skse_load_callback(SKSE::SerializationInterface* a_intfc) {
    SkyLivePluginHost::get().on_load(a_intfc);
}

void skse_revert_callback(SKSE::SerializationInterface*) {
    SkyLivePluginHost::get().on_revert();
}

void init_file_logger() {
    try {
        std::filesystem::path log_dir_path;
        if (auto log_dir = SKSE::log::log_directory()) {
            log_dir_path = *log_dir;
        } else {
            log_dir_path = std::filesystem::path("Data/SKSE/Plugins/SkyLive/runtime");
        }
        std::error_code ec;
        std::filesystem::create_directories(log_dir_path, ec);
        const auto log_path = log_dir_path / "SkyLiveSKSE.log";
        auto sink = std::make_shared<spdlog::sinks::basic_file_sink_mt>(log_path.string(), true);
        auto logger = std::make_shared<spdlog::logger>("global log", std::move(sink));
        logger->set_level(spdlog::level::info);
        logger->flush_on(spdlog::level::info);
        spdlog::set_default_logger(std::move(logger));
        spdlog::set_pattern("[%Y-%m-%d %H:%M:%S.%e] [%l] %v");
    } catch (...) {
    }
}

void sanitize_statue_registry_before_skyrimnet_postload() {
    try {
        const std::string ini_path = "Data/SKSE/Plugins/SkyLiveSKSE.ini";
        BridgeConfig cfg;
        if (std::filesystem::exists(ini_path)) {
            cfg = load_bridge_config_ini(ini_path);
        }
        if (!cfg.enable_statue_proximity || cfg.skyrimnet_entities_dir.empty()) {
            return;
        }
        const std::string reg_path = derive_skyrimnet_content_registry_path(cfg.skyrimnet_entities_dir);
        const size_t removed = sanitize_skyrimnet_content_registry(reg_path, cfg.skyrimnet_entities_dir);
        if (removed > 0) {
            SKSE::log::info(
                "SkyLive statue startup sanitize: cleared {} stale statue activation override(s) from '{}'",
                removed,
                reg_path
            );
        } else {
            SKSE::log::info("SkyLive statue startup sanitize: '{}' already clean", reg_path);
        }
    } catch (const std::exception& ex) {
        SKSE::log::warn("SkyLive statue startup sanitize failed: {}", ex.what());
    } catch (...) {
        SKSE::log::warn("SkyLive statue startup sanitize failed with unknown error");
    }
}

}  // namespace

SKSEPluginInfo(
    .Version = {1, 0, 0, 0},
    .Name = "SkyLiveSKSE",
    .Author = "SkyLive",
    .SupportEmail = "",
    .StructCompatibility = SKSE::StructCompatibility::Independent,
    .RuntimeCompatibility = SKSE::VersionIndependence::AddressLibrary
)

SKSEPluginLoad(const SKSE::LoadInterface* a_skse) {
    SKSE::Init(a_skse);
    init_file_logger();
    SKSE::log::info("SkyLiveSKSE plugin loading");
    sanitize_statue_registry_before_skyrimnet_postload();

    if (auto* msg = SKSE::GetMessagingInterface()) {
        msg->RegisterListener(skse_msg_callback);
    }
    if (auto* pap = SKSE::GetPapyrusInterface()) {
        pap->Register(register_skylive_sight_papyrus);
    }
    if (auto* ser = SKSE::GetSerializationInterface()) {
        ser->SetUniqueID(skylive::skse::kCosavePluginId);
        ser->SetSaveCallback(skse_save_callback);
        ser->SetLoadCallback(skse_load_callback);
        ser->SetRevertCallback(skse_revert_callback);
    }
    return true;
}

#endif  // SKYLIVE_WITH_COMMONLIB
