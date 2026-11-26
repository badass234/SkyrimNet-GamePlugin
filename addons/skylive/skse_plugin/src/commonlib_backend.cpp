#ifdef SKYLIVE_WITH_COMMONLIB

#include "commonlib_backend.hpp"

#include <SKSE/SKSE.h>

#include <algorithm>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>
#include <string_view>
#include <unordered_map>
#include <vector>

namespace skylive::skse {

namespace {

bool is_solstheim_world(RE::TESWorldSpace* ws) {
    if (!ws) return false;
    const char* edid = ws->GetFormEditorID();
    return edid && std::strcmp(edid, "DLC2SolstheimWorld") == 0;
}

bool iequals_ascii(std::string_view a, std::string_view b) {
    if (a.size() != b.size()) {
        return false;
    }
    for (size_t i = 0; i < a.size(); ++i) {
        if (std::tolower(static_cast<unsigned char>(a[i])) !=
            std::tolower(static_cast<unsigned char>(b[i]))) {
            return false;
        }
    }
    return true;
}

bool is_explicit_statue_form(const RE::TESForm* base) {
    if (!base) {
        return false;
    }
    const uint32_t raw_id = base->GetFormID();
    const uint32_t mod_idx = (raw_id >> 24) & 0xFFU;
    if (mod_idx == 0xFFU) {
        return false;
    }
    const auto* file = base->GetFile(0);
    if (!file) {
        return false;
    }
    const uint32_t local_id = (mod_idx == 0xFEU) ? (raw_id & 0x00000FFFU) : (raw_id & 0x00FFFFFFU);
    return local_id == 0x00C179U && iequals_ascii(file->GetFilename(), "alternate start - live another life.esp");
}

EngineFormKey extract_safe_form_key(const RE::TESForm* form) {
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

struct PendingEnableEntry {
    std::uint64_t token = 0;
    std::chrono::steady_clock::time_point deadline{};
};

struct PendingEnableState {
    std::mutex mtx;
    std::uint64_t next_token = 0;
    std::unordered_map<RE::FormID, PendingEnableEntry> in_flight;
    std::unordered_map<RE::FormID, std::uint32_t> broken_anim_strikes;
};

PendingEnableState& pending_enable_state() {
    static PendingEnableState state;
    return state;
}

struct VirtualNpcCallbackState {
    std::mutex mtx;
    std::uint64_t epoch = 1;
    std::vector<VirtualNpcToggleOutcome> outcomes;
    bool has_active_list = false;
    VirtualNpcActiveListSnapshot active_list{};
};

VirtualNpcCallbackState& virtual_npc_callback_state() {
    static VirtualNpcCallbackState state;
    return state;
}

void publish_virtual_npc_active_list(std::uint64_t epoch, VirtualNpcActiveListSnapshot snap) {
    auto& st = virtual_npc_callback_state();
    std::lock_guard<std::mutex> lk(st.mtx);
    if (st.epoch != epoch) {
        return;
    }
    st.active_list = std::move(snap);
    st.has_active_list = true;
}

class VirtualNpcListCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit VirtualNpcListCallback(std::uint64_t epoch) : epoch_(epoch) {}
    ~VirtualNpcListCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        VirtualNpcActiveListSnapshot snap{};
        snap.ready = true;
        if (a_result.IsString()) {
            snap.valid = parse_skyrimnet_active_virtual_npc_names(
                a_result.GetString(),
                snap.active_entity_names
            );
        }
        if (!snap.valid) {
            SKSE::log::warn("SkyLive statue virtual NPC: GetVirtualNPCList() returned invalid result");
        } else {
            SKSE::log::info(
                "SkyLive statue virtual NPC: GetVirtualNPCList() reported {} active non-system virtual NPC(s)",
                snap.active_entity_names.size()
            );
        }
        publish_virtual_npc_active_list(epoch_, std::move(snap));
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::uint64_t epoch_ = 0;
};

void dispatch_get_virtual_npc_list_on_main_thread(std::uint64_t epoch) {
    {
        auto& st = virtual_npc_callback_state();
        std::lock_guard<std::mutex> lk(st.mtx);
        if (st.epoch != epoch) {
            return;
        }
    }
    auto* ui = RE::UI::GetSingleton();
    if (!ui || ui->IsMenuOpen(RE::MainMenu::MENU_NAME) || ui->IsMenuOpen(RE::LoadingMenu::MENU_NAME) ||
        !RE::PlayerCharacter::GetSingleton()) {
        publish_virtual_npc_active_list(epoch, VirtualNpcActiveListSnapshot{false, false, {}});
        return;
    }
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!vm) {
        publish_virtual_npc_active_list(epoch, VirtualNpcActiveListSnapshot{false, false, {}});
        return;
    }
    const RE::BSFixedString cls("SkyrimNetApi");
    const RE::BSFixedString fn("GetVirtualNPCList");
    auto* args = RE::MakeFunctionArguments();
    RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> callback(
        new VirtualNpcListCallback(epoch)
    );
    if (!vm->DispatchStaticCall(cls, fn, args, callback)) {
        SKSE::log::warn("SkyLive statue virtual NPC: GetVirtualNPCList() -> dispatch failed");
        publish_virtual_npc_active_list(epoch, VirtualNpcActiveListSnapshot{true, false, {}});
    }
}

class NarratorReadyProbeCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit NarratorReadyProbeCallback(std::uint64_t epoch) : epoch_(epoch) {}
    ~NarratorReadyProbeCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        const bool ready = a_result.IsString() && !a_result.GetString().empty();
        if (!ready) {
            SKSE::log::info("SkyLive statue virtual NPC: SkyrimNet VirtualEntityManager not ready yet");
            publish_virtual_npc_active_list(epoch_, VirtualNpcActiveListSnapshot{false, false, {}});
            return;
        }
        const std::uint64_t ep = epoch_;
        if (auto* tasks = SKSE::GetTaskInterface()) {
            tasks->AddTask([ep]() {
                dispatch_get_virtual_npc_list_on_main_thread(ep);
            });
        } else {
            publish_virtual_npc_active_list(ep, VirtualNpcActiveListSnapshot{true, false, {}});
        }
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::uint64_t epoch_ = 0;
};

class VirtualNpcToggleCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    VirtualNpcToggleCallback(std::string entity_name, bool enabled, std::uint64_t epoch)
        : entity_name_(std::move(entity_name)), enabled_(enabled), epoch_(epoch) {}

    ~VirtualNpcToggleCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        const bool ok = a_result.IsInt() && a_result.GetSInt() == 0;
        if (!ok) {
            const std::int32_t code = a_result.IsInt() ? a_result.GetSInt() : -1;
            SKSE::log::warn(
                "SkyLive statue virtual NPC: {}('{}') returned status {} (will retry)",
                enabled_ ? "EnableVirtualNPC" : "DisableVirtualNPC",
                entity_name_,
                code
            );
        }
        auto& st = virtual_npc_callback_state();
        std::lock_guard<std::mutex> lk(st.mtx);
        if (st.epoch != epoch_) {
            return;
        }
        st.outcomes.push_back(VirtualNpcToggleOutcome{entity_name_, enabled_, ok});
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::string entity_name_;
    bool enabled_ = false;
    std::uint64_t epoch_ = 0;
};

void cancel_pending_enable(RE::FormID fid) {
    if (fid == 0) return;
    auto& st = pending_enable_state();
    std::lock_guard<std::mutex> lk(st.mtx);
    st.in_flight.erase(fid);
    st.broken_anim_strikes.erase(fid);
}

void clear_broken_anim_strikes(RE::FormID fid) {
    if (fid == 0) return;
    auto& st = pending_enable_state();
    std::lock_guard<std::mutex> lk(st.mtx);
    st.broken_anim_strikes.erase(fid);
}

bool has_active_pending_enable(RE::FormID fid) {
    if (fid == 0) return false;
    auto& st = pending_enable_state();
    std::lock_guard<std::mutex> lk(st.mtx);
    auto it = st.in_flight.find(fid);
    if (it == st.in_flight.end()) {
        return false;
    }
    if (std::chrono::steady_clock::now() >= it->second.deadline) {
        st.in_flight.erase(it);
        return false;
    }
    return true;
}

bool has_loaded_3d_without_anim_graph(RE::Actor* actor) {
    if (!actor || !actor->Is3DLoaded()) {
        return false;
    }
    RE::BSTSmartPointer<RE::BSAnimationGraphManager> anim_mgr;
    const bool has_anim = actor->GetAnimationGraphManager(anim_mgr) && static_cast<bool>(anim_mgr);
    return !has_anim;
}

void wake_enabled_actor_ai(RE::Actor* actor) {
    if (!actor || actor->IsDisabled() || actor->IsDead(true) || actor->IsDeleted()) {
        return;
    }
    actor->SetActivationBlocked(false);
    actor->EnableAI(true);
    actor->MoveToHigh();
    actor->EvaluatePackage(true, true);
}

void complete_pending_enable_on_main_thread(
    RE::FormID fid,
    std::uint64_t token,
    RE::FormID holding_cell_fid
) {
    bool valid_token = false;
    {
        auto& st = pending_enable_state();
        std::lock_guard<std::mutex> lk(st.mtx);
        auto it = st.in_flight.find(fid);
        if (it != st.in_flight.end() && it->second.token == token) {
            st.in_flight.erase(it);
            st.broken_anim_strikes.erase(fid);
            valid_token = true;
        }
    }

    auto* ui = RE::UI::GetSingleton();
    if (!ui || ui->IsMenuOpen(RE::MainMenu::MENU_NAME) || ui->IsMenuOpen(RE::LoadingMenu::MENU_NAME)) {
        return;
    }
    if (!RE::PlayerCharacter::GetSingleton()) {
        return;
    }

    auto* form = RE::TESForm::LookupByID(fid);
    auto* actor = form ? form->As<RE::Actor>() : nullptr;
    if (!actor || actor->IsDeleted() || actor->IsDead(true)) {
        return;
    }

    auto* cell = actor->GetParentCell();
    const bool in_holding = (holding_cell_fid != 0 && cell && cell->GetFormID() == holding_cell_fid);
    if (!valid_token || in_holding) {
        if (in_holding && !actor->IsDisabled()) {
            actor->EnableAI(false);
            actor->Disable();
        }
        return;
    }

    wake_enabled_actor_ai(actor);
}

class WakeActorAfterEnableCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    WakeActorAfterEnableCallback(RE::FormID form_id, std::uint64_t token, RE::FormID holding_cell_fid)
        : form_id_(form_id), token_(token), holding_cell_fid_(holding_cell_fid) {}

    ~WakeActorAfterEnableCallback() override = default;

    void operator()(RE::BSScript::Variable) override {
        const RE::FormID fid = form_id_;
        const std::uint64_t tok = token_;
        const RE::FormID hfid = holding_cell_fid_;
        if (auto* tasks = SKSE::GetTaskInterface()) {
            tasks->AddTask([fid, tok, hfid]() {
                complete_pending_enable_on_main_thread(fid, tok, hfid);
            });
        } else {
            auto& st = pending_enable_state();
            std::lock_guard<std::mutex> lk(st.mtx);
            if (auto it = st.in_flight.find(fid); it != st.in_flight.end() && it->second.token == tok) {
                st.in_flight.erase(it);
            }
        }
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    RE::FormID form_id_ = 0;
    std::uint64_t token_ = 0;
    RE::FormID holding_cell_fid_ = 0;
};

bool dispatch_papyrus_enable_and_wake(RE::Actor* actor, RE::FormID holding_cell_fid) {
    if (!actor) {
        return false;
    }
    const RE::FormID fid = actor->GetFormID();
    if (fid == 0 || has_active_pending_enable(fid)) {
        return true;
    }
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!vm) {
        return false;
    }

    RE::BSScript::Variable actor_var;
    RE::BSScript::PackValue(&actor_var, actor);
    auto script_obj = actor_var.GetObject();
    if (!script_obj) {
        RE::TESObjectREFR* ref = actor;
        RE::BSScript::PackValue(&actor_var, ref);
        script_obj = actor_var.GetObject();
    }

    std::uint64_t token = 0;
    {
        auto& st = pending_enable_state();
        std::lock_guard<std::mutex> lk(st.mtx);
        token = ++st.next_token;
        st.in_flight[fid] = PendingEnableEntry{
            token,
            std::chrono::steady_clock::now() + std::chrono::seconds(6)
        };
    }

    bool fade_in = false;
    auto* args = RE::MakeFunctionArguments(std::move(fade_in));
    RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> callback(
        new WakeActorAfterEnableCallback(fid, token, holding_cell_fid)
    );

    bool dispatched = false;
    if (script_obj) {
        dispatched = vm->DispatchMethodCall(
            script_obj,
            RE::BSFixedString("EnableNoWait"),
            args,
            callback
        );
    } else if (auto* policy = vm->GetObjectHandlePolicy()) {
        const RE::VMHandle handle = policy->GetHandleForObject(actor->GetFormType(), actor);
        if (handle != policy->EmptyHandle()) {
            dispatched = vm->DispatchMethodCall(
                handle,
                RE::BSFixedString("ObjectReference"),
                RE::BSFixedString("EnableNoWait"),
                args,
                callback
            );
        } else {
            delete args;
        }
    } else {
        delete args;
    }

    if (!dispatched) {
        auto& st = pending_enable_state();
        std::lock_guard<std::mutex> lk(st.mtx);
        if (auto it = st.in_flight.find(fid); it != st.in_flight.end() && it->second.token == token) {
            st.in_flight.erase(it);
        }
        SKSE::log::warn("SkyLive EnableNoWait dispatch failed for actor {:08X}", fid);
    }
    return dispatched;
}

void activate_and_wake_actor(
    RE::Actor* actor,
    RE::TESObjectREFR* move_target,
    const RE::NiPoint3* explicit_pos,
    const std::string& display_name_ru,
    RE::FormID holding_cell_fid
) {
    if (!actor) {
        return;
    }
    if (!display_name_ru.empty()) {
        actor->SetDisplayName(RE::BSFixedString(display_name_ru.c_str()), true);
    }
    if (move_target) {
        actor->MoveTo(move_target);
    }
    if (explicit_pos) {
        actor->SetPosition(*explicit_pos, true);
    }
    if (actor->IsDisabled()) {
        (void)dispatch_papyrus_enable_and_wake(actor, holding_cell_fid);
        return;
    }

    wake_enabled_actor_ai(actor);

    if (!move_target) {
        auto* cell = actor->GetParentCell();
        const bool in_attached_world =
            cell && cell->IsAttached() &&
            (holding_cell_fid == 0 || cell->GetFormID() != holding_cell_fid);
        if (in_attached_world) {
            const bool broken =
                !actor->GetActorRuntimeData().currentProcess ||
                has_loaded_3d_without_anim_graph(actor);
            const RE::FormID fid = actor->GetFormID();
            if (broken && fid != 0) {
                std::uint32_t strikes = 0;
                {
                    auto& st = pending_enable_state();
                    std::lock_guard<std::mutex> lk(st.mtx);
                    strikes = ++st.broken_anim_strikes[fid];
                }
                if (strikes >= 2U) {
                    clear_broken_anim_strikes(fid);
                    actor->Disable();
                    (void)dispatch_papyrus_enable_and_wake(actor, holding_cell_fid);
                }
            } else if (fid != 0) {
                clear_broken_anim_strikes(fid);
            }
        }
    }
}

}  // namespace

CommonLibBackend::CommonLibBackend(const SandboxManifestData& manifest)
    : manifest_(manifest) {}

RE::TESForm* CommonLibBackend::lookup_form(const EngineFormKey& key) {
    if (key.empty()) return nullptr;
    auto* dh = RE::TESDataHandler::GetSingleton();
    if (!dh) return nullptr;
    return dh->LookupForm(key.local_id, key.plugin);
}

RE::Actor* CommonLibBackend::resolve_actor(
    const EngineFormKey& actor_key,
    const EngineFormKey& ref_key,
    bool is_migrant
) {
    (void)is_migrant;
    if (!ref_key.empty()) {
        if (auto* ref_form = lookup_form(ref_key)) {
            if (auto* as_actor = ref_form->As<RE::Actor>()) {
                return as_actor;
            }
        }
    }
    if (!actor_key.empty()) {
        if (auto* base_or_ref = lookup_form(actor_key)) {
            if (auto* as_actor = base_or_ref->As<RE::Actor>()) {
                return as_actor;
            }
        }
    }
    return nullptr;
}

RE::TESObjectCELL* CommonLibBackend::holding_cell() const {
    auto* form = lookup_form(EngineFormKey{manifest_.plugin_name, manifest_.holding_cell_local_id});
    return form ? form->As<RE::TESObjectCELL>() : nullptr;
}

RE::TESObjectREFR* CommonLibBackend::holding_marker() const {
    auto* form = lookup_form(EngineFormKey{manifest_.plugin_name, 0x000951U});
    return form ? form->As<RE::TESObjectREFR>() : nullptr;
}

RE::BGSKeyword* CommonLibBackend::package_target_keyword() const {
    auto* form = lookup_form(EngineFormKey{manifest_.plugin_name, manifest_.package_target_kw_local_id});
    return form ? form->As<RE::BGSKeyword>() : nullptr;
}

PlayerFocusState CommonLibBackend::query_player_focus() {
    PlayerFocusState out{};
    auto* player = RE::PlayerCharacter::GetSingleton();
    if (!player) return out;
    if (auto* cal = RE::Calendar::GetSingleton()) {
        out.game_days_passed = static_cast<double>(cal->GetDaysPassed());
    }
    auto* cell = player->GetParentCell();
    auto* ws = player->GetWorldspace();
    if (cell && !cell->IsInteriorCell() && ws) {
        const auto pos = player->GetPosition();
        out.x = static_cast<double>(pos.x);
        out.y = static_cast<double>(pos.y);
        out.z = static_cast<double>(pos.z);
        out.on_solstheim = is_solstheim_world(ws);
        last_ext_x_ = out.x;
        last_ext_y_ = out.y;
        last_ext_z_ = out.z;
        last_ext_solstheim_ = out.on_solstheim;
        has_last_exterior_ = true;
        out.valid = true;
        return out;
    }
    if (has_last_exterior_) {
        out.x = last_ext_x_;
        out.y = last_ext_y_;
        out.z = last_ext_z_;
        out.on_solstheim = last_ext_solstheim_;
        out.valid = true;
    }
    return out;
}

bool CommonLibBackend::stop_quest(const EngineFormKey& quest_key) {
    auto* form = lookup_form(quest_key);
    auto* quest = form ? form->As<RE::TESQuest>() : nullptr;
    if (!quest) return false;
    for (auto* alias : quest->aliases) {
        if (alias) {
            alias->flags.reset(RE::BGSBaseAlias::FLAGS::kEssential, RE::BGSBaseAlias::FLAGS::kProtected);
        }
    }
    quest->Stop();
    return true;
}

uint32_t CommonLibBackend::unlock_sandbox_doors(const std::vector<std::string>& stage4_targets) {
    uint32_t unlocked = 0;
    auto* dh = RE::TESDataHandler::GetSingleton();
    if (!dh || stage4_targets.empty()) return 0;

    // Unlock city / guild access doors matching World-Gen sandbox policy when loaded
    for (auto* door_form : dh->GetFormArray<RE::TESObjectDOOR>()) {
        if (!door_form) continue;
        // Stage 4 reference hook: inspect loaded cell door REFRs in online radius when needed
        (void)door_form;
    }
    return unlocked;
}

bool CommonLibBackend::apply_pre_deceased(const PreDeceasedSyncCommand& cmd) {
    auto* form = lookup_form(cmd.actor_key);
    if (!form) return false;
    if (auto* npc = form->As<RE::TESNPC>()) {
        npc->actorData.actorBaseFlags.reset(
            RE::ACTOR_BASE_DATA::Flag::kEssential,
            RE::ACTOR_BASE_DATA::Flag::kProtected
        );
    }
    if (auto* actor = form->As<RE::Actor>()) {
        if (!actor->IsDead(true)) {
            actor->KillImmediate();
            cancel_pending_enable(actor->GetFormID());
            actor->Disable();
        }
        return true;
    }
    return false;
}

bool CommonLibBackend::apply_migrant_reincarnation(const MigrantReincarnationCommand& cmd) {
    if (auto* base_form = lookup_form(cmd.actor_key)) {
        if (auto* npc = base_form->As<RE::TESNPC>()) {
            npc->fullName = cmd.new_name_ru.c_str();
            npc->actorData.level = static_cast<std::uint16_t>(std::clamp<uint16_t>(cmd.level, 1, 65));
            npc->actorData.actorBaseFlags.reset(
                RE::ACTOR_BASE_DATA::Flag::kEssential,
                RE::ACTOR_BASE_DATA::Flag::kProtected,
                RE::ACTOR_BASE_DATA::Flag::kPCLevelMult
            );
        }
    }
    RE::Actor* actor = resolve_actor(cmd.actor_key, cmd.ref_key, true);
    if (!actor) return false;

    if (actor->IsDead(true)) {
        actor->Resurrect(false, false);
    }
    actor->SetDisplayName(cmd.new_name_ru.c_str(), true);
    cancel_pending_enable(actor->GetFormID());
    if (!actor->IsDisabled()) {
        actor->Disable();
    }
    if (auto* marker = holding_marker()) {
        actor->MoveTo(marker);
    }
    return true;
}

bool CommonLibBackend::materialize_npc(const MaterializeNpcCommand& cmd) {
    RE::Actor* actor = resolve_actor(cmd.actor_key, cmd.ref_key, cmd.is_migrant);
    if (!actor || actor->IsDead(true)) return false;

    if (auto* base = actor->GetActorBase()) {
        base->actorData.actorBaseFlags.reset(
            RE::ACTOR_BASE_DATA::Flag::kEssential,
            RE::ACTOR_BASE_DATA::Flag::kProtected,
            RE::ACTOR_BASE_DATA::Flag::kPCLevelMult
        );
        base->actorData.level = static_cast<std::uint16_t>(std::clamp<uint16_t>(cmd.level, 1, 65));
    }

    auto* hcell = holding_cell();
    const RE::FormID hcell_fid = hcell ? hcell->GetFormID() : 0U;

    if (cmd.is_migrant) {
        auto* player = RE::PlayerCharacter::GetSingleton();
        auto* pcell = player ? player->GetParentCell() : nullptr;
        auto* pws = player ? player->GetWorldspace() : nullptr;
        if (!player || !pcell || pcell->IsInteriorCell() || !pws) {
            return false;
        }
        RE::TESObjectREFR* move_dst =
            (actor->GetParentCell() == hcell || actor->GetWorldspace() != pws) ? player : nullptr;

        const auto ppos = player->GetPosition();
        const double dx = cmd.x - static_cast<double>(ppos.x);
        const double dy = cmd.y - static_cast<double>(ppos.y);
        const double dist = std::hypot(dx, dy);
        double tx = cmd.x;
        double ty = cmd.y;
        constexpr double kMaxSpawnSpan = 3200.0;
        if (dist > kMaxSpawnSpan && dist > 1e-3) {
            const double scale = kMaxSpawnSpan / dist;
            tx = static_cast<double>(ppos.x) + dx * scale;
            ty = static_cast<double>(ppos.y) + dy * scale;
        }
        const RE::NiPoint3 target_pos{static_cast<float>(tx), static_cast<float>(ty), ppos.z};
        activate_and_wake_actor(actor, move_dst, &target_pos, cmd.display_name_ru, hcell_fid);
    }

    if (cmd.package_local_id != 0 && !actor->IsDisabled()) {
        auto* pkg_form = lookup_form(EngineFormKey{manifest_.plugin_name, cmd.package_local_id});
        if (pkg_form && pkg_form->As<RE::TESPackage>()) {
            actor->EvaluatePackage(true, true);
        }
    }
    return true;
}

bool CommonLibBackend::dematerialize_npc(const DematerializeNpcCommand& cmd) {
    RE::Actor* actor = resolve_actor(cmd.actor_key, cmd.ref_key, cmd.is_migrant);
    if (!actor) return false;

    if (cmd.is_migrant) {
        cancel_pending_enable(actor->GetFormID());
        actor->EnableAI(false);
        if (auto* marker = holding_marker()) {
            actor->MoveTo(marker);
        }
        if (!actor->IsDisabled()) {
            actor->Disable();
        }
    }
    return true;
}

EngineActorState CommonLibBackend::query_actor_state(
    const EngineFormKey& actor_key,
    const EngineFormKey& ref_key,
    bool is_migrant
) {
    EngineActorState st{};
    RE::Actor* actor = resolve_actor(actor_key, ref_key, is_migrant);
    if (!actor) return st;
    st.exists = true;
    st.alive = !actor->IsDead(true);
    st.enabled = !actor->IsDisabled();
    const auto pos = actor->GetPosition();
    st.x = static_cast<double>(pos.x);
    st.y = static_cast<double>(pos.y);
    st.z = static_cast<double>(pos.z);
    st.on_solstheim = is_solstheim_world(actor->GetWorldspace());

    if (auto* avo = actor->AsActorValueOwner()) {
        const float cur_hp = avo->GetActorValue(RE::ActorValue::kHealth);
        const float max_hp = avo->GetPermanentActorValue(RE::ActorValue::kHealth);
        st.hp_ratio = (max_hp > 0.0f) ? std::clamp(static_cast<double>(cur_hp / max_hp), 0.0, 1.0) : 1.0;
    }
    // Do NOT call RE::Actor::GetGoldAmount(): CommonLibSSE-NG's BGSDefaultObjectManager::GetObject(kGold)
    // returns nullptr on AE 1.6.1170 and GetGoldAmount() dereferences it unconditionally.
    if (auto* gold_form = RE::TESForm::LookupByID(0x0000000FU)) {
        if (auto* gold_obj = gold_form->As<RE::TESBoundObject>()) {
            const auto counts = actor->GetInventoryCounts(
                [gold_obj](RE::TESBoundObject& item) { return &item == gold_obj; },
                true
            );
            if (auto it = counts.find(gold_obj); it != counts.end()) {
                st.gold = std::max<int32_t>(0, it->second);
            }
        }
    }
    return st;
}

void CommonLibBackend::notify_hud(const std::string& msg_ru) {
    if (!msg_ru.empty()) {
        RE::DebugNotification(msg_ru.c_str());
    }
}

bool CommonLibBackend::set_time_scale(double time_scale) {
    if (!std::isfinite(time_scale) || time_scale <= 0.0) {
        return false;
    }
    const float clamped = static_cast<float>(std::clamp(time_scale, 1.0, 100.0));
    RE::TESGlobal* ts_global = nullptr;
    if (auto* cal = RE::Calendar::GetSingleton()) {
        ts_global = cal->timeScale;
    }
    if (!ts_global) {
        if (auto* form = lookup_form(EngineFormKey{"Skyrim.esm", 0x00003AU})) {
            ts_global = form->As<RE::TESGlobal>();
        }
    }
    if (!ts_global) {
        return false;
    }
    ts_global->value = clamped;
    return true;
}

std::vector<NearbyStatueSample> CommonLibBackend::query_nearby_non_activatable_statues(double max_search_radius) {
    std::vector<NearbyStatueSample> out;
    if (max_search_radius <= 0.0) {
        return out;
    }
    auto* player = RE::PlayerCharacter::GetSingleton();
    auto* parent_cell = player ? player->GetParentCell() : nullptr;
    if (!parent_cell || !parent_cell->IsAttached()) {
        return out;
    }

    const RE::NiPoint3 ppos = player->GetPosition();
    const float broad_radius = static_cast<float>(std::max(max_search_radius, 2048.0));

    auto visit_ref = [&](RE::TESObjectREFR& ref) -> RE::BSContainer::ForEachResult {
        if (ref.IsDisabled() || ref.IsDeleted()) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        auto* base = ref.GetObjectReference();
        if (!base) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        const auto ft = base->GetFormType();
        if (ft != RE::FormType::Static &&
            ft != RE::FormType::MovableStatic &&
            ft != RE::FormType::Activator &&
            ft != RE::FormType::TalkingActivator) {
            return RE::BSContainer::ForEachResult::kContinue;
        }

        const char* mdl = nullptr;
        if (ft == RE::FormType::Static) {
            if (auto* st = base->As<RE::TESObjectSTAT>()) {
                mdl = st->GetModel();
            }
        } else if (ft == RE::FormType::MovableStatic) {
            if (auto* mst = base->As<RE::BGSMovableStatic>()) {
                mdl = mst->GetModel();
            }
        } else {
            auto* acti = base->As<RE::TESObjectACTI>();
            if (!acti) {
                return RE::BSContainer::ForEachResult::kContinue;
            }
            const bool explicit_statue = is_explicit_statue_form(base);
            const char* full_name = acti->GetFullName();
            const bool has_prompt = (full_name && full_name[0] != '\0');
            if (!explicit_statue && has_prompt) {
                return RE::BSContainer::ForEachResult::kContinue;
            }
            mdl = acti->GetModel();
        }
        const char* edid = base->GetFormEditorID();
        std::string deity_key = classify_statue_deity_key(mdl ? mdl : "", edid ? edid : "");
        if (deity_key.empty()) {
            return RE::BSContainer::ForEachResult::kContinue;
        }

        const RE::NiPoint3 rpos = ref.GetPosition();
        const float scale = std::max(0.01f, ref.GetScale());
        const RE::NiPoint3 bmin = ref.GetBoundMin() * scale;
        const RE::NiPoint3 bmax = ref.GetBoundMax() * scale;
        const bool has_bounds = (bmax.x > bmin.x || bmax.y > bmin.y || bmax.z > bmin.z);

        const RE::NiAVObject* obj3d = ref.Get3D();
        const float ang_z = ref.GetAngleZ();
        const float cos_z = std::cos(ang_z);
        const float sin_z = std::sin(ang_z);

        auto dist_from_point = [&](const RE::NiPoint3& sample_pt) -> double {
            const float dx = sample_pt.x - rpos.x;
            const float dy = sample_pt.y - rpos.y;
            const float dz = sample_pt.z - rpos.z;
            float lx = 0.0f;
            float ly = 0.0f;
            float lz = 0.0f;
            if (obj3d) {
                const auto& m = obj3d->world.rotate.entry;
                lx = m[0][0] * dx + m[1][0] * dy + m[2][0] * dz;
                ly = m[0][1] * dx + m[1][1] * dy + m[2][1] * dz;
                lz = m[0][2] * dx + m[1][2] * dy + m[2][2] * dz;
            } else {
                lx = dx * cos_z - dy * sin_z;
                ly = dx * sin_z + dy * cos_z;
                lz = dz;
            }
            if (!has_bounds) {
                return std::sqrt(
                    static_cast<double>(lx) * lx +
                    static_cast<double>(ly) * ly +
                    static_cast<double>(lz) * lz
                );
            }
            const float cx = std::clamp(lx, std::min(bmin.x, bmax.x), std::max(bmin.x, bmax.x));
            const float cy = std::clamp(ly, std::min(bmin.y, bmax.y), std::max(bmin.y, bmax.y));
            const float cz = std::clamp(lz, std::min(bmin.z, bmax.z), std::max(bmin.z, bmax.z));
            const double ex = static_cast<double>(lx - cx);
            const double ey = static_cast<double>(ly - cy);
            const double ez = static_cast<double>(lz - cz);
            return std::sqrt(ex * ex + ey * ey + ez * ez);
        };

        // Sample both player feet and upper-body/eye level so tall statues elevated on plinths
        // are still detected when standing directly in front of them, while different dungeon
        // floors remain separated vertically.
        const RE::NiPoint3 ppos_eye{ppos.x, ppos.y, ppos.z + 115.0f};
        const double dist = std::min(dist_from_point(ppos), dist_from_point(ppos_eye));
        if (dist <= max_search_radius) {
            out.push_back(NearbyStatueSample{std::move(deity_key), dist});
        }
        return RE::BSContainer::ForEachResult::kContinue;
    };

    // Iterate TESObjectCELL directly instead of RE::TES::ForEachReferenceInRange(), whose
    // stale RE::TES::worldSpace offset (0x140) on AE 1.6.1130+ crashes inside GetSkyCell().
    if (parent_cell->IsInteriorCell()) {
        parent_cell->ForEachReferenceInRange(ppos, broad_radius, visit_ref);
        return out;
    }

    std::vector<RE::TESObjectCELL*> cells;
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

    for (RE::TESObjectCELL* cell : cells) {
        cell->ForEachReferenceInRange(ppos, broad_radius, visit_ref);
    }

    return out;
}

bool CommonLibBackend::set_virtual_npc_enabled(const std::string& entity_name, bool enabled) {
    if (entity_name.empty()) {
        return false;
    }
    auto* ui = RE::UI::GetSingleton();
    if (!ui || ui->IsMenuOpen(RE::MainMenu::MENU_NAME) || ui->IsMenuOpen(RE::LoadingMenu::MENU_NAME)) {
        return false;
    }
    if (!RE::PlayerCharacter::GetSingleton()) {
        return false;
    }
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!vm) {
        return false;
    }
    std::uint64_t epoch = 0;
    {
        auto& st = virtual_npc_callback_state();
        std::lock_guard<std::mutex> lk(st.mtx);
        epoch = st.epoch;
    }
    const RE::BSFixedString cls("SkyrimNetApi");
    const RE::BSFixedString fn(enabled ? "EnableVirtualNPC" : "DisableVirtualNPC");
    RE::BSFixedString arg(entity_name.c_str());
    auto* args = RE::MakeFunctionArguments(std::move(arg));
    RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> callback(
        new VirtualNpcToggleCallback(entity_name, enabled, epoch)
    );
    const bool dispatched = vm->DispatchStaticCall(cls, fn, args, callback);
    if (dispatched) {
        SKSE::log::info(
            "SkyLive statue virtual NPC: {}('{}') -> dispatched",
            enabled ? "EnableVirtualNPC" : "DisableVirtualNPC",
            entity_name
        );
    } else {
        SKSE::log::warn(
            "SkyLive statue virtual NPC: {}('{}') -> dispatch failed",
            enabled ? "EnableVirtualNPC" : "DisableVirtualNPC",
            entity_name
        );
    }
    return dispatched;
}

std::vector<VirtualNpcToggleOutcome> CommonLibBackend::consume_virtual_npc_toggle_outcomes() {
    std::vector<VirtualNpcToggleOutcome> out;
    auto& st = virtual_npc_callback_state();
    std::lock_guard<std::mutex> lk(st.mtx);
    out.swap(st.outcomes);
    return out;
}

void CommonLibBackend::reset_virtual_npc_toggle_outcomes() {
    auto& st = virtual_npc_callback_state();
    std::lock_guard<std::mutex> lk(st.mtx);
    ++st.epoch;
    st.outcomes.clear();
    st.has_active_list = false;
    st.active_list = {};
}

bool CommonLibBackend::request_virtual_npc_active_list() {
    auto* ui = RE::UI::GetSingleton();
    if (!ui || ui->IsMenuOpen(RE::MainMenu::MENU_NAME) || ui->IsMenuOpen(RE::LoadingMenu::MENU_NAME)) {
        return false;
    }
    if (!RE::PlayerCharacter::GetSingleton()) {
        return false;
    }
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!vm) {
        return false;
    }
    std::uint64_t epoch = 0;
    {
        auto& st = virtual_npc_callback_state();
        std::lock_guard<std::mutex> lk(st.mtx);
        epoch = st.epoch;
        st.has_active_list = false;
        st.active_list = {};
    }
    const RE::BSFixedString cls("SkyrimNetApi");
    const RE::BSFixedString fn("GetVirtualNPCUUID");
    RE::BSFixedString arg("Narrator");
    auto* args = RE::MakeFunctionArguments(std::move(arg));
    RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> callback(
        new NarratorReadyProbeCallback(epoch)
    );
    const bool dispatched = vm->DispatchStaticCall(cls, fn, args, callback);
    if (!dispatched) {
        SKSE::log::warn("SkyLive statue virtual NPC: GetVirtualNPCUUID('Narrator') -> dispatch failed");
    }
    return dispatched;
}

bool CommonLibBackend::consume_virtual_npc_active_list(VirtualNpcActiveListSnapshot& out) {
    auto& st = virtual_npc_callback_state();
    std::lock_guard<std::mutex> lk(st.mtx);
    if (!st.has_active_list) {
        return false;
    }
    out = std::move(st.active_list);
    st.has_active_list = false;
    st.active_list = {};
    return true;
}

bool CommonLibBackend::swap_stock_resident(const ResidentSwapCommand& cmd) {
    auto* stock_form = lookup_form(cmd.stock_achr);
    auto* new_form = lookup_form(cmd.new_achr);
    auto* stock = stock_form ? stock_form->As<RE::Actor>() : nullptr;
    auto* new_actor = new_form ? new_form->As<RE::Actor>() : nullptr;
    if (!stock || !new_actor || stock == new_actor || stock->IsPlayerRef()) {
        return false;
    }
    if (stock->IsDisabled() || stock->IsDeleted() || !stock->GetParentCell()) {
        return false;
    }

    auto* hcell = holding_cell();
    const RE::FormID hcell_fid = hcell ? hcell->GetFormID() : 0U;
    activate_and_wake_actor(new_actor, stock, nullptr, cmd.new_name_ru, hcell_fid);

    stock->EnableAI(false);
    if (auto* marker = holding_marker()) {
        stock->MoveTo(marker);
    }
    if (!stock->IsDisabled()) {
        stock->Disable();
    }
    return true;
}

bool CommonLibBackend::banish_stock_actor(const EngineFormKey& stock_achr) {
    auto* stock_form = lookup_form(stock_achr);
    auto* stock = stock_form ? stock_form->As<RE::Actor>() : nullptr;
    if (!stock || stock->IsPlayerRef() || stock->IsDisabled() || stock->IsDeleted()) {
        return false;
    }
    stock->EnableAI(false);
    if (auto* marker = holding_marker()) {
        stock->MoveTo(marker);
    }
    if (!stock->IsDisabled()) {
        stock->Disable();
    }
    return true;
}

std::vector<EngineFormKey> CommonLibBackend::query_loaded_stock_actors() {
    std::vector<EngineFormKey> out;
    auto* player = RE::PlayerCharacter::GetSingleton();
    if (!player) {
        return out;
    }
    std::vector<RE::TESObjectCELL*> cells;
    auto add_cell = [&](RE::TESObjectCELL* c) {
        if (c && c->IsAttached() &&
            std::find(cells.begin(), cells.end(), c) == cells.end()) {
            cells.push_back(c);
        }
    };
    add_cell(player->GetParentCell());
    if (auto* tes = RE::TES::GetSingleton()) {
        add_cell(tes->interiorCell);
        if (tes->gridCells) {
            const std::uint32_t len = tes->gridCells->length;
            for (std::uint32_t x = 0; x < len; ++x) {
                for (std::uint32_t y = 0; y < len; ++y) {
                    add_cell(tes->gridCells->GetCell(x, y));
                }
            }
        }
    }

    for (RE::TESObjectCELL* cell : cells) {
        cell->ForEachReference([&](RE::TESObjectREFR& ref) -> RE::BSContainer::ForEachResult {
            if (ref.IsDisabled() || ref.IsDeleted()) {
                return RE::BSContainer::ForEachResult::kContinue;
            }
            auto* actor = ref.As<RE::Actor>();
            if (!actor || actor->IsPlayerRef() || actor->IsDead(true)) {
                return RE::BSContainer::ForEachResult::kContinue;
            }
            EngineFormKey fk = extract_safe_form_key(&ref);
            if (!fk.empty()) {
                out.push_back(std::move(fk));
            }
            return RE::BSContainer::ForEachResult::kContinue;
        });
    }
    return out;
}

uint32_t CommonLibBackend::repair_loaded_swapped_actors(const std::vector<ResidentSwapCommand>& active_swaps) {
    if (active_swaps.empty()) {
        return 0;
    }
    auto* hcell = holding_cell();
    const RE::FormID hcell_fid = hcell ? hcell->GetFormID() : 0U;
    uint32_t repaired = 0;
    for (const auto& cmd : active_swaps) {
        auto* new_form = lookup_form(cmd.new_achr);
        auto* actor = new_form ? new_form->As<RE::Actor>() : nullptr;
        if (!actor || actor->IsPlayerRef() || actor->IsDead(true) || actor->IsDeleted()) {
            continue;
        }
        auto* cell = actor->GetParentCell();
        if (!cell || cell == hcell || !cell->IsAttached()) {
            continue;
        }
        const RE::FormID fid = actor->GetFormID();
        if (has_active_pending_enable(fid)) {
            continue;
        }
        if (actor->IsDisabled() ||
            !actor->GetActorRuntimeData().currentProcess ||
            has_loaded_3d_without_anim_graph(actor)) {
            activate_and_wake_actor(actor, nullptr, nullptr, cmd.new_name_ru, hcell_fid);
            ++repaired;
        } else {
            clear_broken_anim_strikes(fid);
        }
    }
    return repaired;
}

}  // namespace skylive::skse

#endif  // SKYLIVE_WITH_COMMONLIB
