#pragma once

#include <cstdint>
#include <string>
#include <string_view>

namespace skylive {

enum class SimMode : uint8_t {
    Offline = 0,
    Online = 1,
};

enum class PackageKind : uint8_t {
    Work = 0,
    Patrol,
    ContractTravel,
    TavernRest,
    AttackTarget,
    FleeToSafety,
};

enum class TerrainType : uint8_t {
    City = 0,
    Town,
    Village,
    Inn,
    Farm,
    Mine,
    Fort,
    BorderPort,
    BanditCamp,
    ForswornCamp,
    NordicRuin,
    DwarvenRuin,
    VampireLair,
    DragonLair,
    Landmark,
};

enum class FactionStance : uint8_t {
    Hostile = 0,
    Neutral = 1,
    Friendly = 2,
    Allied = 3,
};

enum class NpcRole : uint8_t {
    JarlRuler = 0,
    Steward,
    GuardCaptain,
    CourtMage,
    Blacksmith,
    Innkeeper,
    Merchant,
    Priest,
    Bard,
    Guard,
    Farmer,
    Miner,
    Mercenary,
    Adventurer,
    CarriageDriver,
    Citizen,
    Bandit,
    Necromancer,
};

enum class CombatArchetype : uint8_t {
    Civilian = 0,
    Warrior,
    Archer,
    Mage,
    Rogue,
    Dragon,
};

enum class SquadType : uint8_t {
    Garrison = 0,
    NamedParty,
    HoldPatrol,
    TradeCaravan,
    Carriage,
    BanditRaiders,
    ForswornWarband,
    MercenaryCompany,
    Dragon,
    VampireCoven,
    MigrantGroup,
};

enum class SquadState : uint8_t {
    Idle = 0,
    Traveling,
    ExecutingTask,
    Raiding,
    Fleeing,
    Resting,
    Disbanded,
    Exploring,
};

enum class RelationshipKind : uint8_t {
    Friend = 0,
    Family,
    Employer,
    Debtor,
    Rival,
    BloodFeud,
};

enum class TaskType : uint8_t {
    ClearCamp = 0,
    DragonHunt,
    EscortCaravan,
    TradeDelivery,
    PatrolRoad,
    BountyManhunt,
    RetakeFort,
    SupplyRun,
};

enum class TaskStatus : uint8_t {
    Open = 0,
    Claimed,
    Completed,
    Failed,
    Expired,
};

enum class EventKind : uint8_t {
    Battle = 0,
    NpcDeath,
    DragonAttack,
    ContractIssued,
    ContractCompleted,
    ContractFailed,
    TerrainCaptured,
    RoleSuccession,
    MigrationWave,
    DebtCreated,
    DebtRepaid,
    BloodFeudBorn,
    TradeBoom,
    SimStart,
    DungeonExplored,
};

struct CalendarConfig {
    uint32_t tick_minutes = 15;
    uint32_t ticks_per_hour = 4;
    uint32_t hours_per_day = 24;
    uint32_t days_per_month = 30;
    uint32_t months_per_year = 12;
    uint32_t start_year = 201;
    uint32_t start_month = 8;
    uint32_t start_day = 17;

    uint32_t ticks_per_day() const { return ticks_per_hour * hours_per_day; }
    uint32_t days_per_year() const { return days_per_month * months_per_year; }
    uint64_t ticks_per_year() const { return static_cast<uint64_t>(ticks_per_day()) * days_per_year(); }
};

struct GameDate {
    uint32_t era = 4;
    uint32_t year = 201;
    uint32_t month = 8;
    uint32_t day = 17;
    uint32_t hour = 8;
    uint32_t minute = 0;

    static GameDate from_tick(uint64_t tick, const CalendarConfig& cal);
    std::string format_ru() const;
    std::string format_short() const;
};

struct SimConfig {
    CalendarConfig calendar{};

    double foot_speed_per_tick = 1950.0;
    double caravan_speed_per_tick = 1550.0;
    double patrol_speed_per_tick = 2150.0;
    double carriage_speed_per_tick = 2950.0;
    double dragon_speed_per_tick = 5200.0;
    double ferry_speed_per_tick = 4200.0;

    int32_t daily_food_per_person = 1;
    int32_t daily_food_per_troop = 1;
    int32_t inn_heal_cost_gold = 15;
    int32_t inn_heal_hp_per_day = 45;
    int32_t borrow_threshold_gold = 12;
    int32_t loan_amount_gold = 75;
    int32_t gear_upgrade_cost_t2 = 90;
    int32_t gear_upgrade_cost_t3 = 240;
    int32_t gear_upgrade_cost_t4 = 550;
    int32_t gear_upgrade_cost_t5 = 1100;
    int32_t caravan_profit_per_unit = 8;
    uint32_t caravan_dispatch_interval_hours = 18;
    int32_t carriage_base_fare_gold = 24;
    int32_t carriage_daily_upkeep_gold = 2;
    int32_t carriage_trip_forage_gold = 5;
    int32_t carriage_tavern_spend_gold = 8;
    int32_t mercenary_daily_upkeep_gold = 3;
    int32_t mercenary_carouse_base_gold = 12;
    int32_t wealth_tax_threshold_gold = 260;
    double wealth_tax_rate = 0.06;
    int32_t guard_daily_wage_gold = 2;
    int32_t garrison_recruit_cost_gold = 25;

    uint32_t max_rounds = 6;
    uint16_t max_npc_level = 65;
    double ranged_opening_multiplier = 0.45;
    double fort_defense_bonus = 0.35;
    double city_defense_bonus = 0.45;
    double village_defense_bonus = 0.20;
    double armor_mitigation_per_tier = 0.08;
    double base_hit_damage = 9.0;
    double damage_per_level = 1.65;
    double dragon_aoe_multiplier = 3.20;
    double named_lethality_chance = 0.34;
    double civilian_shelter_leak_chance = 0.14;
    double pursuit_casualty_chance = 0.22;
    double base_retreat_hp_ratio = 0.30;
    double coward_retreat_hp_ratio = 0.45;
    double brave_retreat_hp_ratio = 0.18;
    uint32_t xp_gain_per_victory = 1;
    uint32_t xp_per_combat_base = 28;
    uint32_t xp_per_enemy_level = 5;
    uint32_t xp_per_contract_difficulty = 40;

    uint32_t raid_check_interval_hours = 12;
    double bandit_raid_chance_per_check = 0.14;
    double forsworn_raid_chance_per_check = 0.14;
    double vampire_raid_chance_per_check = 0.08;
    uint16_t bandit_level_min = 5;
    uint16_t bandit_level_max = 15;
    uint16_t guard_level_min = 15;
    uint16_t guard_level_max = 30;
    uint16_t dragon_level = 65;
    uint32_t dragon_raid_interval_days = 90;
    uint32_t max_active_raiding_parties = 14;
    uint32_t lair_respawn_min_days = 28;
    uint32_t lair_respawn_max_days = 46;
    uint32_t dragon_roost_respawn_min_days = 75;
    uint32_t dragon_roost_respawn_max_days = 120;
    uint32_t hold_garrison_regen_days = 7;
    uint32_t max_open_tasks = 48;
    uint32_t task_expiry_days = 21;
    uint32_t bidding_interval_hours = 4;

    uint32_t migrant_pool_size = 300;
    uint32_t migration_day_of_month = 1;
    uint32_t min_monthly_inflow = 0;
    uint32_t max_monthly_inflow = 35;
    int32_t initial_migrant_gold_min = 22;
    int32_t initial_migrant_gold_max = 68;
    uint16_t migrant_level_min = 1;
    uint16_t migrant_level_max = 3;

    uint32_t max_rumors_per_terrain = 14;
    uint32_t rumor_ttl_days = 45;
    uint8_t min_importance_for_chronicle = 2;
};

TerrainType parse_terrain_type(std::string_view s);
std::string_view to_string(TerrainType t);
std::string_view to_ru_string(TerrainType t);

NpcRole parse_npc_role(std::string_view s);
std::string_view to_string(NpcRole r);
std::string_view to_ru_string(NpcRole r);

CombatArchetype parse_combat_archetype(std::string_view s);
std::string_view to_string(CombatArchetype a);

FactionStance parse_faction_stance(std::string_view s);
std::string_view to_string(FactionStance s);

SquadType parse_squad_type(std::string_view s);
std::string_view to_string(SquadType s);
std::string_view to_string(SquadState s);

RelationshipKind parse_relationship_kind(std::string_view s);
std::string_view to_string(RelationshipKind k);
std::string_view to_ru_string(RelationshipKind k);

std::string_view to_string(TaskType t);
std::string_view to_ru_string(TaskType t);
std::string_view to_string(TaskStatus s);
std::string_view to_string(EventKind k);

bool is_civilian_role(NpcRole r);
bool is_hostile_terrain_type(TerrainType t);
bool is_settled_terrain_type(TerrainType t);

}  // namespace skylive
