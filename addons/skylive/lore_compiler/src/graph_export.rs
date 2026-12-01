use crate::morphology_ru::{inflect_entity_name, role_label_ru, GramCase};
use crate::syntax::parse_card_file;
use crate::types::{EntityKind, EntityRecord};
use crate::validator::{discover_lore_files, LayerSelect};
use crate::world_index::WorldIndex;
use anyhow::{bail, Result};
use serde_json::{json, Map, Value};
use std::collections::{BTreeMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Default, Clone)]
pub struct GraphExportReport {
    pub npcs: usize,
    pub locs: usize,
    pub factions: usize,
    pub quests: usize,
    pub items: usize,
    pub dynamic: usize,
    pub edges_checked: usize,
    pub dangling_edges: usize,
    pub missing_referenced_ids: Vec<String>,
    pub world_dir: PathBuf,
}

pub fn world_dir(game_data: &Path) -> PathBuf {
    game_data.join("SKSE/Plugins/SkyLive/world")
}

pub fn all_shards_exist(game_data: &Path) -> bool {
    let dir = world_dir(game_data);
    ["npcs.json", "locs.json", "factions.json", "quests.json", "items.json", "dynamic.json"]
        .iter()
        .all(|f| dir.join(f).is_file())
}

pub fn collect_referenced_ids_from_workspace(game_data: &Path) -> HashSet<String> {
    let mut ids = HashSet::new();
    for (path, layer, rel) in discover_lore_files(game_data, LayerSelect::All) {
        if let Ok(card) = parse_card_file(&path, &layer, &rel) {
            if let Some(oid) = card.header.owner_id {
                ids.insert(oid);
            }
            for call in card.obj_calls {
                if let Some(tid) = call.target_id {
                    ids.insert(tid);
                }
            }
        }
    }
    ids
}

pub fn export_world_graph(
    game_data: &Path,
    index: &WorldIndex,
    referenced_ids: Option<&HashSet<String>>,
) -> Result<GraphExportReport> {
    let out_dir = world_dir(game_data);
    fs::create_dir_all(&out_dir)?;

    let auto_refs;
    let refs = match referenced_ids {
        Some(r) => r,
        None => {
            auto_refs = collect_referenced_ids_from_workspace(game_data);
            &auto_refs
        }
    };

    // 1. Decide base candidate sets per shard
    let mut npc_ids: HashSet<String> = HashSet::new();
    let mut loc_ids: HashSet<String> = HashSet::new();
    let mut fact_ids: HashSet<String> = HashSet::new();
    let mut quest_ids: HashSet<String> = HashSet::new();
    let mut item_ids: HashSet<String> = HashSet::new();
    let mut generic_ids: HashSet<String> = HashSet::new();

    for (id, ent) in &index.entities {
        let is_ref = refs.contains(id);
        match ent.kind {
            EntityKind::Npc => {
                if ent.is_unique
                    || is_ref
                    || index.stock_to_replacement.contains_key(id)
                    || index.replacement_to_stock.contains_key(id)
                {
                    npc_ids.insert(id.clone());
                }
            }
            EntityKind::Virtual => {
                npc_ids.insert(id.clone());
            }
            EntityKind::Generic => {
                npc_ids.insert(id.clone());
            }
            EntityKind::Loc => {
                if ent.is_unique || index.loc_to_terrain.contains_key(id) || is_ref {
                    loc_ids.insert(id.clone());
                }
            }
            EntityKind::Fact => {
                if ent.is_unique
                    || id.starts_with("fact:skylive:")
                    || !ent.name_ru.is_empty()
                    || is_ref
                {
                    fact_ids.insert(id.clone());
                }
            }
            EntityKind::Quest => {
                if ent.is_unique || is_ref {
                    quest_ids.insert(id.clone());
                }
            }
            EntityKind::Item => {
                if ent.is_unique || is_ref {
                    item_ids.insert(id.clone());
                }
            }
            EntityKind::DynQuest | EntityKind::DynItem => {}
        }
    }

    // Add all referenced IDs (including edges from hold courts, relationships, dynamic registry)
    for rid in refs {
        if rid.starts_with("generic:") && !index.entities.contains_key(rid) {
            generic_ids.insert(rid.clone());
        } else if let Some(ent) = index.entities.get(rid) {
            match ent.kind {
                EntityKind::Npc | EntityKind::Virtual | EntityKind::Generic => {
                    npc_ids.insert(rid.clone());
                }
                EntityKind::Loc => {
                    loc_ids.insert(rid.clone());
                }
                EntityKind::Fact => {
                    fact_ids.insert(rid.clone());
                }
                EntityKind::Quest => {
                    quest_ids.insert(rid.clone());
                }
                EntityKind::Item => {
                    item_ids.insert(rid.clone());
                }
                EntityKind::DynQuest | EntityKind::DynItem => {}
            }
        }
    }

    // Ensure closure for NPC location_id, current_location_id, faction_id, replaced_by_id, relationships
    let initial_npcs: Vec<String> = npc_ids.iter().cloned().collect();
    for nid in initial_npcs {
        let Some(ent) = index.entities.get(&nid) else {
            continue;
        };
        if let Some(lid) = resolve_loc_id(ent.home_terrain_id.as_deref(), index) {
            if index.entities.contains_key(&lid) {
                loc_ids.insert(lid);
            }
        }
        if let Some(lid) = resolve_loc_id(ent.current_terrain_id.as_deref(), index) {
            if index.entities.contains_key(&lid) {
                loc_ids.insert(lid);
            }
        }
        if let Some(fid) = resolve_fact_id(ent.faction_id.as_deref(), index) {
            if index.entities.contains_key(&fid) {
                fact_ids.insert(fid);
            }
        }
        if let Some(rep_id) = index.stock_to_replacement.get(&nid) {
            if index.entities.contains_key(rep_id) {
                npc_ids.insert(rep_id.clone());
            }
        }
        for rel in &ent.relationships {
            if let Some(ref tid) = rel.target_id {
                if index.entities.contains_key(tid) {
                    npc_ids.insert(tid.clone());
                }
            }
        }
    }

    // Closure for dynamic registry targets & items
    for q in index.dyn_registry.quests.values() {
        for npc_opt in [&q.giver_npc, &q.target_npc] {
            if let Some(nid) = npc_opt {
                if index.entities.contains_key(nid) {
                    npc_ids.insert(nid.clone());
                }
            }
        }
        for loc_opt in [&q.target_loc, &q.issuer_loc] {
            if let Some(lid) = loc_opt {
                if index.entities.contains_key(lid) {
                    loc_ids.insert(lid.clone());
                }
            }
        }
        for iid in &q.reward_items {
            if index.entities.contains_key(iid) {
                item_ids.insert(iid.clone());
            }
        }
    }
    for it in index.dyn_registry.items.values() {
        if let Some(ref pid) = it.prototype_item_id {
            if index.entities.contains_key(pid) {
                item_ids.insert(pid.clone());
            }
        }
        if let Some(ref oid) = it.owner_npc_id {
            if index.entities.contains_key(oid) {
                npc_ids.insert(oid.clone());
            }
        }
        if let Some(ref lid) = it.location_id {
            if index.entities.contains_key(lid) {
                loc_ids.insert(lid.clone());
            }
        }
    }

    // 2. Serialize shards deterministically in sorted BTreeMaps
    let mut locs_map: BTreeMap<String, Value> = BTreeMap::new();
    for id in &loc_ids {
        if let Some(ent) = index.entities.get(id) {
            let hold_fid = resolve_fact_id(ent.faction_id.as_deref(), index)
                .filter(|f| fact_ids.contains(f) || index.entities.contains_key(f));
            if let Some(ref hf) = hold_fid {
                fact_ids.insert(hf.clone());
            }
            locs_map.insert(id.clone(), build_loc_json(ent, hold_fid));
        }
    }

    let mut factions_map: BTreeMap<String, Value> = BTreeMap::new();
    for id in &fact_ids {
        if let Some(ent) = index.entities.get(id) {
            let cap_loc = resolve_loc_id(ent.home_terrain_id.as_deref(), index)
                .filter(|l| locs_map.contains_key(l));
            factions_map.insert(id.clone(), build_faction_json(ent, cap_loc));
        }
    }

    let mut npcs_map: BTreeMap<String, Value> = BTreeMap::new();
    for id in &npc_ids {
        if let Some(ent) = index.entities.get(id) {
            npcs_map.insert(
                id.clone(),
                build_npc_json(ent, index, &npc_ids, &locs_map, &factions_map),
            );
        }
    }
    for gid in &generic_ids {
        let label = gid.trim_start_matches("generic:").replace('_', " ");
        npcs_map.insert(
            gid.clone(),
            json!({
                "id": gid,
                "name": label,
                "name_en": label,
                "status": "active",
                "cases": {
                    "nom": label, "gen": label, "dat": label,
                    "acc": label, "ins": label, "pre": label
                },
                "cases_en": { "nom": label, "poss": label }
            }),
        );
    }

    let mut quests_map: BTreeMap<String, Value> = BTreeMap::new();
    for id in &quest_ids {
        if let Some(ent) = index.entities.get(id) {
            quests_map.insert(id.clone(), build_quest_json(ent));
        }
    }

    let mut items_map: BTreeMap<String, Value> = BTreeMap::new();
    for id in &item_ids {
        if let Some(ent) = index.entities.get(id) {
            items_map.insert(id.clone(), build_item_json(ent));
        }
    }

    let dynamic_map = build_dynamic_map(index, &npcs_map, &locs_map, &items_map);

    // 3. Strict integrity verification: 0 dangling edges and 0 missing card-referenced IDs!
    let mut edges_checked = 0usize;
    let mut dangling: Vec<String> = Vec::new();

    for (nid, v) in &npcs_map {
        if let Some(lid) = v.get("location_id").and_then(|x| x.as_str()) {
            edges_checked += 1;
            if !locs_map.contains_key(lid) && !dynamic_map.contains_key(lid) {
                dangling.push(format!("{nid}.location_id -> {lid}"));
            }
        }
        if let Some(clid) = v.get("current_location_id").and_then(|x| x.as_str()) {
            edges_checked += 1;
            if !locs_map.contains_key(clid) && !dynamic_map.contains_key(clid) {
                dangling.push(format!("{nid}.current_location_id -> {clid}"));
            }
        }
        if let Some(fid) = v.get("faction_id").and_then(|x| x.as_str()) {
            edges_checked += 1;
            if !factions_map.contains_key(fid) && !dynamic_map.contains_key(fid) {
                dangling.push(format!("{nid}.faction_id -> {fid}"));
            }
        }
        if let Some(rid) = v.get("replaced_by_id").and_then(|x| x.as_str()) {
            edges_checked += 1;
            if !npcs_map.contains_key(rid) && !dynamic_map.contains_key(rid) {
                dangling.push(format!("{nid}.replaced_by_id -> {rid}"));
            }
        }
        if let Some(rarr) = v.get("relationships").and_then(|x| x.as_array()) {
            for r in rarr {
                if let Some(tid) = r.get("target_id").and_then(|x| x.as_str()) {
                    edges_checked += 1;
                    if !npcs_map.contains_key(tid) && !dynamic_map.contains_key(tid) {
                        dangling.push(format!("{nid}.relationships -> {tid}"));
                    }
                }
            }
        }
    }

    for (did, v) in &dynamic_map {
        for fk in ["giver_id", "target_npc_id", "owner_npc_id"] {
            if let Some(tid) = v.get(fk).and_then(|x| x.as_str()) {
                edges_checked += 1;
                if !npcs_map.contains_key(tid) && !dynamic_map.contains_key(tid) {
                    dangling.push(format!("{did}.{fk} -> {tid}"));
                }
            }
        }
        for fk in ["target_loc_id", "issuer_loc_id", "location_id"] {
            if let Some(lid) = v.get(fk).and_then(|x| x.as_str()) {
                edges_checked += 1;
                if !locs_map.contains_key(lid) && !dynamic_map.contains_key(lid) {
                    dangling.push(format!("{did}.{fk} -> {lid}"));
                }
            }
        }
    }

    let mut missing_referenced_ids = Vec::new();
    for rid in refs {
        let present = dynamic_map.contains_key(rid)
            || npcs_map.contains_key(rid)
            || locs_map.contains_key(rid)
            || factions_map.contains_key(rid)
            || quests_map.contains_key(rid)
            || items_map.contains_key(rid);
        if !present {
            missing_referenced_ids.push(rid.clone());
        }
    }

    if !dangling.is_empty() || !missing_referenced_ids.is_empty() {
        bail!(
            "World object graph integrity failure: {} dangling edges ({:?}), {} missing referenced IDs ({:?})",
            dangling.len(),
            dangling.iter().take(10).collect::<Vec<_>>(),
            missing_referenced_ids.len(),
            missing_referenced_ids.iter().take(10).collect::<Vec<_>>()
        );
    }

    // 4. Write shards atomically
    write_map_atomic(&out_dir.join("npcs.json"), &npcs_map)?;
    write_map_atomic(&out_dir.join("locs.json"), &locs_map)?;
    write_map_atomic(&out_dir.join("factions.json"), &factions_map)?;
    write_map_atomic(&out_dir.join("quests.json"), &quests_map)?;
    write_map_atomic(&out_dir.join("items.json"), &items_map)?;
    write_map_atomic(&out_dir.join("dynamic.json"), &dynamic_map)?;

    let rep = GraphExportReport {
        npcs: npcs_map.len(),
        locs: locs_map.len(),
        factions: factions_map.len(),
        quests: quests_map.len(),
        items: items_map.len(),
        dynamic: dynamic_map.len(),
        edges_checked,
        dangling_edges: 0,
        missing_referenced_ids: Vec::new(),
        world_dir: out_dir.clone(),
    };

    let ts = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    let manifest = json!({
        "version": 3,
        "fingerprint": index.fingerprint,
        "updated_at": format!("unix:{ts}"),
        "dangling_edges": 0,
        "edges_checked": edges_checked,
        "counts": {
            "npcs": rep.npcs,
            "locs": rep.locs,
            "factions": rep.factions,
            "quests": rep.quests,
            "items": rep.items,
            "dynamic": rep.dynamic,
        }
    });
    write_value_atomic(&out_dir.join("manifest.json"), &manifest)?;

    Ok(rep)
}

/// Fast update of ONLY `Data/SKSE/Plugins/SkyLive/world/dynamic.json` (used by live sync-dyn / register-dyn / bridge).
pub fn export_dynamic_shard(game_data: &Path, index: &WorldIndex) -> Result<usize> {
    let out_dir = world_dir(game_data);
    fs::create_dir_all(&out_dir)?;
    let empty_map = BTreeMap::new();
    let dyn_map = build_dynamic_map_using_index(index, &empty_map);
    let len = dyn_map.len();
    write_map_atomic(&out_dir.join("dynamic.json"), &dyn_map)?;
    Ok(len)
}

fn build_dynamic_map(
    index: &WorldIndex,
    npcs_map: &BTreeMap<String, Value>,
    locs_map: &BTreeMap<String, Value>,
    items_map: &BTreeMap<String, Value>,
) -> BTreeMap<String, Value> {
    let _ = (locs_map, items_map);
    build_dynamic_map_using_index(index, npcs_map)
}

fn build_dynamic_map_using_index(
    index: &WorldIndex,
    _npcs_map: &BTreeMap<String, Value>,
) -> BTreeMap<String, Value> {
    let mut out = BTreeMap::new();

    for q in index.dyn_registry.quests.values() {
        let giver_id = q
            .giver_npc
            .as_deref()
            .filter(|id| index.entities.contains_key(*id))
            .map(|id| id.to_string());
        let mut target_npc_id = q
            .target_npc
            .as_deref()
            .filter(|id| index.entities.contains_key(*id))
            .map(|id| id.to_string());
        if let Some(ref tid) = target_npc_id {
            if let Some(rep) = index.stock_to_replacement.get(tid) {
                if index.entities.contains_key(rep) {
                    target_npc_id = Some(rep.clone());
                }
            }
        }
        let target_loc_id = q
            .target_loc
            .as_deref()
            .and_then(|l| resolve_loc_id(Some(l), index))
            .filter(|id| index.entities.contains_key(id));
        let issuer_loc_id = q
            .issuer_loc
            .as_deref()
            .and_then(|l| resolve_loc_id(Some(l), index))
            .filter(|id| index.entities.contains_key(id));

        let valid_items: Vec<String> = q
            .reward_items
            .iter()
            .filter(|iid| index.entities.contains_key(*iid))
            .cloned()
            .collect();

        let title = sanitize_attr(&q.title_ru);
        let dummy = make_stub_entity(&q.id, EntityKind::DynQuest, &title);
        let cases = build_cases_ru(&dummy, false);
        let mut obj = Map::new();
        obj.insert("id".into(), json!(q.id));
        obj.insert("name".into(), json!(title));
        obj.insert("quest_type".into(), json!(q.quest_type));
        obj.insert("status".into(), json!(q.status));
        if let Some(g) = giver_id {
            obj.insert("giver_id".into(), json!(g));
        }
        if let Some(t) = target_npc_id {
            obj.insert("target_npc_id".into(), json!(t));
        }
        if let Some(l) = target_loc_id {
            obj.insert("target_loc_id".into(), json!(l));
        }
        if let Some(il) = issuer_loc_id {
            obj.insert("issuer_loc_id".into(), json!(il));
        }
        obj.insert("item_ids".into(), json!(valid_items));
        obj.insert("reward_gold".into(), json!(q.reward_gold));
        obj.insert("cases".into(), cases);
        out.insert(q.id.clone(), Value::Object(obj));
    }

    for it in index.dyn_registry.items.values() {
        let name = sanitize_attr(&it.name_ru);
        let dummy = make_stub_entity(&it.id, EntityKind::DynItem, &name);
        let mut obj = Map::new();
        obj.insert("id".into(), json!(it.id));
        obj.insert("name".into(), json!(name));
        if let Some(ref p) = it.prototype_item_id {
            if index.entities.contains_key(p) {
                obj.insert("prototype_item_id".into(), json!(p));
            }
        }
        if let Some(ref o) = it.owner_npc_id {
            if index.entities.contains_key(o) {
                obj.insert("owner_npc_id".into(), json!(o));
            }
        }
        if let Some(ref l) = it.location_id {
            if let Some(rl) = resolve_loc_id(Some(l), index) {
                if index.entities.contains_key(&rl) {
                    obj.insert("location_id".into(), json!(rl));
                }
            }
        }
        if let Some(ref sq) = it.source_quest_id {
            obj.insert("source_quest_id".into(), json!(sq));
        }
        obj.insert("note".into(), json!(sanitize_attr(&it.note)));
        obj.insert("cases".into(), build_cases_ru(&dummy, false));
        out.insert(it.id.clone(), Value::Object(obj));
    }

    out
}

fn build_npc_json(
    ent: &EntityRecord,
    index: &WorldIndex,
    exported_npcs: &HashSet<String>,
    exported_locs: &BTreeMap<String, Value>,
    exported_facts: &BTreeMap<String, Value>,
) -> Value {
    let mut obj = Map::new();
    let name = sanitize_attr(ent.display_name());
    let name_en = sanitize_attr(if ent.name_en.is_empty() { &name } else { &ent.name_en });
    obj.insert("id".into(), json!(ent.canonical_id));
    obj.insert("name".into(), json!(name));
    obj.insert("name_en".into(), json!(name_en));

    let race_raw = ent.race.as_deref().unwrap_or("");
    if !race_raw.is_empty() {
        obj.insert("race".into(), json!(race_raw));
        obj.insert("race_ru".into(), json!(translate_race_ru(race_raw, ent.gender.as_deref())));
    }
    if let Some(ref g) = ent.gender {
        obj.insert("gender".into(), json!(g));
    }
    if let Some(lvl) = ent.level {
        obj.insert("level".into(), json!(lvl));
    }
    if let Some(gold) = ent.gold {
        obj.insert("gold".into(), json!(gold));
    }
    if let Some(ref role) = ent.role {
        let lbl = sanitize_attr(role_label_ru(role));
        obj.insert("occupation".into(), json!(lbl));
    }

    let loc_id = resolve_loc_id(ent.home_terrain_id.as_deref(), index)
        .filter(|l| exported_locs.contains_key(l));
    if let Some(ref lid) = loc_id {
        obj.insert("location_id".into(), json!(lid));
    }
    let cur_loc_id = resolve_loc_id(ent.current_terrain_id.as_deref(), index)
        .filter(|l| exported_locs.contains_key(l));
    if let Some(ref clid) = cur_loc_id {
        obj.insert("current_location_id".into(), json!(clid));
    }
    if let Some(fid) = resolve_fact_id(ent.faction_id.as_deref(), index)
        .filter(|f| exported_facts.contains_key(f))
    {
        obj.insert("faction_id".into(), json!(fid));
    }

    let is_dead = ent.alive == Some(false);
    let rep_id = index
        .stock_to_replacement
        .get(&ent.canonical_id)
        .filter(|r| exported_npcs.contains(*r))
        .cloned();
    let status = if is_dead {
        "dead"
    } else if rep_id.is_some() {
        "past"
    } else {
        "active"
    };
    obj.insert("status".into(), json!(status));
    if let Some(rid) = rep_id {
        obj.insert("replaced_by_id".into(), json!(rid));
    }

    let mut rels = Vec::new();
    let mut seen_rels = HashSet::new();
    for r in &ent.relationships {
        let Some(ref tid) = r.target_id else {
            continue;
        };
        if !exported_npcs.contains(tid) || !seen_rels.insert(tid.clone()) {
            continue;
        }
        let rel_ru = translate_rel_ru(&r.kind);
        rels.push(json!({
            "target_id": tid,
            "relation": rel_ru,
        }));
    }
    obj.insert("relationships".into(), json!(rels));

    obj.insert("cases".into(), build_cases_ru(ent, false));
    obj.insert("first_cases".into(), build_cases_ru(ent, true));
    obj.insert("cases_en".into(), build_cases_en(ent, false));
    obj.insert("first_cases_en".into(), build_cases_en(ent, true));
    Value::Object(obj)
}

fn build_loc_json(ent: &EntityRecord, hold_fact_id: Option<String>) -> Value {
    let name = sanitize_attr(ent.display_name());
    let name_en = sanitize_attr(if ent.name_en.is_empty() { &name } else { &ent.name_en });
    let mut obj = Map::new();
    obj.insert("id".into(), json!(ent.canonical_id));
    obj.insert("name".into(), json!(name));
    obj.insert("name_en".into(), json!(name_en));
    if let Some(hf) = hold_fact_id {
        obj.insert("hold_id".into(), json!(hf));
    }
    obj.insert("cases".into(), build_cases_ru(ent, false));
    obj.insert("cases_en".into(), build_cases_en(ent, false));
    Value::Object(obj)
}

fn build_faction_json(ent: &EntityRecord, cap_loc_id: Option<String>) -> Value {
    let name = sanitize_attr(ent.display_name());
    let name_en = sanitize_attr(if ent.name_en.is_empty() { &name } else { &ent.name_en });
    let mut obj = Map::new();
    obj.insert("id".into(), json!(ent.canonical_id));
    obj.insert("name".into(), json!(name));
    obj.insert("name_en".into(), json!(name_en));
    if let Some(cl) = cap_loc_id {
        obj.insert("capital_loc_id".into(), json!(cl));
    }
    obj.insert("cases".into(), build_cases_ru(ent, false));
    obj.insert("cases_en".into(), build_cases_en(ent, false));
    Value::Object(obj)
}

fn build_quest_json(ent: &EntityRecord) -> Value {
    let name = sanitize_attr(ent.display_name());
    let name_en = sanitize_attr(if ent.name_en.is_empty() { &name } else { &ent.name_en });
    json!({
        "id": ent.canonical_id,
        "name": name,
        "name_en": name_en,
        "editor_id": ent.editor_id,
        "status": "Open",
        "cases": build_cases_ru(ent, false),
        "cases_en": build_cases_en(ent, false),
    })
}

fn build_item_json(ent: &EntityRecord) -> Value {
    let name = sanitize_attr(ent.display_name());
    let name_en = sanitize_attr(if ent.name_en.is_empty() { &name } else { &ent.name_en });
    json!({
        "id": ent.canonical_id,
        "name": name,
        "name_en": name_en,
        "cases": build_cases_ru(ent, false),
        "cases_en": build_cases_en(ent, false),
    })
}

fn resolve_loc_id(raw: Option<&str>, index: &WorldIndex) -> Option<String> {
    let r = raw?.trim();
    if r.is_empty() {
        return None;
    }
    if r.starts_with("loc:") && index.entities.contains_key(r) {
        return Some(r.to_string());
    }
    if let Some(mapped) = index.terrain_to_loc.get(r) {
        return Some(mapped.clone());
    }
    let with_prefix = format!("loc:{r}");
    if let Some((_, canon)) = crate::types::normalize_canonical_id(&with_prefix) {
        if index.entities.contains_key(&canon) {
            return Some(canon);
        }
    }
    None
}

fn resolve_fact_id(raw: Option<&str>, index: &WorldIndex) -> Option<String> {
    let r = raw?.trim();
    if r.is_empty() {
        return None;
    }
    if r.starts_with("fact:") && index.entities.contains_key(r) {
        return Some(r.to_string());
    }
    if let Some(mapped) = index.terrain_to_loc.get(&format!("FACTION:{r}")) {
        if mapped.starts_with("fact:") && index.entities.contains_key(mapped) {
            return Some(mapped.clone());
        }
    }
    let direct_skylive = format!("fact:skylive:{r}");
    if index.entities.contains_key(&direct_skylive) {
        return Some(direct_skylive);
    }
    if let Some((_, canon)) = crate::types::normalize_canonical_id(&format!("fact:{r}")) {
        if index.entities.contains_key(&canon) {
            return Some(canon);
        }
    }
    None
}

fn build_cases_ru(ent: &EntityRecord, first_only: bool) -> Value {
    json!({
        "nom": sanitize_attr(&inflect_entity_name(ent, "ru", first_only, GramCase::Nom)),
        "gen": sanitize_attr(&inflect_entity_name(ent, "ru", first_only, GramCase::Gen)),
        "dat": sanitize_attr(&inflect_entity_name(ent, "ru", first_only, GramCase::Dat)),
        "acc": sanitize_attr(&inflect_entity_name(ent, "ru", first_only, GramCase::Acc)),
        "ins": sanitize_attr(&inflect_entity_name(ent, "ru", first_only, GramCase::Ins)),
        "pre": sanitize_attr(&inflect_entity_name(ent, "ru", first_only, GramCase::Pre)),
    })
}

fn build_cases_en(ent: &EntityRecord, first_only: bool) -> Value {
    json!({
        "nom": sanitize_attr(&inflect_entity_name(ent, "en", first_only, GramCase::Nom)),
        "poss": sanitize_attr(&inflect_entity_name(ent, "en", first_only, GramCase::Poss)),
    })
}

fn sanitize_attr(s: &str) -> String {
    s.replace('"', "'")
        .replace('\r', " ")
        .replace('\n', " ")
        .trim()
        .to_string()
}

fn make_stub_entity(id: &str, kind: EntityKind, name: &str) -> EntityRecord {
    EntityRecord {
        canonical_id: id.to_string(),
        kind,
        record_type: "STUB".to_string(),
        plugin: "dynamic".to_string(),
        form_id_local: 0,
        achr_ref_ids: Vec::new(),
        editor_id: id.to_string(),
        name_ru: name.to_string(),
        name_en: String::new(),
        aliases: Vec::new(),
        is_unique: true,
        alive: Some(true),
        role: None,
        gender: None,
        race: None,
        level: None,
        gold: None,
        home_terrain_id: None,
        home_terrain_ru: None,
        current_terrain_id: None,
        faction_id: None,
        faction_ids: Vec::new(),
        uid: None,
        is_migrant: false,
        migrant_generation: None,
        death_info: None,
        relationships: Vec::new(),
        prompt_file_hint: None,
    }
}

fn translate_race_ru(race: &str, gender: Option<&str>) -> String {
    let is_f = gender == Some("F");
    match race.trim().to_ascii_lowercase().as_str() {
        "nord" | "норд" | "нордка" => if is_f { "нордка" } else { "норд" }.to_string(),
        "imperial" | "имперец" | "имперка" => if is_f { "имперка" } else { "имперец" }.to_string(),
        "breton" | "бретон" | "бретонец" | "бретонка" => if is_f { "бретонка" } else { "бретонец" }.to_string(),
        "redguard" | "редгард" | "редгардка" => if is_f { "редгардка" } else { "редгард" }.to_string(),
        "altmer" | "high elf" | "альтмер" | "высокий эльф" => if is_f { "альтмерка" } else { "альтмер" }.to_string(),
        "dunmer" | "dark elf" | "данмер" | "тёмный эльф" => if is_f { "данмерка" } else { "данмер" }.to_string(),
        "bosmer" | "wood elf" | "босмер" | "лесной эльф" => if is_f { "босмерка" } else { "босмер" }.to_string(),
        "orsimer" | "orc" | "орк" => if is_f { "орсимерка" } else { "орк" }.to_string(),
        "khajiit" | "каджит" => if is_f { "каджитка" } else { "каджит" }.to_string(),
        "argonian" | "аргонианин" => if is_f { "аргонианка" } else { "аргонианин" }.to_string(),
        "elder" => if is_f { "пожилая нордка" } else { "пожилой норд" }.to_string(),
        other => other.to_string(),
    }
}

fn translate_rel_ru(rel: &str) -> String {
    match rel.trim().to_ascii_lowercase().as_str() {
        "spouse" => "супруг(а)".to_string(),
        "parent" => "родитель".to_string(),
        "child" => "ребёнок".to_string(),
        "sibling" => "брат/сестра".to_string(),
        "confidant" => "доверенное лицо".to_string(),
        "ally" => "союзник".to_string(),
        "friend" => "близкий друг".to_string(),
        "rival" => "соперник".to_string(),
        "foe" | "enemy" => "недруг".to_string(),
        "boss" => "покровитель".to_string(),
        "courting" => "возлюбленный(ая)".to_string(),
        _ => rel.trim().to_string(),
    }
}

fn write_map_atomic(path: &Path, map: &BTreeMap<String, Value>) -> Result<()> {
    let mut obj = Map::new();
    for (k, v) in map {
        obj.insert(k.clone(), v.clone());
    }
    write_value_atomic(path, &Value::Object(obj))
}

fn write_value_atomic(path: &Path, val: &Value) -> Result<()> {
    let tmp = path.with_extension("json.tmp");
    fs::write(&tmp, serde_json::to_string(val)?)?;
    fs::rename(&tmp, path)?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn exports_all_world_shards_with_zero_dangling_edges() {
        let real_data = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let idx = WorldIndex::load_or_build(&real_data, false).unwrap();

        let tmp = std::env::temp_dir().join("skylive_lorec_graph_export_test");
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(tmp.join("SKSE/Plugins/SkyLive")).unwrap();

        let mut refs = HashSet::new();
        refs.insert("npc:skyrim.esm:0x013265".to_string()); // Bryling
        refs.insert("npc:skyrim.esm:0x013299".to_string()); // Melaran
        refs.insert("loc:skyrim.esm:0x018A5A".to_string()); // Solitude
        refs.insert("fact:skylive:Hold_Haafingar".to_string());

        let rep = export_world_graph(&tmp, &idx, Some(&refs)).unwrap();
        assert_eq!(rep.dangling_edges, 0);
        assert!(rep.edges_checked > 500, "expected many checked edges, got {}", rep.edges_checked);
        assert!(all_shards_exist(&tmp));

        let npcs_txt = fs::read_to_string(world_dir(&tmp).join("npcs.json")).unwrap();
        let npcs_v: Value = serde_json::from_str(&npcs_txt).unwrap();
        let melaran = &npcs_v["npc:skyrim.esm:0x013299"];
        assert_eq!(melaran["name"].as_str(), Some("Меларан"));
        assert_eq!(melaran["status"].as_str(), Some("past"));
        assert_eq!(melaran["location_id"].as_str(), Some("loc:skyrim.esm:0x018A5A"));
        assert_eq!(
            melaran["replaced_by_id"].as_str(),
            Some("npc:skylivesandbox.esp:0x001032")
        );

        let locs_txt = fs::read_to_string(world_dir(&tmp).join("locs.json")).unwrap();
        let locs_v: Value = serde_json::from_str(&locs_txt).unwrap();
        assert_eq!(
            locs_v["loc:skyrim.esm:0x018A5A"]["cases"]["pre"].as_str(),
            Some("Солитьюде")
        );
        assert_eq!(
            locs_v["loc:skyrim.esm:0x018A5A"]["cases"]["ins"].as_str(),
            Some("Солитьюдом")
        );

        let _ = fs::remove_dir_all(&tmp);
    }
}
