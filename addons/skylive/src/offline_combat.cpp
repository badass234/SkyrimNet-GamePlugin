#include "skylive/offline_combat.hpp"

#include <algorithm>
#include <cmath>
#include <format>

namespace skylive {

namespace {

NpcRecord* get_npc_mut(std::vector<NpcRecord>& npcs, uint32_t uid) {
    if (uid == 0 || uid > npcs.size()) return nullptr;
    return &npcs[uid - 1];
}

const NpcRecord* get_npc(const std::vector<NpcRecord>& npcs, uint32_t uid) {
    if (uid == 0 || uid > npcs.size()) return nullptr;
    return &npcs[uid - 1];
}

double troop_unit_power(uint8_t tier, uint16_t level, bool is_dragon) {
    if (is_dragon) {
        return (160.0 + static_cast<double>(level) * 7.5 + static_cast<double>(tier) * 28.0) * 3.0;
    }
    return 14.0 + static_cast<double>(level) * 3.0 + static_cast<double>(tier) * 12.0;
}

double troop_unit_hp(uint8_t tier, uint16_t level, bool is_dragon) {
    if (is_dragon) {
        return 900.0 + static_cast<double>(level) * 26.0;
    }
    return 70.0 + static_cast<double>(level) * 9.0 + static_cast<double>(tier) * 18.0;
}

double squad_avg_bravery(const Squad& sq, const std::vector<NpcRecord>& npcs) {
    if (sq.is_dragon()) return 0.92;
    double sum = 0.0;
    size_t cnt = 0;
    for (uint32_t uid : sq.member_npc_uids) {
        if (const auto* n = get_npc(npcs, uid); n && n->alive) {
            sum += n->bravery;
            ++cnt;
        }
    }
    if (sq.generic_troop_count > 0) {
        double g_brav = (sq.type == SquadType::Garrison || sq.type == SquadType::HoldPatrol) ? 0.72 : 0.58;
        sum += g_brav * static_cast<double>(sq.generic_troop_count);
        cnt += sq.generic_troop_count;
    }
    return cnt > 0 ? (sum / static_cast<double>(cnt)) : 0.55;
}

uint32_t pick_killer_uid(const Squad& winners, const std::vector<NpcRecord>& npcs, DeterministicRng& rng) {
    std::vector<uint32_t> alive_uids;
    for (uint32_t uid : winners.member_npc_uids) {
        if (const auto* n = get_npc(npcs, uid); n && n->alive) {
            alive_uids.push_back(uid);
        }
    }
    if (alive_uids.empty()) return 0;
    return rng.pick(alive_uids);
}

std::string build_killer_desc(const Squad& winners, uint32_t killer_uid, const std::vector<NpcRecord>& npcs) {
    if (const auto* k = get_npc(npcs, killer_uid)) {
        return std::format("{} ({})", k->name_ru, winners.name_ru);
    }
    return winners.name_ru;
}

double compute_total_hp(const Squad& sq, const std::vector<NpcRecord>& npcs, bool skip_sheltered) {
    double hp = sq.generic_hp;
    for (uint32_t uid : sq.member_npc_uids) {
        if (const auto* n = get_npc(npcs, uid); n && n->alive) {
            if (skip_sheltered && is_civilian_role(n->role)) continue;
            hp += std::max(0.0, n->hp);
        }
    }
    return hp;
}

double compute_max_hp(const Squad& sq, const std::vector<NpcRecord>& npcs, bool skip_sheltered) {
    double mhp = sq.generic_max_hp;
    for (uint32_t uid : sq.member_npc_uids) {
        if (const auto* n = get_npc(npcs, uid); n && n->alive) {
            if (skip_sheltered && is_civilian_role(n->role)) continue;
            mhp += n->max_hp;
        }
    }
    return std::max(1.0, mhp);
}

bool has_living_combatants(const Squad& sq, const std::vector<NpcRecord>& npcs) {
    if (sq.generic_troop_count > 0 && sq.generic_hp > 0.0) return true;
    for (uint32_t uid : sq.member_npc_uids) {
        if (const auto* n = get_npc(npcs, uid); n && n->alive && n->hp > 0.0) {
            return true;
        }
    }
    return false;
}

}  // namespace

double OfflineCombatResolver::squad_power(
    const Squad& sq,
    const std::vector<NpcRecord>& npcs,
    const SmartTerrain* terrain_bonus_site,
    const SimConfig& cfg
) {
    double p = 0.0;
    for (uint32_t uid : sq.member_npc_uids) {
        if (const auto* n = get_npc(npcs, uid); n && n->alive) {
            p += n->effective_power() * std::clamp(n->hp / std::max(1.0, n->max_hp), 0.35, 1.0);
        }
    }
    if (sq.generic_troop_count > 0) {
        p += static_cast<double>(sq.generic_troop_count) * troop_unit_power(sq.generic_troop_tier, sq.generic_troop_level, sq.is_dragon());
    }
    if (terrain_bonus_site != nullptr) {
        double bonus = terrain_bonus_site->defense_bonus;
        if (terrain_bonus_site->type == TerrainType::City) bonus = std::max(bonus, cfg.city_defense_bonus);
        else if (terrain_bonus_site->type == TerrainType::Fort) bonus = std::max(bonus, cfg.fort_defense_bonus);
        else if (terrain_bonus_site->type == TerrainType::Village) bonus = std::max(bonus, cfg.village_defense_bonus);
        p *= (1.0 + bonus);
    }
    return p;
}

CombatOutcome OfflineCombatResolver::resolve(
    Squad& attacker,
    Squad& defender,
    const SmartTerrain* site,
    std::vector<NpcRecord>& npcs,
    const SimConfig& cfg,
    DeterministicRng& rng,
    uint64_t current_tick
) {
    CombatOutcome out;
    if (!has_living_combatants(attacker, npcs) || !has_living_combatants(defender, npcs)) {
        return out;
    }

    out.occurred = true;
    const bool settled_site = (site != nullptr && is_settled_terrain_type(site->type));
    const uint32_t start_att_troops = attacker.generic_troop_count;
    const uint32_t start_def_troops = defender.generic_troop_count;

    // Ensure generic_max_hp initialized
    if (attacker.generic_troop_count > 0 && attacker.generic_max_hp <= 0.0) {
        attacker.generic_max_hp = static_cast<double>(attacker.generic_troop_count) * troop_unit_hp(attacker.generic_troop_tier, attacker.generic_troop_level, attacker.is_dragon());
        attacker.generic_hp = attacker.generic_max_hp;
    }
    if (defender.generic_troop_count > 0 && defender.generic_max_hp <= 0.0) {
        defender.generic_max_hp = static_cast<double>(defender.generic_troop_count) * troop_unit_hp(defender.generic_troop_tier, defender.generic_troop_level, defender.is_dragon());
        defender.generic_hp = defender.generic_max_hp;
    }

    const double def_fort_mult = 1.0 + (site ? site->defense_bonus : 0.0);

    auto compute_side_damage = [&](const Squad& side, double mult) -> double {
        double dmg = 0.0;
        for (uint32_t uid : side.member_npc_uids) {
            if (const auto* n = get_npc(npcs, uid); n && n->alive && n->hp > 0.0) {
                double arch = 1.0;
                if (n->archetype == CombatArchetype::Mage) arch = 1.25;
                else if (n->archetype == CombatArchetype::Archer) arch = 1.15;
                else if (n->archetype == CombatArchetype::Warrior) arch = 1.15;
                else if (n->archetype == CombatArchetype::Civilian) arch = settled_site ? 0.30 : 0.55;
                dmg += (cfg.base_hit_damage + static_cast<double>(n->level) * cfg.damage_per_level + static_cast<double>(n->gear_tier) * 3.0) * arch;
            }
        }
        if (side.generic_troop_count > 0 && side.generic_hp > 0.0) {
            double unit_dmg = cfg.base_hit_damage + static_cast<double>(side.generic_troop_level) * cfg.damage_per_level + static_cast<double>(side.generic_troop_tier) * 2.5;
            if (side.is_dragon()) unit_dmg *= cfg.dragon_aoe_multiplier * 2.8;
            dmg += static_cast<double>(side.generic_troop_count) * unit_dmg;
        }
        return dmg * mult * rng.range_double(0.84, 1.16);
    };

    auto apply_damage = [&](Squad& target, const Squad& source, double total_dmg, bool is_defender, bool allow_civilians) {
        if (total_dmg <= 0.0) return;
        if (is_defender) {
            total_dmg /= def_fort_mult;
        }

        // Collect active targets
        std::vector<uint32_t> active_named;
        for (uint32_t uid : target.member_npc_uids) {
            if (const auto* n = get_npc(npcs, uid); n && n->alive && n->hp > 0.0) {
                if (is_defender && settled_site && !allow_civilians && is_civilian_role(n->role)) {
                    continue;  // Civilians shelter indoors while defenders hold
                }
                active_named.push_back(uid);
            }
        }

        // Generic troops absorb proportional share first
        double gen_share = 0.0;
        if (target.generic_troop_count > 0 && target.generic_hp > 0.0) {
            double total_units = static_cast<double>(target.generic_troop_count) + static_cast<double>(active_named.size()) * 1.15;
            gen_share = total_units > 0.0 ? (static_cast<double>(target.generic_troop_count) / total_units) : 1.0;
        }

        const double dmg_to_gen = total_dmg * gen_share;
        double dmg_to_named = total_dmg - dmg_to_gen;

        if (target.generic_troop_count > 0 && dmg_to_gen > 0.0) {
            double mit = 1.0 - std::min(0.45, static_cast<double>(target.generic_troop_tier) * cfg.armor_mitigation_per_tier);
            target.generic_hp = std::max(0.0, target.generic_hp - dmg_to_gen * mit);
            double per_troop_hp = troop_unit_hp(target.generic_troop_tier, target.generic_troop_level, target.is_dragon());
            uint32_t remaining = target.generic_hp <= 0.5 ? 0U : static_cast<uint32_t>(std::ceil(target.generic_hp / per_troop_hp));
            target.generic_troop_count = std::min(target.generic_troop_count, remaining);
        }

        if (!active_named.empty() && dmg_to_named > 0.0) {
            const size_t hit_targets = std::min<size_t>(active_named.size(), source.is_dragon() ? 4 : 2);
            const double per_hit = dmg_to_named / static_cast<double>(hit_targets);
            for (size_t i = 0; i < hit_targets; ++i) {
                uint32_t victim_uid = rng.pick(active_named);
                NpcRecord* v = get_npc_mut(npcs, victim_uid);
                if (!v || !v->alive || v->hp <= 0.0) continue;
                double mit = 1.0 - std::min(0.50, static_cast<double>(v->gear_tier) * cfg.armor_mitigation_per_tier);
                v->hp -= per_hit * mit;
            }
        }
    };

    // Round 0: Opening ranged / dragon breath / magic volley
    const double att_open = compute_side_damage(attacker, cfg.ranged_opening_multiplier);
    const double def_open = compute_side_damage(defender, cfg.ranged_opening_multiplier);
    apply_damage(defender, attacker, att_open, true, false);
    apply_damage(attacker, defender, def_open, false, true);

    uint32_t winner_side = 0;  // 0 = draw/timeout, 1 = attacker, 2 = defender
    bool routed = false;

    for (uint32_t round = 1; round <= cfg.max_rounds; ++round) {
        out.rounds_fought = round;
        const bool att_alive = has_living_combatants(attacker, npcs);
        const bool def_alive = has_living_combatants(defender, npcs);
        if (!att_alive || !def_alive) {
            winner_side = att_alive ? 1U : 2U;
            break;
        }

        const double d_att = compute_side_damage(attacker, 0.38);
        const double d_def = compute_side_damage(defender, 0.38);
        apply_damage(defender, attacker, d_att, true, false);
        apply_damage(attacker, defender, d_def, false, true);

        // Morale checks
        double att_ratio = compute_total_hp(attacker, npcs, false) / compute_max_hp(attacker, npcs, false);
        double def_ratio = compute_total_hp(defender, npcs, settled_site) / compute_max_hp(defender, npcs, settled_site);
        double att_thresh = attacker.is_dragon() ? 0.16 : std::lerp(cfg.coward_retreat_hp_ratio, cfg.brave_retreat_hp_ratio, squad_avg_bravery(attacker, npcs));
        double def_thresh = defender.is_dragon() ? 0.16 : std::lerp(cfg.coward_retreat_hp_ratio, cfg.brave_retreat_hp_ratio, squad_avg_bravery(defender, npcs));

        if (attacker.type == SquadType::Carriage) att_thresh = std::max(att_thresh, 0.60);
        if (defender.type == SquadType::Carriage) def_thresh = std::max(def_thresh, 0.60);
        if (defender.type == SquadType::Garrison) {
            def_thresh *= 0.65;  // Garrisons hold ground longer
        }

        bool att_breaks = att_ratio < att_thresh && rng.chance(attacker.type == SquadType::Carriage ? 0.85 : 0.65);
        bool def_breaks = def_ratio < def_thresh && rng.chance(defender.type == SquadType::Carriage ? 0.85 : 0.65);

        if (att_breaks && !def_breaks) {
            winner_side = 2U;
            routed = true;
            break;
        }
        if (def_breaks && !att_breaks) {
            winner_side = 1U;
            routed = true;
            break;
        }
        if (att_breaks && def_breaks) {
            winner_side = (att_ratio >= def_ratio) ? 1U : 2U;
            routed = true;
            break;
        }
    }

    if (winner_side == 0) {
        double att_ratio = compute_total_hp(attacker, npcs, false) / compute_max_hp(attacker, npcs, false);
        double def_ratio = compute_total_hp(defender, npcs, settled_site) / compute_max_hp(defender, npcs, settled_site);
        winner_side = (att_ratio >= def_ratio) ? 1U : 2U;
        routed = true;
    }

    Squad& winners = (winner_side == 1U) ? attacker : defender;
    Squad& losers = (winner_side == 1U) ? defender : attacker;
    out.winner_squad_id = winners.id;
    out.loser_squad_id = losers.id;
    out.loser_routed = routed;

    // If attackers routed a settled town's defenders, sheltered civilians face minor raid leakage
    if (winner_side == 1U && settled_site && (attacker.type == SquadType::Dragon || attacker.type == SquadType::BanditRaiders || attacker.type == SquadType::ForswornWarband || attacker.type == SquadType::VampireCoven)) {
        for (uint32_t uid : losers.member_npc_uids) {
            NpcRecord* n = get_npc_mut(npcs, uid);
            if (n && n->alive && is_civilian_role(n->role) && rng.chance(cfg.civilian_shelter_leak_chance)) {
                n->hp -= rng.range_double(35.0, 95.0);
            }
        }
    }

    // Compute average loser level before removing casualties for combat XP scaling
    uint32_t loser_lvl_sum = losers.generic_troop_count * losers.generic_troop_level;
    uint32_t loser_cnt = losers.generic_troop_count;
    for (uint32_t uid : losers.member_npc_uids) {
        if (const auto* n = get_npc(npcs, uid); n && n->alive) {
            loser_lvl_sum += n->level;
            ++loser_cnt;
        }
    }
    const uint32_t loser_avg_level = loser_cnt > 0 ? (loser_lvl_sum / loser_cnt) : 6U;

    // Pursuit & lethality resolution on downed/fleeing named NPCs (ZERO Essential protection!)
    uint8_t highest_loser_gear = 1;
    std::vector<uint32_t> surviving_losers;
    for (uint32_t uid : losers.member_npc_uids) {
        NpcRecord* v = get_npc_mut(npcs, uid);
        if (!v || !v->alive) continue;
        highest_loser_gear = std::max(highest_loser_gear, v->gear_tier);

        bool downed = (v->hp <= 0.0);
        if (!downed && routed && rng.chance(cfg.pursuit_casualty_chance * 0.45)) {
            v->hp -= rng.range_double(25.0, 65.0);
            downed = (v->hp <= 0.0);
        }

        if (downed) {
            double lethal_p = cfg.named_lethality_chance;
            if (winners.is_dragon()) lethal_p += 0.28;
            if (!routed) lethal_p += 0.18;  // Total wipeout is deadlier
            if (rng.chance(lethal_p)) {
                uint32_t k_uid = pick_killer_uid(winners, npcs, rng);
                std::string k_desc = build_killer_desc(winners, k_uid, npcs);
                v->alive = false;
                v->hp = 0.0;
                v->death_info = DeathInfo{true, current_tick, k_uid, k_desc, site ? site->index : losers.current_terrain_idx};
                if (auto* k = get_npc_mut(npcs, k_uid)) {
                    ++k->kills;
                    k->fame += 15;
                }
                int32_t stolen = std::max(0, v->gold / 2);
                v->gold -= stolen;
                out.looted_gold += stolen;
                out.named_deaths.push_back(CombatDeathLog{v->uid, k_uid, k_desc});

                // Friends / family / squadmates of slain victim gain BloodFeud vs named killer
                if (k_uid != 0) {
                    for (const auto& rel : v->relationships) {
                        if (rel.kind == RelationshipKind::Family || rel.kind == RelationshipKind::Friend) {
                            if (const auto* av = get_npc(npcs, rel.target_uid); av && av->alive && !is_civilian_role(av->role)) {
                                out.new_blood_feuds.emplace_back(av->uid, k_uid);
                            }
                        }
                    }
                }
                continue;
            } else {
                // Survived downed with scars & robbed
                v->hp = std::max(10.0, v->max_hp * 0.15);
                int32_t robbed = std::max(0, v->gold / 3);
                v->gold -= robbed;
                out.looted_gold += robbed;
                v->record_life_event(current_tick, std::format("Едва выжил(а) в бою против «{}»", winners.name_ru));
            }
        }
        v->gain_xp(10U, cfg.max_npc_level, current_tick);
        surviving_losers.push_back(uid);
    }
    losers.member_npc_uids = std::move(surviving_losers);

    // If a Carriage lost an ambush, passengers face robbery & stray arrow danger
    if (losers.type == SquadType::Carriage && !losers.passenger_npc_uids.empty()) {
        std::vector<uint32_t> surviving_pax;
        for (uint32_t puid : losers.passenger_npc_uids) {
            NpcRecord* pax = get_npc_mut(npcs, puid);
            if (!pax || !pax->alive) continue;
            if (rng.chance(cfg.pursuit_casualty_chance * 0.30)) {
                int32_t robbed = std::max(0, pax->gold / 3);
                pax->gold -= robbed;
                out.looted_gold += robbed;
                if (rng.chance(0.28)) {
                    uint32_t k_uid = pick_killer_uid(winners, npcs, rng);
                    std::string k_desc = build_killer_desc(winners, k_uid, npcs);
                    pax->alive = false;
                    pax->hp = 0.0;
                    pax->death_info = DeathInfo{true, current_tick, k_uid, k_desc, site ? site->index : losers.current_terrain_idx};
                    out.named_deaths.push_back(CombatDeathLog{pax->uid, k_uid, k_desc});
                    continue;
                }
                pax->record_life_event(current_tick, std::format("Попал(а) в засаду в повозке и был(а) ограблен(а) отрядом «{}»", winners.name_ru));
            }
            surviving_pax.push_back(puid);
        }
        losers.passenger_npc_uids = std::move(surviving_pax);
    }

    // Also resolve downed named NPCs on the winning side (Pyrrhic victories happen!)
    std::vector<uint32_t> surviving_winners;
    for (uint32_t uid : winners.member_npc_uids) {
        NpcRecord* v = get_npc_mut(npcs, uid);
        if (!v || !v->alive) continue;
        if (v->hp <= 0.0) {
            if (rng.chance(cfg.named_lethality_chance * 0.75)) {
                uint32_t k_uid = pick_killer_uid(losers, npcs, rng);
                std::string k_desc = build_killer_desc(losers, k_uid, npcs);
                v->alive = false;
                v->hp = 0.0;
                v->death_info = DeathInfo{true, current_tick, k_uid, k_desc, site ? site->index : winners.current_terrain_idx};
                out.named_deaths.push_back(CombatDeathLog{v->uid, k_uid, k_desc});
                continue;
            } else {
                v->hp = std::max(12.0, v->max_hp * 0.20);
            }
        }
        surviving_winners.push_back(uid);
    }
    winners.member_npc_uids = std::move(surviving_winners);

    // Compute troop losses before looting
    out.attacker_troop_losses = start_att_troops > attacker.generic_troop_count ? (start_att_troops - attacker.generic_troop_count) : 0;
    out.defender_troop_losses = start_def_troops > defender.generic_troop_count ? (start_def_troops - defender.generic_troop_count) : 0;
    out.loser_wiped = !has_living_combatants(losers, npcs);

    // Loot generic gold & goods from losers
    int32_t loser_carry_gold = losers.loot_gold / 2;
    int32_t loser_carry_goods = losers.loot_goods / 2;
    losers.loot_gold -= loser_carry_gold;
    losers.loot_goods -= loser_carry_goods;
    out.looted_gold += loser_carry_gold + static_cast<int32_t>(out.attacker_troop_losses + out.defender_troop_losses) * 2;
    out.looted_goods += loser_carry_goods;
    winners.loot_goods += out.looted_goods;

    // Count living named winners to avoid double-counting loot between squad purse and personal wallets
    std::vector<NpcRecord*> living_winners;
    living_winners.reserve(winners.member_npc_uids.size());
    for (uint32_t uid : winners.member_npc_uids) {
        NpcRecord* w = get_npc_mut(npcs, uid);
        if (w && w->alive) living_winners.push_back(w);
    }

    // Distribute winner gold, fame, honest combat XP & gear upgrades
    if (!living_winners.empty()) {
        const int32_t count = static_cast<int32_t>(living_winners.size());
        const int32_t share = out.looted_gold / count;
        const int32_t remainder = out.looted_gold - share * count;
        winners.loot_gold += remainder;

        const uint32_t combat_xp = cfg.xp_per_combat_base + loser_avg_level * cfg.xp_per_enemy_level + (losers.is_dragon() ? 280U : 0U);
        for (NpcRecord* w : living_winners) {
            w->gold += share;
            w->fame += 6;
            if (w->gear_tier < highest_loser_gear && rng.chance(0.50)) {
                w->gear_tier = highest_loser_gear;
                w->record_life_event(current_tick, std::format("Добыл(а) трофейное снаряжение {}-го ранга", highest_loser_gear));
            }
            w->gain_xp(combat_xp, cfg.max_npc_level, current_tick);
        }
    } else {
        winners.loot_gold += out.looted_gold;
    }

    // Apply BloodFeud edges
    for (const auto& [av_uid, k_uid] : out.new_blood_feuds) {
        if (auto* av = get_npc_mut(npcs, av_uid)) {
            av->add_or_update_relationship(k_uid, RelationshipKind::BloodFeud, 100);
            if (const auto* k = get_npc(npcs, k_uid)) {
                av->record_life_event(current_tick, std::format("Поклялся(лась) в кровной мести убийце по имени {}", k->name_ru));
            }
        }
    }

    return out;
}

}  // namespace skylive
