use crate::types::{CandidateMatch, EntityKind, EntityRecord};
use crate::world_index::{normalize_lookup, WorldIndex};

#[derive(Debug, Default)]
pub struct CandidateQuery {
    pub query_name: String,
    pub target_kind: Option<EntityKind>,
    pub expected_role: Option<String>,
    pub expected_hold_terrain: Option<String>,
    pub expected_faction: Option<String>,
    pub require_alive: bool,
    pub dead_or_replaced_id: Option<String>,
}

/// Score candidates with plan formula:
/// `0.40 * role_match + 0.30 * location_hold_match + 0.15 * faction_match + 0.10 * alive_match + 0.05 * jaro_winkler`
pub fn rank_candidates(index: &WorldIndex, q: &CandidateQuery, limit: usize) -> Vec<CandidateMatch> {
    let mut results: Vec<CandidateMatch> = Vec::new();
    let q_norm = normalize_lookup(&q.query_name);

    // Direct replacement boost from `stock_to_replacement`
    let direct_rep = q
        .dead_or_replaced_id
        .as_deref()
        .and_then(|id| index.stock_to_replacement.get(id))
        .map(|s| s.as_str());

    for ent in index.entities.values() {
        if let Some(tk) = q.target_kind {
            if ent.kind != tk {
                continue;
            }
        }
        if q.require_alive && ent.alive == Some(false) {
            continue;
        }
        if q.require_alive && index.stock_to_replacement.contains_key(&ent.canonical_id) {
            continue;
        }
        if !ent.is_unique && matches!(ent.kind, EntityKind::Npc | EntityKind::Item) {
            continue;
        }

        let is_direct_rep = direct_rep == Some(ent.canonical_id.as_str());

        let role_match = match (&q.expected_role, &ent.role) {
            (Some(er), Some(ar)) if er.eq_ignore_ascii_case(ar) => 1.0,
            (Some(er), Some(ar))
                if (er == "jarl_ruler" || er == "steward")
                    && (ar == "jarl_ruler" || ar == "steward") =>
            {
                0.5
            }
            (None, _) => 0.5,
            _ => 0.0,
        };

        let loc_match = match &q.expected_hold_terrain {
            Some(ht) if ent.home_terrain_id.as_deref() == Some(ht.as_str()) => 1.0,
            Some(ht)
                if ent.home_terrain_ru
                    .as_deref()
                    .map(|r| normalize_lookup(r).contains(&normalize_lookup(ht)))
                    .unwrap_or(false) =>
            {
                0.8
            }
            None => 0.3,
            _ => 0.0,
        };

        let fact_match = match (&q.expected_faction, &ent.faction_id) {
            (Some(ef), Some(af)) if ef.eq_ignore_ascii_case(af) => 1.0,
            (None, _) => 0.3,
            _ => 0.0,
        };

        let alive_match = if ent.alive == Some(true)
            && !index.stock_to_replacement.contains_key(&ent.canonical_id)
        {
            1.0
        } else {
            0.0
        };

        let jw = if q_norm.is_empty() {
            0.5
        } else {
            best_name_similarity(&q_norm, ent)
        };

        let mut score = 0.40 * role_match
            + 0.30 * loc_match
            + 0.15 * fact_match
            + 0.10 * alive_match
            + 0.05 * jw;

        if is_direct_rep {
            score += 0.35;
        }

        // Discard completely irrelevant candidates when filtering by hold/role/name
        if score < 0.25 {
            continue;
        }

        let mut reasons = Vec::new();
        if is_direct_rep {
            reasons.push("официальный преемник в 4Э 211".to_string());
        }
        if role_match >= 1.0 {
            if let Some(r) = &ent.role {
                reasons.push(format!("роль: {r}"));
            }
        }
        if loc_match >= 1.0 {
            if let Some(loc) = ent.home_terrain_ru.as_deref().or(ent.home_terrain_id.as_deref()) {
                reasons.push(format!("владение: {loc}"));
            }
        }
        if alive_match >= 1.0 {
            reasons.push("жив(а)".to_string());
        }

        results.push(CandidateMatch {
            canonical_id: ent.canonical_id.clone(),
            display_name: ent.display_name().to_string(),
            role: ent.role.clone(),
            home_terrain: ent.home_terrain_ru.clone().or_else(|| ent.home_terrain_id.clone()),
            alive: ent.alive,
            score,
            reason: if reasons.is_empty() {
                "совпадение по имени/контексту".to_string()
            } else {
                reasons.join(", ")
            },
        });
    }

    results.sort_by(|a, b| {
        b.score
            .partial_cmp(&a.score)
            .unwrap_or(std::cmp::Ordering::Equal)
            .then_with(|| a.canonical_id.cmp(&b.canonical_id))
    });
    results.truncate(limit);
    results
}

fn best_name_similarity(q_norm: &str, ent: &EntityRecord) -> f64 {
    let mut best = 0.0f64;
    for raw in [&ent.name_ru, &ent.name_en, &ent.editor_id]
        .into_iter()
        .chain(ent.aliases.iter())
    {
        let n = normalize_lookup(raw);
        if n.is_empty() {
            continue;
        }
        if n == q_norm {
            return 1.0;
        }
        if n.contains(q_norm) || q_norm.contains(&n) {
            best = best.max(0.88);
        } else {
            best = best.max(strsim::jaro_winkler(q_norm, &n));
        }
    }
    best
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::path::Path;

    #[test]
    fn dead_or_replaced_whiterun_jarl_ranks_knud_first() {
        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let idx = WorldIndex::load_or_build(&data_dir, false).unwrap();

        let cands = rank_candidates(
            &idx,
            &CandidateQuery {
                query_name: "Балгруф Старший".to_string(),
                target_kind: Some(EntityKind::Npc),
                expected_role: Some("jarl_ruler".to_string()),
                expected_hold_terrain: Some("WhiterunLocation".to_string()),
                expected_faction: Some("Hold_Whiterun".to_string()),
                require_alive: true,
                dead_or_replaced_id: Some("npc:skyrim.esm:0x013BBD".to_string()),
            },
            5,
        );
        assert!(!cands.is_empty(), "expected candidates");
        assert_eq!(
            cands[0].canonical_id, "npc:skylivesandbox.esp:0x00114D",
            "expected Knud Pine-Forest #1 candidate, got {:?}",
            cands
        );
    }
}
