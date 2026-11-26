#ifdef SKYLIVE_WITH_COMMONLIB

#include "commonlib_backend.hpp"
#include "skylive_skse/bridge_config.hpp"
#include "skylive_skse/cosave_codec.hpp"
#include "skylive_skse/runtime_bridge.hpp"

#include <RE/Skyrim.h>
#include <SKSE/SKSE.h>
#include <spdlog/sinks/basic_file_sink.h>

#include <atomic>
#include <chrono>
#include <condition_variable>
#include <exception>
#include <filesystem>
#include <memory>
#include <mutex>
#include <string>
#include <thread>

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

class SkyLivePluginHost final :
    public RE::BSTEventSink<RE::TESDeathEvent>,
    public RE::BSTEventSink<RE::TESContainerChangedEvent>,
    public RE::BSTEventSink<RE::TESCellFullyLoadedEvent> {
public:
    static SkyLivePluginHost& get() {
        static SkyLivePluginHost inst;
        return inst;
    }

    ~SkyLivePluginHost() override {
        stop_pump_loop();
        if (bridge_) {
            bridge_->stop_worker();
        }
    }

    void init_on_data_loaded() {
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
    }

    void on_new_game() {
        if (!bridge_) return;
        double days = 0.0;
        if (auto* cal = RE::Calendar::GetSingleton()) {
            days = static_cast<double>(cal->GetDaysPassed());
        }
        bridge_->on_new_game(days);
    }

    void on_post_load_game(bool load_ok) {
        if (!load_ok || !bridge_) return;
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
        if (bridge_) bridge_->on_revert();
    }

    RE::BSEventNotifyControl ProcessEvent(
        const RE::TESDeathEvent* a_event,
        RE::BSTEventSource<RE::TESDeathEvent>*
    ) override {
        if (!bridge_ || !a_event || !a_event->dead) return RE::BSEventNotifyControl::kContinue;
        auto* victim_ref = a_event->actorDying.get();
        auto* victim_actor = victim_ref ? victim_ref->As<RE::Actor>() : nullptr;
        if (!victim_actor || victim_actor->IsPlayerRef()) {
            return RE::BSEventNotifyControl::kContinue;
        }
        auto* base_form = victim_actor->GetActorBase();
        EngineFormKey vkey = extract_form_key(base_form);
        if (vkey.empty()) {
            vkey = extract_form_key(victim_actor);
        }
        if (vkey.empty()) {
            return RE::BSEventNotifyControl::kContinue;
        }
        EngineFormKey kkey{};
        std::string killer_desc;
        if (auto* killer_ref = a_event->actorKiller.get()) {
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
        if (auto* ws = victim_actor->GetWorldspace(); ws && ws->GetFormEditorID()) {
            sol = (std::string_view(ws->GetFormEditorID()) == "DLC2SolstheimWorld");
        }
        bridge_->on_engine_npc_death(vkey, kkey, killer_desc, pos.x, pos.y, sol);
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

    std::mutex pump_mtx_;
    std::condition_variable pump_cv_;
    std::thread pump_thread_;
    bool pump_running_ = false;
    std::atomic<bool> pump_in_flight_{false};
    uint32_t pump_interval_ms_ = 500;

    void start_pump_loop() {
        stop_pump_loop();
        {
            std::lock_guard<std::mutex> lk(pump_mtx_);
            pump_running_ = true;
        }
        pump_thread_ = std::thread([this] { pump_scheduler_loop(); });
    }

    void stop_pump_loop() {
        {
            std::lock_guard<std::mutex> lk(pump_mtx_);
            if (!pump_running_) return;
            pump_running_ = false;
        }
        pump_cv_.notify_all();
        if (pump_thread_.joinable()) {
            pump_thread_.join();
        }
    }

    void pump_scheduler_loop() {
        std::unique_lock<std::mutex> lk(pump_mtx_);
        while (pump_running_) {
            pump_cv_.wait_for(lk, std::chrono::milliseconds(pump_interval_ms_), [this] {
                return !pump_running_;
            });
            if (!pump_running_) break;
            if (!bridge_ || !bridge_->is_world_initialized()) continue;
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
        auto log_dir = SKSE::log::log_directory();
        if (!log_dir) {
            return;
        }
        std::error_code ec;
        std::filesystem::create_directories(*log_dir, ec);
        const auto log_path = *log_dir / "SkyLiveSKSE.log";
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
    if (auto* ser = SKSE::GetSerializationInterface()) {
        ser->SetUniqueID(skylive::skse::kCosavePluginId);
        ser->SetSaveCallback(skse_save_callback);
        ser->SetLoadCallback(skse_load_callback);
        ser->SetRevertCallback(skse_revert_callback);
    }
    return true;
}

#endif  // SKYLIVE_WITH_COMMONLIB
