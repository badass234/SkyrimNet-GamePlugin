#ifdef SKYLIVE_WITH_COMMONLIB

#include "commonlib_backend.hpp"
#include "skylive_skse/patron_voice.hpp"

#include <SKSE/SKSE.h>

#include <algorithm>
#include <array>
#include <cctype>
#include <chrono>
#include <cmath>
#include <cstdint>
#include <cstring>
#include <memory>
#include <mutex>
#include <string_view>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace skylive::skse {

namespace {

bool is_solstheim_world(RE::TESWorldSpace* ws) {
    if (!ws) return false;
    if ((ws->GetFormID() & 0x00FFFFFFU) == 0x000800U) {
        if (const auto* f = ws->GetFile(0); f && std::strcmp(f->GetFilename().data(), "Dragonborn.esm") == 0) {
            return true;
        }
    }
    const char* edid = ws->GetFormEditorID();
    return edid && std::strcmp(edid, "DLC2SolstheimWorld") == 0;
}

bool is_tamriel_world(RE::TESWorldSpace* ws) {
    if (!ws) return false;
    if (ws->GetFormID() == 0x0000003CU) {
        return true;
    }
    const char* edid = ws->GetFormEditorID();
    return edid && std::strcmp(edid, "Tamriel") == 0;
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

bool contains_ascii_ci(std::string_view hay, std::string_view needle) {
    if (needle.empty() || hay.size() < needle.size()) {
        return false;
    }
    for (size_t i = 0; i + needle.size() <= hay.size(); ++i) {
        bool match = true;
        for (size_t j = 0; j < needle.size(); ++j) {
            if (std::tolower(static_cast<unsigned char>(hay[i + j])) !=
                std::tolower(static_cast<unsigned char>(needle[j]))) {
                match = false;
                break;
            }
        }
        if (match) {
            return true;
        }
    }
    return false;
}

bool is_mannequin_or_dummy(RE::Actor* actor) {
    if (!actor) {
        return true;
    }
    if (const auto* race = actor->GetRace()) {
        if ((race->GetFormID() & 0x00FFFFFFU) == 0x0010760AU) {
            return true;
        }
        const char* race_edid = race->GetFormEditorID();
        if (race_edid && (iequals_ascii(race_edid, "ManakinRace") ||
                          iequals_ascii(race_edid, "MannequinRace") ||
                          contains_ascii_ci(race_edid, "manakin") ||
                          contains_ascii_ci(race_edid, "mannequin"))) {
            return true;
        }
    }
    if (const auto* base = actor->GetActorBase()) {
        const char* base_edid = base->GetFormEditorID();
        if (base_edid && (contains_ascii_ci(base_edid, "manakin") ||
                          contains_ascii_ci(base_edid, "mannequin") ||
                          contains_ascii_ci(base_edid, "dummy"))) {
            return true;
        }
    }
    return false;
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
    std::unordered_map<RE::FormID, std::chrono::steady_clock::time_point> last_strike_tp;
    std::unordered_map<RE::FormID, std::chrono::steady_clock::time_point> last_reset3d_tp;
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
    st.last_strike_tp.erase(fid);
    st.last_reset3d_tp.erase(fid);
}

void clear_broken_anim_strikes(RE::FormID fid) {
    if (fid == 0) return;
    auto& st = pending_enable_state();
    std::lock_guard<std::mutex> lk(st.mtx);
    st.broken_anim_strikes.erase(fid);
    st.last_strike_tp.erase(fid);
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

void unlock_quest_aliases_for_disable(RE::Actor* actor) {
    if (!actor) {
        return;
    }
    if (auto* base = actor->GetActorBase()) {
        base->actorData.actorBaseFlags.reset(
            RE::ACTOR_BASE_DATA::Flag::kEssential,
            RE::ACTOR_BASE_DATA::Flag::kProtected
        );
    }
    if (auto* alias_arr = actor->extraList.GetByType<RE::ExtraAliasInstanceArray>()) {
        RE::BSReadLockGuard lk(alias_arr->lock);
        for (RE::BGSRefAliasInstanceData* inst : alias_arr->aliases) {
            if (!inst || !inst->alias || !inst->quest) {
                continue;
            }
            // Never mutate shared BGSBaseAlias flags on live non-suppressed quests
            if (inst->quest->IsRunning() && !inst->quest->IsStopping()) {
                continue;
            }
            auto* mutable_alias = const_cast<RE::BGSBaseAlias*>(inst->alias);
            mutable_alias->flags.set(
                RE::BGSBaseAlias::FLAGS::kAllowDisabled,
                RE::BGSBaseAlias::FLAGS::kAllowCleared,
                RE::BGSBaseAlias::FLAGS::kOptional
            );
            mutable_alias->flags.reset(
                RE::BGSBaseAlias::FLAGS::kEssential,
                RE::BGSBaseAlias::FLAGS::kProtected,
                RE::BGSBaseAlias::FLAGS::kQuestObject
            );
        }
    }
}

bool banish_and_disable_actor(RE::Actor* actor, RE::TESObjectREFR* marker) {
    if (!actor || actor->IsPlayerRef() || actor->IsDeleted()) {
        return false;
    }
    cancel_pending_enable(actor->GetFormID());
    unlock_quest_aliases_for_disable(actor);
    actor->EnableAI(false);
    if (marker && actor->GetParentCell() != marker->GetParentCell()) {
        actor->MoveTo(marker);
    }
    if (!actor->IsDisabled()) {
        actor->Disable();
    }
    return true;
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
    if (has_loaded_3d_without_anim_graph(actor)) {
        actor->DoReset3D(false);
        wake_enabled_actor_ai(actor);
    }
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
            std::chrono::steady_clock::now() + std::chrono::seconds(10)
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
            RE::BSFixedString("Enable"),
            args,
            callback
        );
    } else if (auto* policy = vm->GetObjectHandlePolicy()) {
        const RE::VMHandle handle = policy->GetHandleForObject(actor->GetFormType(), actor);
        if (handle != policy->EmptyHandle()) {
            dispatched = vm->DispatchMethodCall(
                handle,
                RE::BSFixedString("ObjectReference"),
                RE::BSFixedString("Enable"),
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
        SKSE::log::warn("SkyLive Enable dispatch failed for actor {:08X}", fid);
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
        if (!actor->IsDisabled() && !actor->Is3DLoaded()) {
            actor->Disable();
        }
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
            const bool anim_or_proc_broken =
                !actor->GetActorRuntimeData().currentProcess ||
                has_loaded_3d_without_anim_graph(actor);
            const RE::FormID fid = actor->GetFormID();
            if (anim_or_proc_broken && fid != 0) {
                bool should_reset_3d = false;
                {
                    auto& st = pending_enable_state();
                    std::lock_guard<std::mutex> lk(st.mtx);
                    const auto now_tp = std::chrono::steady_clock::now();
                    auto& last_stk = st.last_strike_tp[fid];
                    if (last_stk.time_since_epoch().count() == 0 ||
                        (now_tp - last_stk) >= std::chrono::milliseconds(500)) {
                        last_stk = now_tp;
                        const std::uint32_t strikes = ++st.broken_anim_strikes[fid];
                        if (strikes >= 2U) {
                            auto& last_r3d = st.last_reset3d_tp[fid];
                            if (last_r3d.time_since_epoch().count() == 0 ||
                                (now_tp - last_r3d) >= std::chrono::seconds(30)) {
                                last_r3d = now_tp;
                                st.broken_anim_strikes[fid] = 0U;
                                should_reset_3d = true;
                            }
                        }
                    }
                }
                if (should_reset_3d) {
                    actor->DoReset3D(false);
                    wake_enabled_actor_ai(actor);
                }
            } else if (fid != 0) {
                clear_broken_anim_strikes(fid);
            }
        }
    }
}

std::string safe_cstr(const char* s) {
    return (s && s[0] != '\0') ? std::string(s) : std::string{};
}

RE::BSFixedString to_bs_fixed(const std::string& s) {
    return s.empty() ? RE::BSFixedString() : RE::BSFixedString(s.c_str());
}

bool is_gameplay_ready_for_vm() {
    auto* ui = RE::UI::GetSingleton();
    if (!ui || ui->IsMenuOpen(RE::MainMenu::MENU_NAME) || ui->IsMenuOpen(RE::LoadingMenu::MENU_NAME)) {
        return false;
    }
    return RE::PlayerCharacter::GetSingleton() != nullptr;
}

bool is_dungeon_location(const RE::BGSLocation* loc, bool in_interior) {
    if (!loc || !loc->keywords || loc->numKeywords == 0) {
        return false;
    }
    constexpr std::array<std::string_view, 15> kInteriorDungeonKeywords = {
        "LocTypeDungeon",
        "LocTypeCave",
        "LocTypeNordicRuin",
        "LocTypeDwarvenRuin",
        "LocTypeDwarvenAutomatons",
        "LocTypeFalmerHive",
        "LocTypeDraugrCrypt",
        "LocTypeBanditCamp",
        "LocTypeDragonPriestLair",
        "LocTypeVampireLair",
        "LocTypeWarlockLair",
        "LocTypeWerewolfLair",
        "LocTypeAnimalDen",
        "LocTypeHagravenNest",
        "LocTypeForswornCamp",
    };
    for (const RE::BGSKeyword* kw : loc->GetKeywords()) {
        if (!kw) {
            continue;
        }
        const char* edid = kw->GetFormEditorID();
        if (!edid || edid[0] == '\0') {
            continue;
        }
        const std::string_view kw_sv(edid);
        if (iequals_ascii(kw_sv, "LocTypeDungeon")) {
            return true;
        }
        if (in_interior) {
            for (const std::string_view candidate : kInteriorDungeonKeywords) {
                if (iequals_ascii(kw_sv, candidate)) {
                    return true;
                }
            }
        }
    }
    return false;
}

struct WintersunSpellSpec {
    std::uint32_t local_id;
    const char* deity_key;
};

constexpr std::array<WintersunSpellSpec, 71> kWintersunBoonSpells = {{
    {0x00F942U, "julianos"},       // WSN_Divine_Julianos_Boon1_Spell_Ab
    {0x019B67U, "syrabane"},       // WSN_Misc_Syrabane_Boon1_Spell_Ab
    {0x01ECB2U, "magnus"},         // WSN_Misc_Magnus_Boon1_Spell_Ab
    {0x01ECB7U, "yffre"},          // WSN_Misc_Jephre_Boon1_Spell_Ab
    {0x03D355U, "mara"},           // WSN_Divine_Mara_Boon1_Spell_Ab
    {0x060AE6U, "meridia"},        // WSN_Daedra_Meridia_Boon1_Spell_Ab
    {0x07F15DU, "azura"},          // WSN_Daedra_Azura_Boon1_Spell_Ab
    {0x07F161U, "talos"},          // WSN_Divine_Talos_Boon1_Spell_Ab
    {0x0517A8U, "akatosh"},        // WSN_Divine_Akatosh_Boon1_Spell_Ab
    {0x08E495U, "dibella"},        // WSN_Divine_Dibella_Boon1_Spell_Ab
    {0x0935A6U, "phynaster"},      // WSN_Misc_Phynaster_Boon1_Spell_Ab
    {0x060AD5U, "mehrunes_dagon"}, // WSN_Daedra_Mehrunes_Boon1_Spell_Ab
    {0x0517C2U, "vaermina"},       // WSN_Daedra_Vaermina_Boon1_Spell_Ab
    {0x09D7D8U, "zenithar"},       // WSN_Divine_Zenithar_Boon1_Spell_Ab
    {0x04C691U, "boethiah"},       // WSN_Daedra_Boethiah_Boon1_Spell_Ab
    {0x0A2911U, "nocturnal"},      // WSN_Daedra_Nocturnal_Boon1_Spell_Ab
    {0x0517A4U, "molag_bal"},      // WSN_Daedra_MolagBal_Boon1_Spell_Ab
    {0x038235U, "kynareth"},       // WSN_Divine_Kynareth_Boon1_Spell_Ab
    {0x0A2926U, "mephala"},        // WSN_Daedra_Mephala_Boon1_Spell_Ab
    {0x0517ACU, "arkay"},          // WSN_Divine_Arkay_Boon1_Spell_Ab
    {0x0A2928U, "sanguine"},       // WSN_Daedra_Sanguine_Boon1_Spell_Ab
    {0x0C60C0U, "malacath"},       // WSN_Daedra_Malacath_Boon1_Spell_Ab
    {0x102E70U, "stendarr"},       // WSN_Divine_Stendarr_Boon1_Spell_Ab
    {0x102E83U, "auriel"},         // WSN_Misc_Auriel_Boon1_Spell_Ab
    {0x0F8BE5U, "peryite"},        // WSN_Daedra_Peryite_Boon1_Spell_Ab
    {0x102E87U, "hircine"},        // WSN_Daedra_Hircine_Boon1_Spell_Ab
    {0x102E8BU, "xarxes"},         // WSN_Misc_Xarxes_Boon1_Spell_Ab
    {0x102E81U, "shor"},           // WSN_Divine_Shor_Boon1_Spell_Ab
    {0x102E91U, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab
    {0x0E4762U, "clavicus_vile"},  // WSN_Daedra_Clavicus_Boon1_Spell_Ab
    {0x102E95U, "namira"},         // WSN_Daedra_Namira_Boon1_Spell_Ab
    {0x102E99U, "jyggalag"},       // WSN_Daedra_Jyggalag_Boon1_Spell_Ab
    {0x0F8C0BU, "trinimac"},       // WSN_Misc_Trinimac_Boon1_Spell_Ab
    {0x102E9DU, "sheogorath"},     // WSN_Daedra_Sheogorath_Boon1_Spell_Ab
    {0x102EA1U, "sithis"},         // WSN_Misc_Sithis_Boon1_Spell_Ab
    {0x102EA3U, "zen"},            // WSN_Misc_Zen_Boon1_Spell_Ab
    {0x1CDAE7U, "satakal"},        // WSN_Redguard_Satakal_Boon1_Spell_Ab
    {0x17C925U, "tall_papa"},      // WSN_Redguard_TallPapa_Boon1_Spell_Ab
    {0x1C388FU, "hoon_ding"},      // WSN_Redguard_HoonDing_Boon1_Spell_Ab
    {0x1CDAEBU, "sai"},            // WSN_Misc_Sai_Boon1_Spell_Ab
    {0x1CDAD5U, "totems"},         // WSN_Misc_Totems_Boon1_Spell_Ab
    {0x1C89B6U, "baan_dar"},       // WSN_Misc_BaanDar_Boon1_Spell_Ab
    {0x1C389CU, "ebonarm"},        // WSN_Misc_Ebonarm_Boon1_Spell_Ab
    {0x1C89BEU, "rajhin"},         // WSN_Khajiit_Rajhin_Boon1_Spell_Ab
    {0x1CDAD9U, "riddle_thar"},    // WSN_Khajiit_RiddleThar_Boon1_Spell_Ab
    {0x1C89CEU, "morwha"},         // WSN_Redguard_Morwha_Boon1_Spell_Ab
    {0x2005D0U, "leki"},           // WSN_Redguard_Leki_Boon1_Spell_Ab
    {0x2005D4U, "the_hist"},       // WSN_Misc_TheHist_Boon1_Spell_Ab
    {0x2005D8U, "st_alessia"},     // WSN_Misc_StAlessia_Boon1_Spell_Ab
    {0x2005DCU, "mannimarco"},     // WSN_Misc_Mannimarco_Boon1_Spell_Ab
    {0x3EBD73U, "the_all_maker"},  // WSN_Misc_TheAllMaker_Boon1_Spell_Ab
    {0x3EBD79U, "the_magna_ge"},   // WSN_Misc_TheMagnaGe_Boon1_Spell_Ab
    // Hermaeus Mora Eldritch Tome BlackBook variants
    {0x24238EU, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab_BlackBook0
    {0x19AF9CU, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab_BlackBook1
    {0x19AF9EU, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab_BlackBook2
    {0x19AFA0U, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab_BlackBook3
    {0x19AFA2U, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab_BlackBook4
    {0x19AFA4U, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab_BlackBook5
    {0x19AFA6U, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab_BlackBook6
    {0x19AFB1U, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab_BlackBook7
    {0x19AFB5U, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab_BlackBook8
    {0x19AFB8U, "hermaeus_mora"},  // WSN_Daedra_Herma_Boon1_Spell_Ab_BlackBook9
    // The Old Ways (Totems) animal aspect variants
    {0x1F12ADU, "totems"},         // WSN_Misc_Totems_Boon1_Spell_Ab_Bear
    {0x3868F0U, "totems"},         // WSN_Misc_Totems_Boon1_Spell_Ab_Dragon
    {0x1F12AFU, "totems"},         // WSN_Misc_Totems_Boon1_Spell_Ab_Fox
    {0x3868F2U, "totems"},         // WSN_Misc_Totems_Boon1_Spell_Ab_Hawk
    {0x3868FCU, "totems"},         // WSN_Misc_Totems_Boon1_Spell_Ab_Moth
    {0x3868F4U, "totems"},         // WSN_Misc_Totems_Boon1_Spell_Ab_Owl
    {0x3868F6U, "totems"},         // WSN_Misc_Totems_Boon1_Spell_Ab_Snake
    {0x3868F8U, "totems"},         // WSN_Misc_Totems_Boon1_Spell_Ab_Whale
    {0x3868FAU, "totems"},         // WSN_Misc_Totems_Boon1_Spell_Ab_Wolf
}};

struct WintersunFormCache {
    std::mutex mtx;
    bool resolved = false;
    RE::TESGlobal* initial_pick = nullptr;
    RE::TESGlobal* is_committed = nullptr;
    RE::TESGlobal* favor = nullptr;
    struct SpellEntry {
        RE::SpellItem* spell = nullptr;
        const char* deity_key = nullptr;
    };
    std::vector<SpellEntry> boon_spells;
};

WintersunFormCache& wintersun_form_cache() {
    static WintersunFormCache cache;
    return cache;
}

struct PatronSkyrimNetState {
    std::mutex mtx;
    std::uint64_t epoch = 1;

    bool has_queue_size = false;
    std::uint32_t speech_queue_size = 0;
    bool queue_in_flight = false;
    std::uint32_t queue_in_flight_pumps = 0;

    bool has_audio_ended = false;
    std::uint32_t raw_ms_since_last_audio_ended = 0;
    bool audio_in_flight = false;
    std::uint32_t audio_in_flight_pumps = 0;

    bool has_recording_input = false;
    bool is_recording_input = false;
    bool recording_in_flight = false;
    std::uint32_t recording_in_flight_pumps = 0;

    bool saw_tts_audio_played = false;
    bool has_first_poll_tp = false;
    std::chrono::steady_clock::time_point first_quiet_tp{};
    std::chrono::steady_clock::time_point last_audio_nonzero_tp{};
};

PatronSkyrimNetState& patron_skyrimnet_state() {
    static PatronSkyrimNetState state;
    return state;
}

void reset_patron_runtime_state() {
    auto& ps = patron_skyrimnet_state();
    std::lock_guard<std::mutex> lk(ps.mtx);
    ++ps.epoch;
    ps.has_queue_size = false;
    ps.speech_queue_size = 0;
    ps.queue_in_flight = false;
    ps.queue_in_flight_pumps = 0;
    ps.has_audio_ended = false;
    ps.raw_ms_since_last_audio_ended = 0;
    ps.audio_in_flight = false;
    ps.audio_in_flight_pumps = 0;
    ps.has_recording_input = false;
    ps.is_recording_input = false;
    ps.recording_in_flight = false;
    ps.recording_in_flight_pumps = 0;
    ps.saw_tts_audio_played = false;
    ps.has_first_poll_tp = false;
    ps.first_quiet_tp = {};
    ps.last_audio_nonzero_tp = {};
}

bool is_patron_epoch_current(std::uint64_t epoch) {
    auto& ps = patron_skyrimnet_state();
    std::lock_guard<std::mutex> lk(ps.mtx);
    return ps.epoch == epoch;
}

class SpeechQueueSizeCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit SpeechQueueSizeCallback(std::uint64_t epoch) : epoch_(epoch) {}
    ~SpeechQueueSizeCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        auto& ps = patron_skyrimnet_state();
        std::lock_guard<std::mutex> lk(ps.mtx);
        if (ps.epoch != epoch_) {
            return;
        }
        ps.queue_in_flight = false;
        ps.queue_in_flight_pumps = 0;
        if (a_result.IsInt()) {
            const std::int32_t raw = a_result.GetSInt();
            ps.speech_queue_size = static_cast<std::uint32_t>(std::max<std::int32_t>(0, raw));
            ps.has_queue_size = true;
            if (ps.speech_queue_size > 0) {
                ps.saw_tts_audio_played = true;
                ps.last_audio_nonzero_tp = std::chrono::steady_clock::now();
            }
        }
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::uint64_t epoch_ = 0;
};

class AudioEndedTimerCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit AudioEndedTimerCallback(std::uint64_t epoch) : epoch_(epoch) {}
    ~AudioEndedTimerCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        auto& ps = patron_skyrimnet_state();
        std::lock_guard<std::mutex> lk(ps.mtx);
        if (ps.epoch != epoch_) {
            return;
        }
        ps.audio_in_flight = false;
        ps.audio_in_flight_pumps = 0;
        if (a_result.IsInt()) {
            const std::int32_t raw = a_result.GetSInt();
            ps.raw_ms_since_last_audio_ended = static_cast<std::uint32_t>(std::max<std::int32_t>(0, raw));
            ps.has_audio_ended = true;
            if (ps.raw_ms_since_last_audio_ended > 0) {
                ps.saw_tts_audio_played = true;
                ps.last_audio_nonzero_tp = std::chrono::steady_clock::now();
            }
        }
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::uint64_t epoch_ = 0;
};

class RecordingInputCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit RecordingInputCallback(std::uint64_t epoch) : epoch_(epoch) {}
    ~RecordingInputCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        auto& ps = patron_skyrimnet_state();
        std::lock_guard<std::mutex> lk(ps.mtx);
        if (ps.epoch != epoch_) {
            return;
        }
        ps.recording_in_flight = false;
        ps.recording_in_flight_pumps = 0;
        if (a_result.IsBool()) {
            ps.is_recording_input = a_result.GetBool();
            ps.has_recording_input = true;
            if (ps.is_recording_input) {
                ps.last_audio_nonzero_tp = std::chrono::steady_clock::now();
            }
        } else if (a_result.IsInt()) {
            ps.is_recording_input = (a_result.GetSInt() != 0);
            ps.has_recording_input = true;
            if (ps.is_recording_input) {
                ps.last_audio_nonzero_tp = std::chrono::steady_clock::now();
            }
        }
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::uint64_t epoch_ = 0;
};

class RegisterVirtualNpcCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit RegisterVirtualNpcCallback(std::string entity_name)
        : entity_name_(std::move(entity_name)) {}
    ~RegisterVirtualNpcCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        const std::int32_t code = a_result.IsInt() ? a_result.GetSInt() : -1;
        if (code == 0) {
            SKSE::log::info("SkyLive patron: RegisterVirtualNPC('{}') -> OK", entity_name_);
        } else {
            SKSE::log::warn("SkyLive patron: RegisterVirtualNPC('{}') -> status {}", entity_name_, code);
        }
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::string entity_name_;
};

struct PatronNarrationJob {
    std::uint64_t epoch = 0;
    std::string entity_name;
    std::string voice_effect_id;
    std::string cue_ru;
    std::string entity_uuid;
    std::string player_uuid;
    std::uint32_t entity_uuid_attempts = 0;
    std::uint32_t player_uuid_attempts = 0;
};

bool dispatch_resolve_entity_uuid(std::shared_ptr<PatronNarrationJob> job);
void dispatch_resolve_player_uuid(std::shared_ptr<PatronNarrationJob> job);
void dispatch_apply_voice_effect(std::shared_ptr<PatronNarrationJob> job);
void dispatch_fire_direct_narration(std::shared_ptr<PatronNarrationJob> job);

class PatronDirectNarrationCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit PatronDirectNarrationCallback(std::shared_ptr<PatronNarrationJob> job)
        : job_(std::move(job)) {}
    ~PatronDirectNarrationCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        const std::int32_t code = a_result.IsInt() ? a_result.GetSInt() : -1;
        if (code == 0) {
            SKSE::log::info(
                "SkyLive patron: DirectNarrationByUUID('{}', effect='{}') -> OK",
                job_->entity_name,
                job_->voice_effect_id
            );
        } else {
            SKSE::log::warn(
                "SkyLive patron: DirectNarrationByUUID('{}', uuid='{}') -> status {}",
                job_->entity_name,
                job_->entity_uuid,
                code
            );
        }
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::shared_ptr<PatronNarrationJob> job_;
};

class PatronVoiceEffectCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit PatronVoiceEffectCallback(std::shared_ptr<PatronNarrationJob> job)
        : job_(std::move(job)) {}
    ~PatronVoiceEffectCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        if (!is_patron_epoch_current(job_->epoch)) {
            return;
        }
        const std::int32_t code = a_result.IsInt() ? a_result.GetSInt() : -1;
        if (code != 0) {
            SKSE::log::warn(
                "SkyLive patron: SetVoiceEffectByUUID('{}', '{}') returned {} (proceeding with narration)",
                job_->entity_name,
                job_->voice_effect_id,
                code
            );
        }
        if (auto* tasks = SKSE::GetTaskInterface()) {
            auto job = job_;
            tasks->AddTask([job = std::move(job)]() {
                dispatch_fire_direct_narration(job);
            });
        }
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::shared_ptr<PatronNarrationJob> job_;
};

class PatronPlayerUuidCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit PatronPlayerUuidCallback(std::shared_ptr<PatronNarrationJob> job)
        : job_(std::move(job)) {}
    ~PatronPlayerUuidCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        if (!is_patron_epoch_current(job_->epoch)) {
            return;
        }
        if (a_result.IsString() && !a_result.GetString().empty()) {
            job_->player_uuid = std::string(a_result.GetString());
            if (auto* tasks = SKSE::GetTaskInterface()) {
                auto job = job_;
                tasks->AddTask([job = std::move(job)]() {
                    dispatch_apply_voice_effect(job);
                });
            }
            return;
        }
        if (++job_->player_uuid_attempts < 8U) {
            if (auto* tasks = SKSE::GetTaskInterface()) {
                auto job = job_;
                tasks->AddTask([job = std::move(job)]() {
                    dispatch_resolve_player_uuid(job);
                });
            }
            return;
        }
        SKSE::log::warn(
            "SkyLive patron: GetEntityUUID(player) returned empty; falling back to broadcast DirectNarrationByUUID"
        );
        if (auto* tasks = SKSE::GetTaskInterface()) {
            auto job = job_;
            tasks->AddTask([job = std::move(job)]() {
                dispatch_apply_voice_effect(job);
            });
        }
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::shared_ptr<PatronNarrationJob> job_;
};

class PatronEntityUuidCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit PatronEntityUuidCallback(std::shared_ptr<PatronNarrationJob> job)
        : job_(std::move(job)) {}
    ~PatronEntityUuidCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        if (!is_patron_epoch_current(job_->epoch)) {
            return;
        }
        if (a_result.IsString() && !a_result.GetString().empty()) {
            job_->entity_uuid = std::string(a_result.GetString());
            if (auto* tasks = SKSE::GetTaskInterface()) {
                auto job = job_;
                tasks->AddTask([job = std::move(job)]() {
                    dispatch_resolve_player_uuid(job);
                });
            }
            return;
        }
        if (++job_->entity_uuid_attempts < 40U) {
            if (auto* tasks = SKSE::GetTaskInterface()) {
                auto job = job_;
                tasks->AddTask([job = std::move(job)]() {
                    (void)dispatch_resolve_entity_uuid(job);
                });
            }
            return;
        }
        SKSE::log::warn(
            "SkyLive patron: GetVirtualNPCUUID('{}') stayed empty after {} retries; dropping narration cue",
            job_->entity_name,
            job_->entity_uuid_attempts
        );
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::shared_ptr<PatronNarrationJob> job_;
};

bool dispatch_resolve_entity_uuid(std::shared_ptr<PatronNarrationJob> job) {
    if (!job || !is_patron_epoch_current(job->epoch) || !is_gameplay_ready_for_vm()) {
        return false;
    }
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!vm) {
        return false;
    }
    const RE::BSFixedString cls("SkyrimNetApi");
    const RE::BSFixedString fn("GetVirtualNPCUUID");
    auto* args = RE::MakeFunctionArguments(to_bs_fixed(job->entity_name));
    RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> callback(
        new PatronEntityUuidCallback(std::move(job))
    );
    return vm->DispatchStaticCall(cls, fn, args, callback);
}

void dispatch_resolve_player_uuid(std::shared_ptr<PatronNarrationJob> job) {
    if (!job || !is_patron_epoch_current(job->epoch) || !is_gameplay_ready_for_vm()) {
        return;
    }
    auto* player = RE::PlayerCharacter::GetSingleton();
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!player || !vm) {
        return;
    }
    RE::Actor* player_actor = player;
    const RE::BSFixedString cls("SkyrimNetApi");
    const RE::BSFixedString fn("GetEntityUUID");
    auto* args = RE::MakeFunctionArguments(std::move(player_actor));
    RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> callback(
        new PatronPlayerUuidCallback(std::move(job))
    );
    if (!vm->DispatchStaticCall(cls, fn, args, callback)) {
        SKSE::log::warn("SkyLive patron: GetEntityUUID(player) dispatch failed");
    }
}

void dispatch_apply_voice_effect(std::shared_ptr<PatronNarrationJob> job) {
    if (!job || !is_patron_epoch_current(job->epoch) || !is_gameplay_ready_for_vm()) {
        return;
    }
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!vm) {
        return;
    }
    const RE::BSFixedString cls("SkyrimNetApi");
    const RE::BSFixedString fn("SetVoiceEffectByUUID");
    auto* args = RE::MakeFunctionArguments(
        to_bs_fixed(job->entity_uuid),
        to_bs_fixed(job->voice_effect_id)
    );
    RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> callback(
        new PatronVoiceEffectCallback(std::move(job))
    );
    if (!vm->DispatchStaticCall(cls, fn, args, callback)) {
        SKSE::log::warn("SkyLive patron: SetVoiceEffectByUUID('{}') dispatch failed", job->entity_name);
    }
}

void dispatch_fire_direct_narration(std::shared_ptr<PatronNarrationJob> job) {
    if (!job || !is_patron_epoch_current(job->epoch) || !is_gameplay_ready_for_vm()) {
        return;
    }
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!vm) {
        return;
    }
    const RE::BSFixedString cls("SkyrimNetApi");
    const RE::BSFixedString fn("DirectNarrationByUUID");
    auto* args = RE::MakeFunctionArguments(
        to_bs_fixed(job->cue_ru),
        to_bs_fixed(job->entity_uuid),
        to_bs_fixed(job->player_uuid)
    );
    RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> callback(
        new PatronDirectNarrationCallback(std::move(job))
    );
    if (!vm->DispatchStaticCall(cls, fn, args, callback)) {
        SKSE::log::warn("SkyLive patron: DirectNarrationByUUID('{}') dispatch failed", job->entity_name);
    }
}

class ClearVoiceEffectUuidCallback final : public RE::BSScript::IStackCallbackFunctor {
public:
    explicit ClearVoiceEffectUuidCallback(std::string entity_name)
        : entity_name_(std::move(entity_name)) {}
    ~ClearVoiceEffectUuidCallback() override = default;

    void operator()(RE::BSScript::Variable a_result) override {
        if (!a_result.IsString() || a_result.GetString().empty()) {
            return;
        }
        std::string uuid(a_result.GetString());
        if (auto* tasks = SKSE::GetTaskInterface()) {
            tasks->AddTask([entity_name = entity_name_, uuid = std::move(uuid)]() {
                auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
                if (!vm) return;
                const RE::BSFixedString cls("SkyrimNetApi");
                const RE::BSFixedString fn("ClearVoiceEffectByUUID");
                auto* args = RE::MakeFunctionArguments(to_bs_fixed(uuid));
                RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> noop;
                (void)vm->DispatchStaticCall(cls, fn, args, noop);
                SKSE::log::info("SkyLive patron: ClearVoiceEffectByUUID('{}', uuid='{}')", entity_name, uuid);
            });
        }
    }

    void SetObject(const RE::BSTSmartPointer<RE::BSScript::Object>&) override {}

private:
    std::string entity_name_;
};

}  // namespace

CommonLibBackend::CommonLibBackend(const SandboxManifestData& manifest)
    : manifest_(manifest) {}

RE::TESForm* CommonLibBackend::lookup_form(const EngineFormKey& key) {
    if (key.empty()) return nullptr;
    auto* dh = RE::TESDataHandler::GetSingleton();
    if (!dh) return nullptr;
    return dh->LookupForm(key.local_id, key.plugin);
}

RE::Actor* CommonLibBackend::find_placed_actor_for_base(RE::TESNPC* base_npc) {
    if (!base_npc) return nullptr;
    if (auto* plists = RE::ProcessLists::GetSingleton()) {
        for (const auto* arr : {
                 &plists->highActorHandles,
                 &plists->middleHighActorHandles,
                 &plists->middleLowActorHandles,
                 &plists->lowActorHandles,
             }) {
            for (const auto& h : *arr) {
                if (auto a = h.get()) {
                    if (a->GetActorBase() == base_npc && !a->IsPlayerRef() && !a->IsDeleted()) {
                        return a.get();
                    }
                }
            }
        }
    }
    auto* player = RE::PlayerCharacter::GetSingleton();
    if (player) {
        std::vector<RE::TESObjectCELL*> cells;
        auto push_cell = [&](RE::TESObjectCELL* c) {
            if (c && c->IsAttached() && std::find(cells.begin(), cells.end(), c) == cells.end()) {
                cells.push_back(c);
            }
        };
        push_cell(player->GetParentCell());
        if (auto* tes = RE::TES::GetSingleton()) {
            push_cell(tes->interiorCell);
            if (tes->gridCells) {
                const std::uint32_t len = tes->gridCells->length;
                for (std::uint32_t x = 0; x < len; ++x) {
                    for (std::uint32_t y = 0; y < len; ++y) {
                        push_cell(tes->gridCells->GetCell(x, y));
                    }
                }
            }
        }
        RE::Actor* found = nullptr;
        for (RE::TESObjectCELL* c : cells) {
            c->ForEachReference([&](RE::TESObjectREFR& ref) -> RE::BSContainer::ForEachResult {
                if (auto* a = ref.As<RE::Actor>()) {
                    if (a->GetActorBase() == base_npc && !a->IsPlayerRef() && !a->IsDeleted()) {
                        found = a;
                        return RE::BSContainer::ForEachResult::kStop;
                    }
                }
                return RE::BSContainer::ForEachResult::kContinue;
            });
            if (found) return found;
        }
    }
    return nullptr;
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
            if (auto* as_npc = base_or_ref->As<RE::TESNPC>()) {
                return find_placed_actor_for_base(as_npc);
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
    RE::TESNPC* npc = form->As<RE::TESNPC>();
    if (npc) {
        npc->actorData.actorBaseFlags.reset(
            RE::ACTOR_BASE_DATA::Flag::kEssential,
            RE::ACTOR_BASE_DATA::Flag::kProtected
        );
    }
    RE::Actor* actor = form->As<RE::Actor>();
    if (!actor && npc) {
        actor = find_placed_actor_for_base(npc);
    }
    if (actor) {
        if (!actor->IsDead(true)) {
            actor->KillImmediate();
            (void)banish_and_disable_actor(actor, holding_marker());
        }
        return true;
    }
    if (npc && npc->GetFormID() != 0U) {
        std::lock_guard<std::mutex> lk(deferred_mtx_);
        deferred_pre_deceased_base_fids_.insert(npc->GetFormID());
        return true;
    }
    return false;
}

uint32_t CommonLibBackend::process_deferred_pre_deceased() {
    std::unordered_set<RE::FormID> pending;
    {
        std::lock_guard<std::mutex> lk(deferred_mtx_);
        if (deferred_pre_deceased_base_fids_.empty()) {
            return 0;
        }
        pending = deferred_pre_deceased_base_fids_;
    }

    auto* marker = holding_marker();
    std::vector<RE::FormID> killed_bases;
    auto handle_actor = [&](RE::Actor* actor) {
        if (!actor || actor->IsPlayerRef() || actor->IsDeleted()) return;
        auto* base = actor->GetActorBase();
        if (!base) return;
        const RE::FormID bfid = base->GetFormID();
        if (!pending.contains(bfid)) return;
        base->actorData.actorBaseFlags.reset(
            RE::ACTOR_BASE_DATA::Flag::kEssential,
            RE::ACTOR_BASE_DATA::Flag::kProtected
        );
        if (!actor->IsDead(true)) {
            actor->KillImmediate();
        }
        (void)banish_and_disable_actor(actor, marker);
        killed_bases.push_back(bfid);
    };

    if (auto* plists = RE::ProcessLists::GetSingleton()) {
        for (const auto* arr : {
                 &plists->highActorHandles,
                 &plists->middleHighActorHandles,
                 &plists->middleLowActorHandles,
                 &plists->lowActorHandles,
             }) {
            for (const auto& h : *arr) {
                if (auto a = h.get()) {
                    handle_actor(a.get());
                }
            }
        }
    }

    if (!killed_bases.empty()) {
        std::lock_guard<std::mutex> lk(deferred_mtx_);
        for (RE::FormID bfid : killed_bases) {
            deferred_pre_deceased_base_fids_.erase(bfid);
        }
    }
    return static_cast<uint32_t>(killed_bases.size());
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
        actor->Resurrect(true, true);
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
        const bool p_sol = is_solstheim_world(pws);
        const bool p_tam = is_tamriel_world(pws);
        if ((!p_tam && !p_sol) || (cmd.on_solstheim != p_sol)) {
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
        float tz = ppos.z;
        if (auto* tes = RE::TES::GetSingleton()) {
            float land_z = 0.0f;
            if (tes->GetLandHeight(RE::NiPoint3{static_cast<float>(tx), static_cast<float>(ty), ppos.z}, land_z) &&
                std::isfinite(land_z)) {
                tz = land_z + 12.0f;
            }
        }
        const RE::NiPoint3 target_pos{static_cast<float>(tx), static_cast<float>(ty), tz};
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
        return banish_and_disable_actor(actor, holding_marker());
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
    {
        auto& st = virtual_npc_callback_state();
        std::lock_guard<std::mutex> lk(st.mtx);
        ++st.epoch;
        st.outcomes.clear();
        st.has_active_list = false;
        st.active_list = {};
    }
    initial_holding_sweep_done_ = false;
    reset_patron_runtime_state();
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

    (void)banish_and_disable_actor(stock, holding_marker());
    return true;
}

bool CommonLibBackend::banish_stock_actor(const EngineFormKey& stock_achr) {
    auto* stock_form = lookup_form(stock_achr);
    auto* stock = stock_form ? stock_form->As<RE::Actor>() : nullptr;
    if (!stock || stock->IsPlayerRef() || stock->IsDisabled() || stock->IsDeleted()) {
        return false;
    }
    return banish_and_disable_actor(stock, holding_marker());
}

std::vector<EngineFormKey> CommonLibBackend::query_loaded_stock_actors() {
    std::vector<EngineFormKey> out;
    auto* player = RE::PlayerCharacter::GetSingleton();
    auto* pcell = player ? player->GetParentCell() : nullptr;
    if (!player || !pcell) {
        return out;
    }
    auto* hcell = holding_cell();
    std::vector<RE::TESObjectCELL*> cells;
    auto add_cell = [&](RE::TESObjectCELL* c) {
        if (c && c != hcell && c->IsAttached() &&
            std::find(cells.begin(), cells.end(), c) == cells.end()) {
            cells.push_back(c);
        }
    };
    add_cell(pcell);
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

    std::unordered_set<RE::FormID> seen_fids;
    auto collect_ref = [&](RE::TESObjectREFR& ref, bool require_3d_outside_pcell) -> RE::BSContainer::ForEachResult {
        if (ref.IsDisabled() || ref.IsDeleted()) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        auto* actor = ref.As<RE::Actor>();
        if (!actor || actor->IsPlayerRef() || actor->IsDead(true)) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        if (require_3d_outside_pcell && !actor->Is3DLoaded() && actor->GetParentCell() != pcell) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        const RE::FormID fid = actor->GetFormID();
        if (fid == 0 || !seen_fids.insert(fid).second) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        EngineFormKey fk = extract_safe_form_key(&ref);
        if (!fk.empty()) {
            out.push_back(std::move(fk));
        }
        return RE::BSContainer::ForEachResult::kContinue;
    };

    for (RE::TESObjectCELL* cell : cells) {
        cell->ForEachReference([&](RE::TESObjectREFR& ref) {
            return collect_ref(ref, false);
        });
    }
    if (!pcell->IsInteriorCell()) {
        if (auto* ws = player->GetWorldspace();
            ws && ws->persistentCell && ws->persistentCell != hcell && ws->persistentCell->IsAttached() &&
            std::find(cells.begin(), cells.end(), ws->persistentCell) == cells.end()) {
            ws->persistentCell->ForEachReferenceInRange(
                player->GetPosition(),
                8192.0f,
                [&](RE::TESObjectREFR& ref) {
                    return collect_ref(ref, true);
                }
            );
        }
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
            !actor->IsAIEnabled() ||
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

uint32_t CommonLibBackend::sanitize_world_and_holding_actors(
    const std::vector<ResidentSwapCommand>& active_swaps,
    const std::vector<EngineFormKey>& active_migrant_refs,
    bool force_full_sweep
) {
    auto* player = RE::PlayerCharacter::GetSingleton();
    if (!player) {
        return 0;
    }

    auto* hcell = holding_cell();
    const RE::FormID hcell_fid = hcell ? hcell->GetFormID() : 0U;
    auto* marker = holding_marker();
    uint32_t actions = 0;

    // 1. Rescue player if loaded/falling below floorless z in SkyLive_HoldingCell
    if (hcell && player->GetParentCell() == hcell && player->GetPosition().z < -128.0f) {
        auto* coc_form = lookup_form(EngineFormKey{manifest_.plugin_name, 0x000952U});
        auto* coc_ref = coc_form ? coc_form->As<RE::TESObjectREFR>() : marker;
        if (coc_ref) {
            player->MoveTo(coc_ref);
        } else {
            player->SetPosition(RE::NiPoint3{0.0f, -128.0f, 16.0f}, true);
        }
        ++actions;
    }

    std::unordered_set<uint32_t> active_swap_indices;
    active_swap_indices.reserve(active_swaps.size());
    std::unordered_set<RE::FormID> managed_heal_fids;
    managed_heal_fids.reserve(active_swaps.size() + active_migrant_refs.size());
    std::unordered_set<RE::FormID> banished_stock_fids;
    banished_stock_fids.reserve(active_swaps.size() + manifest_.banish_stock_refs.size());

    for (const auto& cmd : active_swaps) {
        active_swap_indices.insert(cmd.resident_index);
        if (auto* new_form = lookup_form(cmd.new_achr)) {
            if (auto* new_actor = new_form->As<RE::Actor>()) {
                if (const RE::FormID nfid = new_actor->GetFormID(); nfid != 0U) {
                    managed_heal_fids.insert(nfid);
                }
            }
        }
        if (auto* stock_form = lookup_form(cmd.stock_achr)) {
            if (auto* stock_actor = stock_form->As<RE::Actor>()) {
                if (const RE::FormID sfid = stock_actor->GetFormID(); sfid != 0U) {
                    banished_stock_fids.insert(sfid);
                }
            }
        }
    }
    for (const auto& mref : active_migrant_refs) {
        if (auto* mform = lookup_form(mref)) {
            if (auto* mactor = mform->As<RE::Actor>()) {
                if (const RE::FormID mfid = mactor->GetFormID(); mfid != 0U) {
                    managed_heal_fids.insert(mfid);
                }
            }
        }
    }
    for (const auto& bref : manifest_.banish_stock_refs) {
        if (auto* stock_form = lookup_form(bref)) {
            if (auto* stock_actor = stock_form->As<RE::Actor>()) {
                if (const RE::FormID sfid = stock_actor->GetFormID(); sfid != 0U) {
                    banished_stock_fids.insert(sfid);
                }
            }
        }
    }

    std::unordered_set<uint32_t> active_migrant_local_ids;
    active_migrant_local_ids.reserve(active_migrant_refs.size());
    for (const auto& mref : active_migrant_refs) {
        if (mref.local_id != 0U) {
            active_migrant_local_ids.insert(mref.local_id & 0x00FFFFFFU);
        }
    }

    // 2. Sweep SkyLive_HoldingCell reserve actors & banished stock actors (with quest-alias unlock)
    auto* ui = RE::UI::GetSingleton();
    const bool ui_loading = !ui || ui->IsMenuOpen(RE::MainMenu::MENU_NAME) || ui->IsMenuOpen(RE::LoadingMenu::MENU_NAME);
    const bool run_sweep =
        force_full_sweep ||
        !initial_holding_sweep_done_ ||
        (hcell && player->GetParentCell() == hcell);
    if (run_sweep) {
        if (!ui_loading) {
            initial_holding_sweep_done_ = true;
        }

        for (uint32_t local_id : manifest_.migrant_ref_local_ids) {
            if (local_id == 0U) {
                continue;
            }
            auto* form = lookup_form(EngineFormKey{manifest_.plugin_name, local_id});
            auto* actor = form ? form->As<RE::Actor>() : nullptr;
            if (!actor || actor->IsDisabled()) {
                continue;
            }
            const bool in_holding = (hcell != nullptr && actor->GetParentCell() == hcell);
            const bool is_active = active_migrant_local_ids.contains(local_id & 0x00FFFFFFU);
            if (in_holding || (!hcell && !is_active)) {
                if (banish_and_disable_actor(actor, marker)) {
                    ++actions;
                }
            }
        }

        for (const auto& spec : manifest_.resident_replacements) {
            if (active_swap_indices.contains(spec.resident_index)) {
                auto* sform = lookup_form(spec.stock_achr);
                auto* stock = sform ? sform->As<RE::Actor>() : nullptr;
                if (stock && (!stock->IsDisabled() || (hcell && stock->GetParentCell() != hcell))) {
                    if (banish_and_disable_actor(stock, marker)) {
                        ++actions;
                    }
                }
            } else {
                auto* nform = lookup_form(spec.new_achr);
                auto* new_actor = nform ? nform->As<RE::Actor>() : nullptr;
                if (new_actor && !new_actor->IsDisabled() && (!hcell || new_actor->GetParentCell() == hcell)) {
                    if (banish_and_disable_actor(new_actor, nullptr)) {
                        ++actions;
                    }
                }
            }
        }

        for (const auto& bref : manifest_.banish_stock_refs) {
            auto* sform = lookup_form(bref);
            auto* stock = sform ? sform->As<RE::Actor>() : nullptr;
            if (stock && !stock->IsDisabled()) {
                if (banish_and_disable_actor(stock, marker)) {
                    ++actions;
                }
            }
        }
    }

    // 3. Heal active migrants & any broken (AI-disabled / no-process / missing anim-graph) attached NPCs
    for (const auto& mref : active_migrant_refs) {
        auto* form = lookup_form(mref);
        auto* actor = form ? form->As<RE::Actor>() : nullptr;
        if (!actor || actor->IsPlayerRef() || actor->IsDead(true) || actor->IsDeleted()) {
            continue;
        }
        auto* cell = actor->GetParentCell();
        if (!cell || cell == hcell || !cell->IsAttached()) {
            continue;
        }
        const RE::FormID fid = actor->GetFormID();
        if (fid == 0 || has_active_pending_enable(fid)) {
            continue;
        }
        if (actor->IsDisabled() ||
            !actor->IsAIEnabled() ||
            !actor->GetActorRuntimeData().currentProcess ||
            has_loaded_3d_without_anim_graph(actor)) {
            activate_and_wake_actor(actor, nullptr, nullptr, "", hcell_fid);
            ++actions;
        } else {
            clear_broken_anim_strikes(fid);
        }
    }

    auto* pcell = player->GetParentCell();
    if (!pcell || !pcell->IsAttached() || pcell == hcell) {
        return actions;
    }

    std::vector<RE::TESObjectCELL*> cells;
    auto add_cell = [&](RE::TESObjectCELL* c) {
        if (c && c != hcell && c->IsAttached() &&
            std::find(cells.begin(), cells.end(), c) == cells.end()) {
            cells.push_back(c);
        }
    };
    add_cell(pcell);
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

    std::unordered_set<RE::FormID> seen_world_fids;
    auto heal_world_ref = [&](RE::TESObjectREFR& ref, RE::TESObjectCELL* src_cell) -> RE::BSContainer::ForEachResult {
        if (ref.IsDisabled() || ref.IsDeleted()) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        auto* actor = ref.As<RE::Actor>();
        if (!actor || actor->IsPlayerRef() || actor->IsDead(true)) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        const RE::FormID fid = actor->GetFormID();
        if (fid == 0 || !seen_world_fids.insert(fid).second) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        if (!managed_heal_fids.contains(fid)) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        if (banished_stock_fids.contains(fid) || has_active_pending_enable(fid)) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        if (!actor->Is3DLoaded() && src_cell != pcell) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        if (is_mannequin_or_dummy(actor) || !actor->HasKeywordString("ActorTypeNPC")) {
            return RE::BSContainer::ForEachResult::kContinue;
        }
        if (!actor->IsAIEnabled() ||
            !actor->GetActorRuntimeData().currentProcess ||
            has_loaded_3d_without_anim_graph(actor)) {
            activate_and_wake_actor(actor, nullptr, nullptr, "", hcell_fid);
            ++actions;
        } else {
            clear_broken_anim_strikes(fid);
        }
        return RE::BSContainer::ForEachResult::kContinue;
    };

    for (RE::TESObjectCELL* cell : cells) {
        cell->ForEachReference([&](RE::TESObjectREFR& ref) {
            return heal_world_ref(ref, cell);
        });
    }
    if (!pcell->IsInteriorCell()) {
        if (auto* ws = player->GetWorldspace();
            ws && ws->persistentCell && ws->persistentCell != hcell && ws->persistentCell->IsAttached() &&
            std::find(cells.begin(), cells.end(), ws->persistentCell) == cells.end()) {
            RE::TESObjectCELL* psc = ws->persistentCell;
            psc->ForEachReferenceInRange(
                player->GetPosition(),
                8192.0f,
                [&](RE::TESObjectREFR& ref) {
                    return heal_world_ref(ref, psc);
                }
            );
        }
    }

    return actions;
}

void CommonLibBackend::configure_patron_radii(double solitude_radius, double interrupt_radius) {
    patron_solitude_radius_ =
        (std::isfinite(solitude_radius) && solitude_radius > 0.0) ? solitude_radius : 1600.0;
    patron_interrupt_radius_ =
        (std::isfinite(interrupt_radius) && interrupt_radius > 0.0) ? interrupt_radius : 850.0;
}

PlayerContextSnapshot CommonLibBackend::query_player_context() {
    PlayerContextSnapshot out{};
    auto* ui = RE::UI::GetSingleton();
    if (!ui || ui->IsMenuOpen(RE::MainMenu::MENU_NAME) || ui->IsMenuOpen(RE::LoadingMenu::MENU_NAME)) {
        return out;
    }
    auto* player = RE::PlayerCharacter::GetSingleton();
    auto* cell = player ? player->GetParentCell() : nullptr;
    if (!player || !cell || !cell->IsAttached()) {
        return out;
    }

    out.valid = true;
    out.player_name = safe_cstr(player->GetDisplayFullName());
    if (out.player_name.empty()) {
        out.player_name = safe_cstr(player->GetName());
    }
    if (const auto* base = player->GetActorBase()) {
        out.is_female = base->IsFemale();
        if (out.player_name.empty()) {
            out.player_name = safe_cstr(base->GetFullName());
        }
    }
    out.level = player->GetLevel();

    if (const auto* race = player->GetRace()) {
        out.player_race_edid = safe_cstr(race->GetFormEditorID());
        out.player_race_ru = safe_cstr(race->GetFullName());
        if (out.player_race_ru.empty()) {
            out.player_race_ru = safe_cstr(race->GetName());
        }
    }

    out.cell_edid = safe_cstr(cell->GetFormEditorID());
    out.in_interior = cell->IsInteriorCell();
    RE::TESWorldSpace* ws = player->GetWorldspace();
    if (ws) {
        out.worldspace_edid = safe_cstr(ws->GetFormEditorID());
        if (out.worldspace_edid.empty()) {
            if (is_tamriel_world(ws)) {
                out.worldspace_edid = "Tamriel";
            } else if (is_solstheim_world(ws)) {
                out.worldspace_edid = "DLC2SolstheimWorld";
            }
        }
    }

    const EngineFormKey cell_fk = extract_safe_form_key(cell);
    out.in_lal_prison =
        (cell_fk.local_id == kLalPrisonCellLocalId && iequals_ascii(cell_fk.plugin, "Skyrim.esm")) ||
        iequals_ascii(out.cell_edid, kLalPrisonCellEdid);

    if (const auto* loc = player->GetCurrentLocation()) {
        out.location_edid = safe_cstr(loc->GetFormEditorID());
        out.location_ru = safe_cstr(loc->GetFullName());
        if (out.location_ru.empty()) {
            out.location_ru = safe_cstr(loc->GetName());
        }
        out.in_dungeon = is_dungeon_location(loc, out.in_interior);
    }

    out.in_combat = player->IsInCombat();
    out.race_menu_open = ui->IsMenuOpen(RE::RaceSexMenu::MENU_NAME);
    out.message_box_open = ui->IsMenuOpen(RE::MessageBoxMenu::MENU_NAME);
    out.dialogue_menu_open = ui->IsMenuOpen(RE::DialogueMenu::MENU_NAME);
    out.blocking_menu_open =
        ui->GameIsPaused() ||
        ui->IsModalMenuOpen() ||
        ui->IsItemMenuOpen() ||
        out.race_menu_open ||
        out.message_box_open ||
        out.dialogue_menu_open ||
        ui->IsMenuOpen(RE::JournalMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::ContainerMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::InventoryMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::MagicMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::MapMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::FavoritesMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::BarterMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::GiftMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::BookMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::CraftingMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::LockpickingMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::SleepWaitMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::StatsMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::TrainingMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::LevelUpMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::TweenMenu::MENU_NAME) ||
        ui->IsMenuOpen(RE::Console::MENU_NAME);

    auto append_equipped_name = [&](const char* full_name, const char* fallback_name) {
        if (out.equipped_items.size() >= 6U) {
            return;
        }
        std::string name = safe_cstr(full_name);
        if (name.empty()) {
            name = safe_cstr(fallback_name);
        }
        if (!name.empty() &&
            std::find(out.equipped_items.begin(), out.equipped_items.end(), name) == out.equipped_items.end()) {
            out.equipped_items.push_back(std::move(name));
        }
    };

    if (const auto* body_armor = player->GetWornArmor(RE::BGSBipedObjectForm::BipedObjectSlot::kBody)) {
        append_equipped_name(body_armor->GetFullName(), body_armor->GetName());
    }
    for (bool left_hand : {false, true}) {
        const auto* eq = player->GetEquippedObject(left_hand);
        if (!eq) {
            continue;
        }
        if (const auto* weap = eq->As<RE::TESObjectWEAP>()) {
            append_equipped_name(weap->GetFullName(), weap->GetName());
        } else if (const auto* armo = eq->As<RE::TESObjectARMO>()) {
            append_equipped_name(armo->GetFullName(), armo->GetName());
        }
    }

    std::vector<RE::TESObjectCELL*> cells;
    auto add_cell = [&](RE::TESObjectCELL* c) {
        if (c && c->IsAttached() &&
            std::find(cells.begin(), cells.end(), c) == cells.end()) {
            cells.push_back(c);
        }
    };
    add_cell(cell);
    if (!out.in_interior && ws && ws->persistentCell && ws->persistentCell->IsAttached()) {
        add_cell(ws->persistentCell);
    }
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

    const RE::NiPoint3 ppos = player->GetPosition();
    const double solitude_r = patron_solitude_radius_;
    const double interrupt_r = patron_interrupt_radius_;
    const double max_r = std::max(solitude_r, interrupt_r);
    std::unordered_set<RE::FormID> counted_actors;

    for (RE::TESObjectCELL* attached_cell : cells) {
        attached_cell->ForEachReference([&](RE::TESObjectREFR& ref) -> RE::BSContainer::ForEachResult {
            if (ref.IsDisabled() || ref.IsDeleted()) {
                return RE::BSContainer::ForEachResult::kContinue;
            }
            auto* actor = ref.As<RE::Actor>();
            if (!actor || actor->IsPlayerRef() || actor->IsDead(true)) {
                return RE::BSContainer::ForEachResult::kContinue;
            }
            const bool is_npc = actor->HasKeywordString("ActorTypeNPC");
            const bool is_named_tame_animal =
                !is_npc &&
                actor->HasKeywordString("ActorTypeAnimal") &&
                !safe_cstr(actor->GetDisplayFullName()).empty() &&
                !actor->IsHostileToActor(player);
            if (!is_npc && !is_named_tame_animal) {
                return RE::BSContainer::ForEachResult::kContinue;
            }
            const RE::FormID afid = actor->GetFormID();
            if (afid == 0 || !counted_actors.insert(afid).second) {
                return RE::BSContainer::ForEachResult::kContinue;
            }
            const RE::NiPoint3 apos = actor->GetPosition();
            const double dx = static_cast<double>(apos.x) - static_cast<double>(ppos.x);
            const double dy = static_cast<double>(apos.y) - static_cast<double>(ppos.y);
            const double dz = static_cast<double>(apos.z) - static_cast<double>(ppos.z);
            const double dist = std::sqrt(dx * dx + dy * dy + dz * dz);
            if (dist <= max_r) {
                if (is_npc && dist <= solitude_r) {
                    ++out.nearby_npcs_solitude;
                }
                if (dist <= interrupt_r) {
                    ++out.nearby_npcs_interrupt;
                }
            }
            return RE::BSContainer::ForEachResult::kContinue;
        });
    }

    return out;
}

WintersunStateSnapshot CommonLibBackend::query_wintersun_state() {
    WintersunStateSnapshot out{};
    auto* dh = RE::TESDataHandler::GetSingleton();
    if (!dh || !dh->LookupModByName(kWintersunEspName)) {
        return out;
    }
    if (!dh->LookupLoadedModByName(kWintersunEspName) && !dh->LookupLoadedLightModByName(kWintersunEspName)) {
        return out;
    }

    out.mod_loaded = true;

    auto& cache = wintersun_form_cache();
    {
        std::lock_guard<std::mutex> lk(cache.mtx);
        if (!cache.resolved) {
            auto lookup_global = [dh](std::uint32_t local_id) -> RE::TESGlobal* {
                auto* form = dh->LookupForm(local_id, kWintersunEspName);
                return form ? form->As<RE::TESGlobal>() : nullptr;
            };
            cache.initial_pick = lookup_global(kWintersunInitialPickGlobalId);
            cache.is_committed = lookup_global(kWintersunIsCommittedGlobalId);
            cache.favor = lookup_global(kWintersunFavorGlobalId);

            cache.boon_spells.reserve(kWintersunBoonSpells.size());
            for (const auto& spec : kWintersunBoonSpells) {
                if (auto* form = dh->LookupForm(spec.local_id, kWintersunEspName)) {
                    if (auto* spell = form->As<RE::SpellItem>()) {
                        cache.boon_spells.push_back(WintersunFormCache::SpellEntry{spell, spec.deity_key});
                    }
                }
            }
            cache.resolved = true;
        }

        if (cache.initial_pick) {
            out.initial_pick_in_progress = (cache.initial_pick->value > 0.5f);
        }
        if (cache.is_committed) {
            out.is_committed = (cache.is_committed->value > 0.5f);
        }
        if (cache.favor) {
            const double fv = static_cast<double>(cache.favor->value);
            out.favor_pct = std::isfinite(fv) ? fv : 0.0;
        }

        if (out.is_committed) {
            if (auto* player = RE::PlayerCharacter::GetSingleton()) {
                for (const auto& entry : cache.boon_spells) {
                    if (entry.spell && player->HasSpell(entry.spell)) {
                        out.current_deity_key = entry.deity_key;
                        break;
                    }
                }
            }
        }
    }

    return out;
}

SkyrimNetSpeechSnapshot CommonLibBackend::poll_skyrimnet_speech_state() {
    SkyrimNetSpeechSnapshot out{};
    if (!is_gameplay_ready_for_vm()) {
        return out;
    }
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!vm) {
        return out;
    }

    const auto now_tp = std::chrono::steady_clock::now();
    std::uint64_t epoch = 0;
    bool need_queue = false;
    bool need_audio = false;
    bool need_recording = false;

    {
        auto& ps = patron_skyrimnet_state();
        std::lock_guard<std::mutex> lk(ps.mtx);
        epoch = ps.epoch;

        if (!ps.has_first_poll_tp) {
            ps.first_quiet_tp = now_tp;
            ps.has_first_poll_tp = true;
        }

        if (ps.queue_in_flight && ++ps.queue_in_flight_pumps >= 16U) {
            ps.queue_in_flight = false;
            ps.queue_in_flight_pumps = 0;
        }
        if (ps.audio_in_flight && ++ps.audio_in_flight_pumps >= 16U) {
            ps.audio_in_flight = false;
            ps.audio_in_flight_pumps = 0;
        }
        if (ps.recording_in_flight && ++ps.recording_in_flight_pumps >= 16U) {
            ps.recording_in_flight = false;
            ps.recording_in_flight_pumps = 0;
        }

        if (!ps.queue_in_flight) {
            ps.queue_in_flight = true;
            ps.queue_in_flight_pumps = 0;
            need_queue = true;
        }
        if (!ps.audio_in_flight) {
            ps.audio_in_flight = true;
            ps.audio_in_flight_pumps = 0;
            need_audio = true;
        }
        if (!ps.recording_in_flight) {
            ps.recording_in_flight = true;
            ps.recording_in_flight_pumps = 0;
            need_recording = true;
        }

        if (ps.has_queue_size && ps.has_audio_ended && ps.has_recording_input) {
            out.valid = true;
            out.speech_queue_size = ps.speech_queue_size;
            out.is_recording_input = ps.is_recording_input;
            if (ps.speech_queue_size > 0) {
                out.ms_since_last_audio_ended = 0ULL;
            } else if (!ps.saw_tts_audio_played) {
                const auto elapsed_ms =
                    std::chrono::duration_cast<std::chrono::milliseconds>(now_tp - ps.first_quiet_tp).count();
                out.ms_since_last_audio_ended = static_cast<std::uint64_t>(std::max<std::int64_t>(0, elapsed_ms));
            } else if (ps.raw_ms_since_last_audio_ended > 0) {
                out.ms_since_last_audio_ended = static_cast<std::uint64_t>(ps.raw_ms_since_last_audio_ended);
            } else {
                const auto stuck_ms =
                    std::chrono::duration_cast<std::chrono::milliseconds>(now_tp - ps.last_audio_nonzero_tp).count();
                out.ms_since_last_audio_ended =
                    (stuck_ms >= 30000) ? static_cast<std::uint64_t>(stuck_ms) : 0ULL;
            }
        }
    }

    const RE::BSFixedString cls("SkyrimNetApi");
    if (need_queue) {
        auto* args = RE::MakeFunctionArguments();
        RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> cb(new SpeechQueueSizeCallback(epoch));
        if (!vm->DispatchStaticCall(cls, RE::BSFixedString("GetSpeechQueueSize"), args, cb)) {
            auto& ps = patron_skyrimnet_state();
            std::lock_guard<std::mutex> lk(ps.mtx);
            if (ps.epoch == epoch) {
                ps.queue_in_flight = false;
            }
        }
    }
    if (need_audio) {
        auto* args = RE::MakeFunctionArguments();
        RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> cb(new AudioEndedTimerCallback(epoch));
        if (!vm->DispatchStaticCall(cls, RE::BSFixedString("GetTimeSinceLastAudioEnded"), args, cb)) {
            auto& ps = patron_skyrimnet_state();
            std::lock_guard<std::mutex> lk(ps.mtx);
            if (ps.epoch == epoch) {
                ps.audio_in_flight = false;
            }
        }
    }
    if (need_recording) {
        auto* args = RE::MakeFunctionArguments();
        RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> cb(new RecordingInputCallback(epoch));
        if (!vm->DispatchStaticCall(cls, RE::BSFixedString("IsRecordingInput"), args, cb)) {
            auto& ps = patron_skyrimnet_state();
            std::lock_guard<std::mutex> lk(ps.mtx);
            if (ps.epoch == epoch) {
                ps.recording_in_flight = false;
            }
        }
    }

    return out;
}

bool CommonLibBackend::register_virtual_npc(const VirtualNpcRegisterSpec& spec) {
    if (spec.name.empty() || !is_gameplay_ready_for_vm()) {
        return false;
    }
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!vm) {
        return false;
    }

    const std::string mode = spec.conversation_mode.empty() ? std::string("private") : spec.conversation_mode;
    const std::string lang = spec.language.empty() ? std::string("ru") : spec.language;

    const RE::BSFixedString cls("SkyrimNetApi");
    const RE::BSFixedString fn("RegisterVirtualNPC");
    auto* args = RE::MakeFunctionArguments(
        to_bs_fixed(spec.name),
        to_bs_fixed(spec.display_name),
        to_bs_fixed(spec.voice_id),
        to_bs_fixed(mode),
        to_bs_fixed(lang)
    );
    RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> cb(
        new RegisterVirtualNpcCallback(spec.name)
    );
    const bool dispatched = vm->DispatchStaticCall(cls, fn, args, cb);
    if (!dispatched) {
        SKSE::log::warn("SkyLive patron: RegisterVirtualNPC('{}') dispatch failed", spec.name);
    }
    return dispatched;
}

bool CommonLibBackend::trigger_patron_narration(
    const std::string& entity_name,
    const std::string& voice_effect_id,
    const std::string& cue_ru
) {
    if (entity_name.empty() || cue_ru.empty() || !is_gameplay_ready_for_vm()) {
        return false;
    }
    if (!RE::BSScript::Internal::VirtualMachine::GetSingleton()) {
        return false;
    }

    std::uint64_t epoch = 0;
    {
        auto& ps = patron_skyrimnet_state();
        std::lock_guard<std::mutex> lk(ps.mtx);
        epoch = ps.epoch;
    }

    auto job = std::make_shared<PatronNarrationJob>();
    job->epoch = epoch;
    job->entity_name = entity_name;
    job->voice_effect_id = voice_effect_id;
    job->cue_ru = cue_ru;

    const bool dispatched = dispatch_resolve_entity_uuid(std::move(job));
    if (!dispatched) {
        SKSE::log::warn("SkyLive patron: trigger_patron_narration('{}') initial dispatch failed", entity_name);
    }
    return dispatched;
}

bool CommonLibBackend::rescue_player_from_holding_cell() {
    auto* player = RE::PlayerCharacter::GetSingleton();
    auto* hcell = holding_cell();
    if (!player || !hcell || player->GetParentCell() != hcell) {
        return false;
    }
    auto* ext_ref_form = lookup_form(EngineFormKey{"Skyrim.esm", 0x00078785U});
    auto* ext_ref = ext_ref_form ? ext_ref_form->As<RE::TESObjectREFR>() : nullptr;
    if (ext_ref) {
        player->MoveTo(ext_ref);
        if (has_last_exterior_ && !last_ext_solstheim_) {
            player->SetPosition(
                RE::NiPoint3{
                    static_cast<float>(last_ext_x_),
                    static_cast<float>(last_ext_y_),
                    static_cast<float>(last_ext_z_)
                },
                true
            );
        }
        SKSE::log::warn("SkyLive: rescued player out of SkyLive_HoldingCell to Tamriel exterior");
        return true;
    }
    auto* coc_form = lookup_form(EngineFormKey{manifest_.plugin_name, 0x000952U});
    auto* coc_ref = coc_form ? coc_form->As<RE::TESObjectREFR>() : holding_marker();
    if (coc_ref) {
        player->MoveTo(coc_ref);
        return true;
    }
    player->SetPosition(RE::NiPoint3{0.0f, 0.0f, 16.0f}, true);
    return true;
}

bool CommonLibBackend::clear_virtual_npc_voice_effect(const std::string& entity_name) {
    if (entity_name.empty() || !is_gameplay_ready_for_vm()) {
        return false;
    }
    auto* vm = RE::BSScript::Internal::VirtualMachine::GetSingleton();
    if (!vm) {
        return false;
    }
    const RE::BSFixedString cls("SkyrimNetApi");
    const RE::BSFixedString fn("GetVirtualNPCUUID");
    auto* args = RE::MakeFunctionArguments(to_bs_fixed(entity_name));
    RE::BSTSmartPointer<RE::BSScript::IStackCallbackFunctor> callback(
        new ClearVoiceEffectUuidCallback(entity_name)
    );
    return vm->DispatchStaticCall(cls, fn, args, callback);
}

}  // namespace skylive::skse

#endif  // SKYLIVE_WITH_COMMONLIB
