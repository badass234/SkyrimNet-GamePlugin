#include "skylive/types.hpp"

#include <array>
#include <format>

namespace skylive {

namespace {

constexpr std::array<std::string_view, 12> kTamrielMonthsRu = {
    "Утренней звезды",
    "Восхода солнца",
    "Первого зерна",
    "Руки дождя",
    "Второго зерна",
    "Середины года",
    "Высокого солнца",
    "Последнего зерна",
    "Огня очага",
    "Начала морозов",
    "Тёмных сумерек",
    "Вечерней звезды",
};

}  // namespace

GameDate GameDate::from_tick(uint64_t tick, const CalendarConfig& cal) {
    const uint64_t ticks_per_day = cal.ticks_per_day();
    const uint64_t total_days = tick / ticks_per_day;
    const uint64_t day_tick = tick % ticks_per_day;
    const uint32_t total_minutes = static_cast<uint32_t>(day_tick * cal.tick_minutes + 8U * 60U);  // Start at 08:00
    const uint32_t extra_day = total_minutes / (24U * 60U);
    const uint32_t min_of_day = total_minutes % (24U * 60U);

    // Zero-based month & day offset from start_year/start_month/start_day
    const uint64_t start_total_days =
        static_cast<uint64_t>(cal.start_year) * cal.days_per_year() +
        static_cast<uint64_t>(cal.start_month - 1U) * cal.days_per_month +
        static_cast<uint64_t>(cal.start_day - 1U);

    const uint64_t abs_days = start_total_days + total_days + extra_day;
    GameDate out;
    out.era = 4;
    out.year = static_cast<uint32_t>(abs_days / cal.days_per_year());
    const uint32_t rem_days = static_cast<uint32_t>(abs_days % cal.days_per_year());
    out.month = (rem_days / cal.days_per_month) + 1U;
    out.day = (rem_days % cal.days_per_month) + 1U;
    out.hour = min_of_day / 60U;
    out.minute = min_of_day % 60U;
    return out;
}

std::string GameDate::format_ru() const {
    const std::string_view mname =
        (month >= 1 && month <= 12) ? kTamrielMonthsRu[month - 1] : "Последнего зерна";
    return std::format("{} {}, 4Э {}, {:02d}:{:02d}", day, mname, year, hour, minute);
}

std::string GameDate::format_short() const {
    const std::string_view mname =
        (month >= 1 && month <= 12) ? kTamrielMonthsRu[month - 1] : "Последнего зерна";
    return std::format("{} {}, 4Э {}", day, mname, year);
}

TerrainType parse_terrain_type(std::string_view s) {
    if (s == "City") return TerrainType::City;
    if (s == "Town") return TerrainType::Town;
    if (s == "Village") return TerrainType::Village;
    if (s == "Inn") return TerrainType::Inn;
    if (s == "Farm") return TerrainType::Farm;
    if (s == "Mine") return TerrainType::Mine;
    if (s == "Fort") return TerrainType::Fort;
    if (s == "BorderPort") return TerrainType::BorderPort;
    if (s == "BanditCamp") return TerrainType::BanditCamp;
    if (s == "ForswornCamp") return TerrainType::ForswornCamp;
    if (s == "NordicRuin") return TerrainType::NordicRuin;
    if (s == "DwarvenRuin") return TerrainType::DwarvenRuin;
    if (s == "VampireLair") return TerrainType::VampireLair;
    if (s == "DragonLair") return TerrainType::DragonLair;
    return TerrainType::Landmark;
}

std::string_view to_string(TerrainType t) {
    switch (t) {
        case TerrainType::City: return "City";
        case TerrainType::Town: return "Town";
        case TerrainType::Village: return "Village";
        case TerrainType::Inn: return "Inn";
        case TerrainType::Farm: return "Farm";
        case TerrainType::Mine: return "Mine";
        case TerrainType::Fort: return "Fort";
        case TerrainType::BorderPort: return "BorderPort";
        case TerrainType::BanditCamp: return "BanditCamp";
        case TerrainType::ForswornCamp: return "ForswornCamp";
        case TerrainType::NordicRuin: return "NordicRuin";
        case TerrainType::DwarvenRuin: return "DwarvenRuin";
        case TerrainType::VampireLair: return "VampireLair";
        case TerrainType::DragonLair: return "DragonLair";
        case TerrainType::Landmark: return "Landmark";
    }
    return "Landmark";
}

std::string_view to_ru_string(TerrainType t) {
    switch (t) {
        case TerrainType::City: return "Город";
        case TerrainType::Town: return "Поселение";
        case TerrainType::Village: return "Деревня";
        case TerrainType::Inn: return "Таверна";
        case TerrainType::Farm: return "Ферма";
        case TerrainType::Mine: return "Шахта";
        case TerrainType::Fort: return "Форт";
        case TerrainType::BorderPort: return "Пограничный узел / Порт";
        case TerrainType::BanditCamp: return "Лагерь разбойников";
        case TerrainType::ForswornCamp: return "Лагерь изгоев";
        case TerrainType::NordicRuin: return "Нордские руины";
        case TerrainType::DwarvenRuin: return "Двемерские руины";
        case TerrainType::VampireLair: return "Логово вампиров";
        case TerrainType::DragonLair: return "Логово дракона";
        case TerrainType::Landmark: return "Урочище";
    }
    return "Урочище";
}

NpcRole parse_npc_role(std::string_view s) {
    if (s == "jarl_ruler") return NpcRole::JarlRuler;
    if (s == "steward") return NpcRole::Steward;
    if (s == "guard_captain") return NpcRole::GuardCaptain;
    if (s == "court_mage") return NpcRole::CourtMage;
    if (s == "blacksmith") return NpcRole::Blacksmith;
    if (s == "innkeeper") return NpcRole::Innkeeper;
    if (s == "merchant") return NpcRole::Merchant;
    if (s == "priest") return NpcRole::Priest;
    if (s == "bard") return NpcRole::Bard;
    if (s == "guard") return NpcRole::Guard;
    if (s == "farmer") return NpcRole::Farmer;
    if (s == "miner") return NpcRole::Miner;
    if (s == "mercenary") return NpcRole::Mercenary;
    if (s == "adventurer") return NpcRole::Adventurer;
    if (s == "carriage_driver") return NpcRole::CarriageDriver;
    if (s == "bandit") return NpcRole::Bandit;
    if (s == "necromancer") return NpcRole::Necromancer;
    return NpcRole::Citizen;
}

std::string_view to_string(NpcRole r) {
    switch (r) {
        case NpcRole::JarlRuler: return "jarl_ruler";
        case NpcRole::Steward: return "steward";
        case NpcRole::GuardCaptain: return "guard_captain";
        case NpcRole::CourtMage: return "court_mage";
        case NpcRole::Blacksmith: return "blacksmith";
        case NpcRole::Innkeeper: return "innkeeper";
        case NpcRole::Merchant: return "merchant";
        case NpcRole::Priest: return "priest";
        case NpcRole::Bard: return "bard";
        case NpcRole::Guard: return "guard";
        case NpcRole::Farmer: return "farmer";
        case NpcRole::Miner: return "miner";
        case NpcRole::Mercenary: return "mercenary";
        case NpcRole::Adventurer: return "adventurer";
        case NpcRole::CarriageDriver: return "carriage_driver";
        case NpcRole::Citizen: return "citizen";
        case NpcRole::Bandit: return "bandit";
        case NpcRole::Necromancer: return "necromancer";
    }
    return "citizen";
}

std::string_view to_ru_string(NpcRole r) {
    switch (r) {
        case NpcRole::JarlRuler: return "ярл / правитель";
        case NpcRole::Steward: return "управитель";
        case NpcRole::GuardCaptain: return "капитан стражи";
        case NpcRole::CourtMage: return "придворный маг";
        case NpcRole::Blacksmith: return "кузнец";
        case NpcRole::Innkeeper: return "трактирщик";
        case NpcRole::Merchant: return "торговец";
        case NpcRole::Priest: return "жрец";
        case NpcRole::Bard: return "бард";
        case NpcRole::Guard: return "стражник";
        case NpcRole::Farmer: return "фермер";
        case NpcRole::Miner: return "шахтёр";
        case NpcRole::Mercenary: return "наёмник";
        case NpcRole::Adventurer: return "авантюрист";
        case NpcRole::CarriageDriver: return "извозчик";
        case NpcRole::Citizen: return "житель";
        case NpcRole::Bandit: return "разбойник";
        case NpcRole::Necromancer: return "некромант";
    }
    return "житель";
}

CombatArchetype parse_combat_archetype(std::string_view s) {
    if (s == "Warrior") return CombatArchetype::Warrior;
    if (s == "Archer") return CombatArchetype::Archer;
    if (s == "Mage") return CombatArchetype::Mage;
    if (s == "Rogue") return CombatArchetype::Rogue;
    if (s == "Dragon") return CombatArchetype::Dragon;
    return CombatArchetype::Civilian;
}

std::string_view to_string(CombatArchetype a) {
    switch (a) {
        case CombatArchetype::Civilian: return "Civilian";
        case CombatArchetype::Warrior: return "Warrior";
        case CombatArchetype::Archer: return "Archer";
        case CombatArchetype::Mage: return "Mage";
        case CombatArchetype::Rogue: return "Rogue";
        case CombatArchetype::Dragon: return "Dragon";
    }
    return "Civilian";
}

FactionStance parse_faction_stance(std::string_view s) {
    if (s == "Hostile") return FactionStance::Hostile;
    if (s == "Friendly") return FactionStance::Friendly;
    if (s == "Allied") return FactionStance::Allied;
    return FactionStance::Neutral;
}

std::string_view to_string(FactionStance s) {
    switch (s) {
        case FactionStance::Hostile: return "Hostile";
        case FactionStance::Neutral: return "Neutral";
        case FactionStance::Friendly: return "Friendly";
        case FactionStance::Allied: return "Allied";
    }
    return "Neutral";
}

SquadType parse_squad_type(std::string_view s) {
    if (s == "Garrison") return SquadType::Garrison;
    if (s == "NamedParty") return SquadType::NamedParty;
    if (s == "HoldPatrol") return SquadType::HoldPatrol;
    if (s == "TradeCaravan") return SquadType::TradeCaravan;
    if (s == "Carriage") return SquadType::Carriage;
    if (s == "BanditRaiders") return SquadType::BanditRaiders;
    if (s == "ForswornWarband") return SquadType::ForswornWarband;
    if (s == "MercenaryCompany") return SquadType::MercenaryCompany;
    if (s == "Dragon") return SquadType::Dragon;
    if (s == "VampireCoven") return SquadType::VampireCoven;
    return SquadType::MigrantGroup;
}

std::string_view to_string(SquadType s) {
    switch (s) {
        case SquadType::Garrison: return "Garrison";
        case SquadType::NamedParty: return "NamedParty";
        case SquadType::HoldPatrol: return "HoldPatrol";
        case SquadType::TradeCaravan: return "TradeCaravan";
        case SquadType::Carriage: return "Carriage";
        case SquadType::BanditRaiders: return "BanditRaiders";
        case SquadType::ForswornWarband: return "ForswornWarband";
        case SquadType::MercenaryCompany: return "MercenaryCompany";
        case SquadType::Dragon: return "Dragon";
        case SquadType::VampireCoven: return "VampireCoven";
        case SquadType::MigrantGroup: return "MigrantGroup";
    }
    return "NamedParty";
}

std::string_view to_string(SquadState s) {
    switch (s) {
        case SquadState::Idle: return "Idle";
        case SquadState::Traveling: return "Traveling";
        case SquadState::ExecutingTask: return "ExecutingTask";
        case SquadState::Raiding: return "Raiding";
        case SquadState::Fleeing: return "Fleeing";
        case SquadState::Resting: return "Resting";
        case SquadState::Disbanded: return "Disbanded";
        case SquadState::Exploring: return "Exploring";
    }
    return "Idle";
}

RelationshipKind parse_relationship_kind(std::string_view s) {
    if (s == "Family") return RelationshipKind::Family;
    if (s == "Employer") return RelationshipKind::Employer;
    if (s == "Debtor") return RelationshipKind::Debtor;
    if (s == "Rival") return RelationshipKind::Rival;
    if (s == "BloodFeud") return RelationshipKind::BloodFeud;
    return RelationshipKind::Friend;
}

std::string_view to_string(RelationshipKind k) {
    switch (k) {
        case RelationshipKind::Friend: return "Friend";
        case RelationshipKind::Family: return "Family";
        case RelationshipKind::Employer: return "Employer";
        case RelationshipKind::Debtor: return "Debtor";
        case RelationshipKind::Rival: return "Rival";
        case RelationshipKind::BloodFeud: return "BloodFeud";
    }
    return "Friend";
}

std::string_view to_ru_string(RelationshipKind k) {
    switch (k) {
        case RelationshipKind::Friend: return "друг";
        case RelationshipKind::Family: return "семья";
        case RelationshipKind::Employer: return "наниматель";
        case RelationshipKind::Debtor: return "должник";
        case RelationshipKind::Rival: return "соперник";
        case RelationshipKind::BloodFeud: return "кровная вражда";
    }
    return "друг";
}

std::string_view to_string(TaskType t) {
    switch (t) {
        case TaskType::ClearCamp: return "ClearCamp";
        case TaskType::DragonHunt: return "DragonHunt";
        case TaskType::EscortCaravan: return "EscortCaravan";
        case TaskType::TradeDelivery: return "TradeDelivery";
        case TaskType::PatrolRoad: return "PatrolRoad";
        case TaskType::BountyManhunt: return "BountyManhunt";
        case TaskType::RetakeFort: return "RetakeFort";
        case TaskType::SupplyRun: return "SupplyRun";
    }
    return "ClearCamp";
}

std::string_view to_ru_string(TaskType t) {
    switch (t) {
        case TaskType::ClearCamp: return "Зачистка логова";
        case TaskType::DragonHunt: return "Охота на дракона";
        case TaskType::EscortCaravan: return "Сопровождение каравана";
        case TaskType::TradeDelivery: return "Торговая доставка";
        case TaskType::PatrolRoad: return "Патрулирование дорог";
        case TaskType::BountyManhunt: return "Розыск и месть";
        case TaskType::RetakeFort: return "Отбить форт";
        case TaskType::SupplyRun: return "Подвоз провизии";
    }
    return "Контракт";
}

std::string_view to_string(TaskStatus s) {
    switch (s) {
        case TaskStatus::Open: return "Open";
        case TaskStatus::Claimed: return "Claimed";
        case TaskStatus::Completed: return "Completed";
        case TaskStatus::Failed: return "Failed";
        case TaskStatus::Expired: return "Expired";
    }
    return "Open";
}

std::string_view to_string(EventKind k) {
    switch (k) {
        case EventKind::Battle: return "Battle";
        case EventKind::NpcDeath: return "NpcDeath";
        case EventKind::DragonAttack: return "DragonAttack";
        case EventKind::ContractIssued: return "ContractIssued";
        case EventKind::ContractCompleted: return "ContractCompleted";
        case EventKind::ContractFailed: return "ContractFailed";
        case EventKind::TerrainCaptured: return "TerrainCaptured";
        case EventKind::RoleSuccession: return "RoleSuccession";
        case EventKind::MigrationWave: return "MigrationWave";
        case EventKind::DebtCreated: return "DebtCreated";
        case EventKind::DebtRepaid: return "DebtRepaid";
        case EventKind::BloodFeudBorn: return "BloodFeudBorn";
        case EventKind::TradeBoom: return "TradeBoom";
        case EventKind::SimStart: return "SimStart";
        case EventKind::DungeonExplored: return "DungeonExplored";
    }
    return "Battle";
}

bool is_civilian_role(NpcRole r) {
    switch (r) {
        case NpcRole::Citizen:
        case NpcRole::Farmer:
        case NpcRole::Miner:
        case NpcRole::Merchant:
        case NpcRole::Innkeeper:
        case NpcRole::Blacksmith:
        case NpcRole::Bard:
        case NpcRole::Priest:
        case NpcRole::Steward:
        case NpcRole::CarriageDriver:
            return true;
        default:
            return false;
    }
}

bool is_hostile_terrain_type(TerrainType t) {
    return t == TerrainType::BanditCamp || t == TerrainType::ForswornCamp ||
           t == TerrainType::NordicRuin || t == TerrainType::DwarvenRuin ||
           t == TerrainType::VampireLair || t == TerrainType::DragonLair;
}

bool is_settled_terrain_type(TerrainType t) {
    return t == TerrainType::City || t == TerrainType::Town ||
           t == TerrainType::Village || t == TerrainType::Inn ||
           t == TerrainType::Farm || t == TerrainType::Mine ||
           t == TerrainType::BorderPort;
}

}  // namespace skylive
