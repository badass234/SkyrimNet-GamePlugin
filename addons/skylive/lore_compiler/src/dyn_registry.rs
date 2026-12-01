use crate::types::{
    normalize_canonical_id, DynamicItemRecord, DynamicQuestRecord, EntityKind, EntityRecord,
};
use anyhow::{bail, Result};
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};
use std::fs;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Default, Clone)]
pub struct DynamicRegistry {
    pub version: u32,
    pub updated_at: String,
    pub quests: BTreeMap<String, DynamicQuestRecord>,
    pub items: BTreeMap<String, DynamicItemRecord>,
}

impl DynamicRegistry {
    pub fn registry_path(game_data: &Path) -> PathBuf {
        game_data.join("SKSE/Plugins/SkyLive/data/dynamic_entities.json")
    }

    pub fn load(game_data: &Path) -> Result<Self> {
        let path = Self::registry_path(game_data);
        if !path.exists() {
            return Ok(Self {
                version: 1,
                updated_at: now_iso_like(),
                quests: BTreeMap::new(),
                items: BTreeMap::new(),
            });
        }
        let text = fs::read_to_string(&path)?;
        let val: Value = serde_json::from_str(&text)?;
        let mut reg = Self {
            version: val.get("version").and_then(|x| x.as_u64()).unwrap_or(1) as u32,
            updated_at: val
                .get("updated_at")
                .and_then(|x| x.as_str())
                .unwrap_or("")
                .to_string(),
            quests: BTreeMap::new(),
            items: BTreeMap::new(),
        };
        if let Some(arr) = val.get("quests").and_then(|x| x.as_array()) {
            for item in arr {
                if let Some(q) = DynamicQuestRecord::from_json(item) {
                    reg.quests.insert(q.id.clone(), q);
                }
            }
        }
        if let Some(arr) = val.get("items").and_then(|x| x.as_array()) {
            for item in arr {
                if let Some(it) = DynamicItemRecord::from_json(item) {
                    reg.items.insert(it.id.clone(), it);
                }
            }
        }
        Ok(reg)
    }

    pub fn save_atomic(&mut self, game_data: &Path) -> Result<PathBuf> {
        let path = Self::registry_path(game_data);
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        self.version = 1;
        self.updated_at = now_iso_like();
        let val = json!({
            "version": self.version,
            "updated_at": self.updated_at,
            "quests": self.quests.values().map(|q| q.to_json()).collect::<Vec<_>>(),
            "items": self.items.values().map(|i| i.to_json()).collect::<Vec<_>>(),
        });
        let tmp = path.with_extension("json.tmp");
        fs::write(&tmp, serde_json::to_string_pretty(&val)?)?;
        fs::rename(&tmp, &path)?;
        Ok(path)
    }

    pub fn sync_from_skylive(
        &mut self,
        game_data: &Path,
        terrain_to_loc: &HashMap<String, String>,
    ) -> Result<usize> {
        let project_root = game_data.parent().unwrap_or(game_data);
        let mut synced = 0usize;

        // 1. worldgen_snapshot.json active_tasks
        let snap_path = project_root.join("src/skylive/output/worldgen_snapshot.json");
        if snap_path.exists() {
            if let Ok(text) = fs::read_to_string(&snap_path) {
                if let Ok(val) = serde_json::from_str::<Value>(&text) {
                    if let Some(tasks) = val.get("active_tasks").and_then(|x| x.as_array()) {
                        for t in tasks {
                            if let Some(id_num) = t.get("id").and_then(|x| x.as_u64()) {
                                let dyn_id = format!("dyn:quest:wt_{id_num}");
                                let issuer_t = t
                                    .get("issuer_terrain")
                                    .and_then(|x| x.as_str())
                                    .unwrap_or("");
                                let target_t = t
                                    .get("target_terrain")
                                    .and_then(|x| x.as_str())
                                    .unwrap_or("");
                                let rec = DynamicQuestRecord {
                                    id: dyn_id.clone(),
                                    title_ru: t
                                        .get("title_ru")
                                        .and_then(|x| x.as_str())
                                        .unwrap_or("")
                                        .to_string(),
                                    quest_type: t
                                        .get("type")
                                        .and_then(|x| x.as_str())
                                        .unwrap_or("Contract")
                                        .to_string(),
                                    status: t
                                        .get("status")
                                        .and_then(|x| x.as_str())
                                        .unwrap_or("Open")
                                        .to_string(),
                                    giver_npc: None,
                                    target_npc: None,
                                    target_loc: terrain_to_loc.get(target_t).cloned(),
                                    issuer_loc: terrain_to_loc.get(issuer_t).cloned(),
                                    participant_npcs: Vec::new(),
                                    reward_gold: t
                                        .get("reward_gold")
                                        .and_then(|x| x.as_u64())
                                        .unwrap_or(0)
                                        as u32,
                                    reward_items: Vec::new(),
                                    source: "worldgen_snapshot".to_string(),
                                    updated_at: now_iso_like(),
                                };
                                self.quests.insert(dyn_id, rec);
                                synced += 1;
                            }
                        }
                    }
                    if let Some(tr_obj) = val.get("terrain_rumors").and_then(|x| x.as_object()) {
                        for (tid, entry) in tr_obj {
                            if let Some(oc_arr) = entry.get("open_contracts").and_then(|x| x.as_array()) {
                                for c in oc_arr {
                                    let Some(id_num) = c.get("id").and_then(|x| x.as_u64()) else {
                                        continue;
                                    };
                                    let dyn_id = format!("dyn:quest:wt_{id_num}");
                                    if self.quests.contains_key(&dyn_id) {
                                        continue;
                                    }
                                    let rec = DynamicQuestRecord {
                                        id: dyn_id.clone(),
                                        title_ru: c
                                            .get("title_ru")
                                            .and_then(|x| x.as_str())
                                            .unwrap_or("")
                                            .to_string(),
                                        quest_type: c
                                            .get("type")
                                            .and_then(|x| x.as_str())
                                            .unwrap_or("Contract")
                                            .to_string(),
                                        status: c
                                            .get("status")
                                            .and_then(|x| x.as_str())
                                            .unwrap_or("Open")
                                            .to_string(),
                                        giver_npc: None,
                                        target_npc: None,
                                        target_loc: terrain_to_loc.get(tid).cloned(),
                                        issuer_loc: terrain_to_loc.get(tid).cloned(),
                                        participant_npcs: Vec::new(),
                                        reward_gold: c
                                            .get("reward_gold")
                                            .and_then(|x| x.as_u64())
                                            .unwrap_or(0)
                                            as u32,
                                        reward_items: Vec::new(),
                                        source: "live_world_state_terrain".to_string(),
                                        updated_at: now_iso_like(),
                                    };
                                    self.quests.insert(dyn_id, rec);
                                    synced += 1;
                                }
                            }
                        }
                    }
                }
            }
        }

        // 2. live_world_state.json open_contracts
        let live_path = game_data.join("SKSE/Plugins/SkyLive/runtime/live_world_state.json");
        if live_path.exists() {
            if let Ok(text) = fs::read_to_string(&live_path) {
                if let Ok(val) = serde_json::from_str::<Value>(&text) {
                    if let Some(contracts) = val.get("open_contracts").and_then(|x| x.as_array()) {
                        for c in contracts {
                            if let Some(id_num) = c.get("id").and_then(|x| x.as_u64()) {
                                let dyn_id = format!("dyn:quest:wt_{id_num}");
                                let issuer_t = c
                                    .get("issuer_terrain_id")
                                    .and_then(|x| x.as_str())
                                    .unwrap_or("");
                                let target_t = c
                                    .get("target_terrain_id")
                                    .and_then(|x| x.as_str())
                                    .unwrap_or("");
                                let rec = DynamicQuestRecord {
                                    id: dyn_id.clone(),
                                    title_ru: c
                                        .get("title_ru")
                                        .and_then(|x| x.as_str())
                                        .unwrap_or("")
                                        .to_string(),
                                    quest_type: c
                                        .get("type")
                                        .and_then(|x| x.as_str())
                                        .unwrap_or("Contract")
                                        .to_string(),
                                    status: c
                                        .get("status")
                                        .and_then(|x| x.as_str())
                                        .unwrap_or("Open")
                                        .to_string(),
                                    giver_npc: None,
                                    target_npc: None,
                                    target_loc: terrain_to_loc.get(target_t).cloned(),
                                    issuer_loc: terrain_to_loc.get(issuer_t).cloned(),
                                    participant_npcs: Vec::new(),
                                    reward_gold: c
                                        .get("reward_gold")
                                        .and_then(|x| x.as_u64())
                                        .unwrap_or(0)
                                        as u32,
                                    reward_items: Vec::new(),
                                    source: "live_world_state".to_string(),
                                    updated_at: now_iso_like(),
                                };
                                self.quests.insert(dyn_id, rec);
                                synced += 1;
                            }
                        }
                    }
                    if let Some(tr_obj) = val.get("terrain_rumors").and_then(|x| x.as_object()) {
                        for (tid, entry) in tr_obj {
                            if let Some(oc_arr) = entry.get("open_contracts").and_then(|x| x.as_array()) {
                                for c in oc_arr {
                                    let Some(id_num) = c.get("id").and_then(|x| x.as_u64()) else {
                                        continue;
                                    };
                                    let dyn_id = format!("dyn:quest:wt_{id_num}");
                                    if self.quests.contains_key(&dyn_id) {
                                        continue;
                                    }
                                    let rec = DynamicQuestRecord {
                                        id: dyn_id.clone(),
                                        title_ru: c
                                            .get("title_ru")
                                            .and_then(|x| x.as_str())
                                            .unwrap_or("")
                                            .to_string(),
                                        quest_type: c
                                            .get("type")
                                            .and_then(|x| x.as_str())
                                            .unwrap_or("Contract")
                                            .to_string(),
                                        status: c
                                            .get("status")
                                            .and_then(|x| x.as_str())
                                            .unwrap_or("Open")
                                            .to_string(),
                                        giver_npc: None,
                                        target_npc: None,
                                        target_loc: terrain_to_loc.get(tid).cloned(),
                                        issuer_loc: terrain_to_loc.get(tid).cloned(),
                                        participant_npcs: Vec::new(),
                                        reward_gold: c
                                            .get("reward_gold")
                                            .and_then(|x| x.as_u64())
                                            .unwrap_or(0)
                                            as u32,
                                        reward_items: Vec::new(),
                                        source: "live_world_state_terrain".to_string(),
                                        updated_at: now_iso_like(),
                                    };
                                    self.quests.insert(dyn_id, rec);
                                    synced += 1;
                                }
                            }
                        }
                    }
                }
            }
        }

        Ok(synced)
    }

    pub fn register_dynamic_quest(
        &mut self,
        raw_id: &str,
        title_ru: &str,
        quest_type: &str,
        status: &str,
        giver_npc: Option<&str>,
        target_npc: Option<&str>,
        target_loc: Option<&str>,
        reward_gold: u32,
        entities: &HashMap<String, EntityRecord>,
    ) -> Result<DynamicQuestRecord> {
        let slug = sanitize_dyn_slug(raw_id, "dyn:quest:");
        if slug.is_empty() {
            bail!("Empty dynamic quest id");
        }
        let norm_giver = validate_opt_ref(giver_npc, EntityKind::Npc, entities)?;
        let norm_target_npc = validate_opt_ref(target_npc, EntityKind::Npc, entities)?;
        let norm_target_loc = validate_opt_ref(target_loc, EntityKind::Loc, entities)?;

        let mut participants = Vec::new();
        if let Some(g) = &norm_giver {
            participants.push(g.clone());
        }
        if let Some(t) = &norm_target_npc {
            if !participants.contains(t) {
                participants.push(t.clone());
            }
        }

        let rec = DynamicQuestRecord {
            id: slug.clone(),
            title_ru: title_ru.trim().to_string(),
            quest_type: quest_type.trim().to_string(),
            status: status.trim().to_string(),
            giver_npc: norm_giver,
            target_npc: norm_target_npc,
            target_loc: norm_target_loc,
            issuer_loc: None,
            participant_npcs: participants,
            reward_gold,
            reward_items: Vec::new(),
            source: "registered".to_string(),
            updated_at: now_iso_like(),
        };
        self.quests.insert(slug, rec.clone());
        Ok(rec)
    }

    pub fn register_dynamic_item(
        &mut self,
        raw_id: &str,
        name_ru: &str,
        prototype_item: Option<&str>,
        owner_npc: Option<&str>,
        location_id: Option<&str>,
        source_quest_id: Option<&str>,
        note: &str,
        entities: &HashMap<String, EntityRecord>,
    ) -> Result<DynamicItemRecord> {
        let slug = sanitize_dyn_slug(raw_id, "dyn:item:");
        if slug.is_empty() {
            bail!("Empty dynamic item id");
        }
        let norm_proto = validate_opt_ref(prototype_item, EntityKind::Item, entities)?;
        let norm_owner = validate_opt_ref(owner_npc, EntityKind::Npc, entities)?;
        let norm_loc = validate_opt_ref(location_id, EntityKind::Loc, entities)?;
        let norm_quest = if let Some(q) = source_quest_id.filter(|s| !s.trim().is_empty()) {
            let (k, nq) = normalize_canonical_id(q)
                .ok_or_else(|| anyhow::anyhow!("Invalid quest id: {q}"))?;
            if k != EntityKind::Quest && k != EntityKind::DynQuest {
                bail!("Expected quest/dyn:quest id, got {nq}");
            }
            if k == EntityKind::Quest && !entities.contains_key(&nq) {
                bail!("Unknown base quest id: {nq}");
            }
            if k == EntityKind::DynQuest && !self.quests.contains_key(&nq) && !entities.contains_key(&nq) {
                bail!("Unknown dynamic quest id: {nq}");
            }
            Some(nq)
        } else {
            None
        };

        let rec = DynamicItemRecord {
            id: slug.clone(),
            name_ru: name_ru.trim().to_string(),
            prototype_item_id: norm_proto,
            owner_npc_id: norm_owner,
            location_id: norm_loc,
            source_quest_id: norm_quest,
            note: note.trim().to_string(),
            updated_at: now_iso_like(),
        };
        self.items.insert(slug, rec.clone());
        Ok(rec)
    }
}

fn sanitize_dyn_slug(raw: &str, prefix: &str) -> String {
    let trimmed = raw.trim();
    let body = if let Some(rest) = trimmed.strip_prefix(prefix) {
        rest
    } else {
        trimmed
    };
    let clean: String = body
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '_' || c == '-' {
                c.to_ascii_lowercase()
            } else {
                '_'
            }
        })
        .collect();
    let trimmed_clean = clean.trim_matches('_');
    if trimmed_clean.is_empty() {
        String::new()
    } else {
        format!("{prefix}{trimmed_clean}")
    }
}

fn validate_opt_ref(
    opt: Option<&str>,
    expected: EntityKind,
    entities: &HashMap<String, EntityRecord>,
) -> Result<Option<String>> {
    let Some(raw) = opt.map(|s| s.trim()).filter(|s| !s.is_empty()) else {
        return Ok(None);
    };
    let (kind, canon) =
        normalize_canonical_id(raw).ok_or_else(|| anyhow::anyhow!("Malformed ID: {raw}"))?;
    if kind != expected {
        bail!("Expected {expected} ID, got {kind} in {canon}");
    }
    if !entities.contains_key(&canon) {
        bail!("Entity does not exist in WorldIndex: {canon}");
    }
    Ok(Some(canon))
}

pub fn now_iso_like() -> String {
    let secs = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_secs();
    format!("unix:{secs}")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::types::EntityRecord;

    #[test]
    fn validates_dynamic_quest_and_item_refs() {
        let mut entities = HashMap::new();
        entities.insert(
            "npc:skyrim.esm:0x013BBA".to_string(),
            EntityRecord {
                canonical_id: "npc:skyrim.esm:0x013BBA".to_string(),
                kind: EntityKind::Npc,
                record_type: "NPC_".to_string(),
                plugin: "skyrim.esm".to_string(),
                form_id_local: 0x013BBA,
                achr_ref_ids: vec![],
                editor_id: "ProventusAvenicci".to_string(),
                name_ru: "Провентус Авениччи".to_string(),
                name_en: "Proventus Avenicci".to_string(),
                aliases: vec![],
                is_unique: true,
                alive: Some(true),
                role: Some("steward".to_string()),
                gender: Some("M".to_string()),
                race: Some("Imperial".to_string()),
                level: None,
                gold: None,
                home_terrain_id: Some("WhiterunLocation".to_string()),
                home_terrain_ru: Some("Вайтран".to_string()),
                current_terrain_id: Some("WhiterunLocation".to_string()),
                faction_id: Some("Hold_Whiterun".to_string()),
                faction_ids: vec![],
                uid: Some(876),
                is_migrant: false,
                migrant_generation: None,
                death_info: None,
                relationships: vec![],
                prompt_file_hint: None,
            },
        );
        entities.insert(
            "item:skyrim.esm:0x012EB7".to_string(),
            EntityRecord {
                canonical_id: "item:skyrim.esm:0x012EB7".to_string(),
                kind: EntityKind::Item,
                record_type: "WEAP".to_string(),
                plugin: "skyrim.esm".to_string(),
                form_id_local: 0x012EB7,
                achr_ref_ids: vec![],
                editor_id: "IronSword".to_string(),
                name_ru: "Железный меч".to_string(),
                name_en: "Iron Sword".to_string(),
                aliases: vec![],
                is_unique: false,
                alive: None,
                role: None,
                gender: None,
                race: None,
                level: None,
                gold: None,
                home_terrain_id: None,
                home_terrain_ru: None,
                current_terrain_id: None,
                faction_id: None,
                faction_ids: vec![],
                uid: None,
                is_migrant: false,
                migrant_generation: None,
                death_info: None,
                relationships: vec![],
                prompt_file_hint: None,
            },
        );

        let mut reg = DynamicRegistry::default();
        assert!(reg
            .register_dynamic_quest(
                "dq_bad",
                "Несуществующий квест",
                "Delivery",
                "Open",
                Some("npc:skyrim.esm:0x999999"),
                None,
                None,
                50,
                &entities
            )
            .is_err());

        let q = reg
            .register_dynamic_quest(
                "dq_tax",
                "Сбор налога",
                "Delivery",
                "Open",
                Some("npc:skyrim.esm:0x013BBA"),
                None,
                None,
                120,
                &entities,
            )
            .unwrap();
        assert_eq!(q.id, "dyn:quest:dq_tax");

        let it = reg
            .register_dynamic_item(
                "seal_proventus",
                "Сургучная печать Провентуса",
                Some("item:skyrim.esm:0x012EB7"),
                Some("npc:skyrim.esm:0x013BBA"),
                None,
                Some("dyn:quest:dq_tax"),
                "Уникальная печать для динамического поручения",
                &entities,
            )
            .unwrap();
        assert_eq!(it.id, "dyn:item:seal_proventus");
    }
}
