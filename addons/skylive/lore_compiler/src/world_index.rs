use crate::bsa::load_all_bsa_strings;
use crate::dyn_registry::DynamicRegistry;
use crate::skypatcher::load_skypatcher_overrides;
use crate::tes5::{discover_plugins, has_cyrillic, parse_all_plugins};
use crate::types::{
    normalize_canonical_id, plugin_form_key, DeathInfo, EntityKind,
    EntityRecord, HoldCourtRoster, NpcRelationship,
};
use anyhow::Result;
use serde_json::{json, Value};
use sha2::{Digest, Sha256};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::time::UNIX_EPOCH;
use walkdir::WalkDir;

#[derive(Debug, Default)]
pub struct WorldIndex {
    pub game_data: PathBuf,
    pub entities: HashMap<String, EntityRecord>,
    pub name_index: HashMap<String, Vec<String>>,
    pub achr_to_base: HashMap<String, String>,
    pub prompt_file_to_id: HashMap<String, String>,
    pub hex3_to_ids: HashMap<String, Vec<String>>,
    pub terrain_to_loc: HashMap<String, String>,
    pub loc_to_terrain: HashMap<String, String>,
    pub faction_names_ru: HashMap<String, String>,
    pub stock_to_replacement: HashMap<String, String>,
    pub replacement_to_stock: HashMap<String, String>,
    pub succession_map: HashMap<String, String>,
    pub hold_courts: HashMap<String, HoldCourtRoster>,
    pub dyn_registry: DynamicRegistry,
    pub fingerprint: String,
    pub cache_hit: bool,
}

impl WorldIndex {
    pub fn cache_path(game_data: &Path) -> PathBuf {
        game_data.join("SKSE/Plugins/SkyLive/data/lore_index.cache.json")
    }

    pub fn load_or_build(game_data: &Path, force_rebuild: bool) -> Result<Self> {
        let fp = compute_sources_fingerprint(game_data);
        let cpath = Self::cache_path(game_data);

        if !force_rebuild && cpath.exists() {
            if let Ok(idx) = Self::try_load_cache(game_data, &cpath, &fp) {
                return Ok(idx);
            }
        }

        let idx = Self::build_fresh(game_data, fp)?;
        let _ = idx.save_cache(&cpath);
        Ok(idx)
    }

    fn try_load_cache(game_data: &Path, cpath: &Path, expected_fp: &str) -> Result<Self> {
        let text = fs::read_to_string(cpath)?;
        let val: Value = serde_json::from_str(&text)?;
        let fp = val
            .get("fingerprint")
            .and_then(|x| x.as_str())
            .unwrap_or("");
        if fp != expected_fp {
            anyhow::bail!("cache fingerprint stale");
        }

        let mut idx = Self {
            game_data: game_data.to_path_buf(),
            fingerprint: expected_fp.to_string(),
            cache_hit: true,
            ..Default::default()
        };

        if let Some(arr) = val.get("entities").and_then(|x| x.as_array()) {
            for item in arr {
                if let Some(rec) = EntityRecord::from_json(item) {
                    idx.entities.insert(rec.canonical_id.clone(), rec);
                }
            }
        }
        load_str_map(val.get("achr_to_base"), &mut idx.achr_to_base);
        load_str_map(val.get("prompt_file_to_id"), &mut idx.prompt_file_to_id);
        load_str_map(val.get("terrain_to_loc"), &mut idx.terrain_to_loc);
        load_str_map(val.get("loc_to_terrain"), &mut idx.loc_to_terrain);
        load_str_map(val.get("faction_names_ru"), &mut idx.faction_names_ru);
        load_str_map(val.get("stock_to_replacement"), &mut idx.stock_to_replacement);
        load_str_map(val.get("replacement_to_stock"), &mut idx.replacement_to_stock);
        load_str_map(val.get("succession_map"), &mut idx.succession_map);

        if let Some(arr) = val.get("hold_courts").and_then(|x| x.as_array()) {
            for item in arr {
                if let Some(hc) = HoldCourtRoster::from_json(item) {
                    idx.hold_courts.insert(hc.terrain_id.clone(), hc);
                }
            }
        }

        idx.dyn_registry = DynamicRegistry::load(game_data).unwrap_or_default();
        idx.merge_dynamic_entities();
        idx.rebuild_secondary_indexes();
        Ok(idx)
    }

    pub fn save_cache(&self, cpath: &Path) -> Result<()> {
        if let Some(parent) = cpath.parent() {
            fs::create_dir_all(parent)?;
        }
        let entities_vec: Vec<Value> = self.entities.values().map(|e| e.to_json()).collect();
        let courts_vec: Vec<Value> = self.hold_courts.values().map(|h| h.to_json()).collect();
        let val = json!({
            "version": 1,
            "fingerprint": self.fingerprint,
            "entities": entities_vec,
            "achr_to_base": self.achr_to_base,
            "prompt_file_to_id": self.prompt_file_to_id,
            "terrain_to_loc": self.terrain_to_loc,
            "loc_to_terrain": self.loc_to_terrain,
            "faction_names_ru": self.faction_names_ru,
            "stock_to_replacement": self.stock_to_replacement,
            "replacement_to_stock": self.replacement_to_stock,
            "succession_map": self.succession_map,
            "hold_courts": courts_vec,
        });
        let tmp = cpath.with_extension("json.tmp");
        fs::write(&tmp, serde_json::to_string(&val)?)?;
        fs::rename(&tmp, cpath)?;
        Ok(())
    }

    pub fn reload_dynamic(&mut self) -> Result<()> {
        // Remove previous dynamic entities before re-merging
        self.entities
            .retain(|k, _| !k.starts_with("dyn:quest:") && !k.starts_with("dyn:item:"));
        self.dyn_registry = DynamicRegistry::load(&self.game_data)?;
        self.merge_dynamic_entities();
        self.rebuild_secondary_indexes();
        Ok(())
    }

    fn build_fresh(game_data: &Path, fp: String) -> Result<Self> {
        let mut idx = Self {
            game_data: game_data.to_path_buf(),
            fingerprint: fp,
            cache_hit: false,
            ..Default::default()
        };

        // 1. BSA strings + TES5 plugins
        let bsa_strings = load_all_bsa_strings(game_data);
        let parsed_plugins = parse_all_plugins(game_data, &bsa_strings);

        let mut raw_relas = Vec::new();
        for pp in parsed_plugins {
            for r in pp.records {
                let id = format!(
                    "{}:{}:0x{:06X}",
                    r.kind.prefix(),
                    r.target_plugin,
                    r.target_local_id
                );
                let mut aliases = Vec::new();
                if let Some(ed_alias) = edid_to_english_alias(&r.editor_id, r.kind) {
                    aliases.push(ed_alias);
                }

                let existing = idx.entities.get_mut(&id);
                if let Some(ent) = existing {
                    if !r.editor_id.is_empty() && ent.editor_id.is_empty() {
                        ent.editor_id = r.editor_id;
                    }
                    if !r.name_ru.is_empty() {
                        if !ent.name_ru.is_empty() && ent.name_ru != r.name_ru {
                            push_unique(&mut ent.aliases, ent.name_ru.clone());
                        }
                        ent.name_ru = r.name_ru;
                    }
                    if !r.name_en.is_empty() {
                        if ent.name_en.is_empty() {
                            ent.name_en = r.name_en;
                        } else if ent.name_en != r.name_en {
                            push_unique(&mut ent.aliases, r.name_en);
                        }
                    }
                    for a in aliases {
                        push_unique(&mut ent.aliases, a);
                    }
                    if r.is_unique {
                        ent.is_unique = true;
                    }
                } else {
                    idx.entities.insert(
                        id.clone(),
                        EntityRecord {
                            canonical_id: id,
                            kind: r.kind,
                            record_type: r.record_type,
                            plugin: r.target_plugin,
                            form_id_local: r.target_local_id,
                            achr_ref_ids: Vec::new(),
                            editor_id: r.editor_id,
                            name_ru: r.name_ru,
                            name_en: r.name_en,
                            aliases,
                            is_unique: r.is_unique,
                            alive: if r.kind == EntityKind::Npc { Some(true) } else { None },
                            role: None,
                            gender: None,
                            race: None,
                            level: None,
                            gold: None,
                            home_terrain_id: r.location_ref.as_ref().map(|(p, l)| plugin_form_key(p, *l)),
                            home_terrain_ru: None,
                            current_terrain_id: None,
                            faction_id: None,
                            faction_ids: r
                                .faction_refs
                                .iter()
                                .map(|(p, l)| format!("fact:{}", plugin_form_key(p, *l)))
                                .collect(),
                            uid: None,
                            is_migrant: false,
                            migrant_generation: None,
                            death_info: None,
                            relationships: Vec::new(),
                            prompt_file_hint: None,
                        },
                    );
                }
            }

            for achr in pp.achrs {
                let ref_key = plugin_form_key(&achr.achr_plugin, achr.achr_local_id);
                let base_id = format!("npc:{}", plugin_form_key(&achr.base_plugin, achr.base_local_id));
                idx.achr_to_base.insert(ref_key.clone(), base_id.clone());
                if let Some(ent) = idx.entities.get_mut(&base_id) {
                    push_unique(&mut ent.achr_ref_ids, ref_key);
                }
            }
            raw_relas.extend(pp.relas);
        }

        // Attach ACHR relationships from achr_index.json as well
        idx.merge_achr_index_json(game_data);

        // Apply ESM RELA links if both ends exist
        for rela in raw_relas {
            let p_id = format!("npc:{}", plugin_form_key(&rela.parent_npc.0, rela.parent_npc.1));
            let c_id = format!("npc:{}", plugin_form_key(&rela.child_npc.0, rela.child_npc.1));
            if let Some(p_ent) = idx.entities.get_mut(&p_id) {
                if !p_ent.relationships.iter().any(|r| r.target_id.as_deref() == Some(&c_id)) {
                    p_ent.relationships.push(NpcRelationship {
                        kind: "Associate".to_string(),
                        target_uid: 0,
                        target_id: Some(c_id.clone()),
                    });
                }
            }
            if let Some(c_ent) = idx.entities.get_mut(&c_id) {
                if !c_ent.relationships.iter().any(|r| r.target_id.as_deref() == Some(&p_id)) {
                    c_ent.relationships.push(NpcRelationship {
                        kind: "Associate".to_string(),
                        target_uid: 0,
                        target_id: Some(p_id),
                    });
                }
            }
        }

        // 2. SkyPatcher NPC fullName overrides (preserve original as alias)
        let sp_overrides = load_skypatcher_overrides(game_data);
        for ((plugin, local_id), new_name) in sp_overrides {
            let npc_id = format!("npc:{}", plugin_form_key(&plugin, local_id));
            if let Some(ent) = idx.entities.get_mut(&npc_id) {
                if !ent.name_ru.is_empty() && ent.name_ru != new_name {
                    let prev = ent.name_ru.clone();
                    push_unique(&mut ent.aliases, prev);
                }
                if !ent.name_en.is_empty() && ent.name_en != new_name {
                    let prev_en = ent.name_en.clone();
                    push_unique(&mut ent.aliases, prev_en);
                }
                ent.name_ru = new_name;
            }
        }

        // 3. world_graph.json + factions.json
        idx.merge_world_graph_and_factions(game_data);

        // 4. worldgen_snapshot.json (UIDs, roles, alive, death_info, migrant_gen, relationships)
        idx.merge_worldgen_snapshot(game_data);

        // 5. skylive_sandbox_manifest.json (732 resident replacements + 300 migrant slots)
        idx.merge_sandbox_manifest(game_data);

        // 6. runtime/migrant_manifest.json (latest live generation + names)
        idx.merge_migrant_manifest(game_data);

        // 7. runtime/runtime_events.jsonl (replay events after latest world_boot)
        idx.merge_runtime_events(game_data);

        // 8. overlay/entities/*.entity.yaml + gods.sknpack + built-ins + custom/*.yaml
        idx.merge_virtual_and_custom_identity(game_data);

        // 9. bio_manifest.json + SkyrimNet translation CSVs for prompt filename binding
        idx.merge_bio_manifest_and_csvs(game_data);

        // 10. Dynamic entities registry
        idx.dyn_registry = DynamicRegistry::load(game_data).unwrap_or_default();
        idx.merge_dynamic_entities();

        // 11. Hydrate terrain names, hold courts & secondary search/morphology indexes
        idx.hydrate_home_terrains();
        idx.build_hold_courts();
        idx.rebuild_secondary_indexes();
        Ok(idx)
    }

    fn merge_achr_index_json(&mut self, game_data: &Path) {
        let path = game_data.join("SKSE/Plugins/SkyLive/data/achr_index.json");
        let Ok(text) = fs::read_to_string(path) else {
            return;
        };
        let Ok(val) = serde_json::from_str::<Value>(&text) else {
            return;
        };
        let Some(map_obj) = val.get("map").and_then(|x| x.as_object()) else {
            return;
        };
        for (base_raw, ref_val) in map_obj {
            let Some(ref_raw) = ref_val.as_str() else {
                continue;
            };
            let Some((_, base_id)) = normalize_canonical_id(&format!("npc:{base_raw}")) else {
                continue;
            };
            let Some((_, ref_norm)) = normalize_canonical_id(&format!("npc:{ref_raw}")) else {
                continue;
            };
            let ref_key = ref_norm.trim_start_matches("npc:").to_string();
            self.achr_to_base.insert(ref_key.clone(), base_id.clone());
            if let Some(ent) = self.entities.get_mut(&base_id) {
                push_unique(&mut ent.achr_ref_ids, ref_key);
            }
        }
    }

    fn merge_world_graph_and_factions(&mut self, game_data: &Path) {
        let mut edid_to_loc: HashMap<String, String> = HashMap::new();
        let mut edid_to_fact: HashMap<String, String> = HashMap::new();
        for ent in self.entities.values() {
            if !ent.editor_id.is_empty() {
                if ent.kind == EntityKind::Loc {
                    edid_to_loc
                        .entry(ent.editor_id.to_ascii_lowercase())
                        .or_insert_with(|| ent.canonical_id.clone());
                } else if ent.kind == EntityKind::Fact {
                    edid_to_fact
                        .entry(ent.editor_id.to_ascii_lowercase())
                        .or_insert_with(|| ent.canonical_id.clone());
                }
            }
        }

        // Load factions.json
        let fpath = game_data.join("SKSE/Plugins/SkyLive/data/factions.json");
        if let Ok(text) = fs::read_to_string(fpath) {
            if let Ok(val) = serde_json::from_str::<Value>(&text) {
                if let Some(arr) = val.get("factions").and_then(|x| x.as_array()) {
                    for f in arr {
                        let Some(fid) = f.get("id").and_then(|x| x.as_str()) else {
                            continue;
                        };
                        let name_ru = f.get("name_ru").and_then(|x| x.as_str()).unwrap_or("");
                        if !name_ru.is_empty() {
                            self.faction_names_ru
                                .insert(fid.to_string(), name_ru.to_string());
                        }
                        let canon_id = if let Some(fk) = f.get("form_key").and_then(|x| x.as_str()) {
                            normalize_canonical_id(&format!("fact:{fk}"))
                                .map(|x| x.1)
                                .unwrap_or_else(|| format!("fact:skylive:{fid}"))
                        } else if let Some(found) = edid_to_fact.get(&fid.to_ascii_lowercase()) {
                            found.clone()
                        } else {
                            format!("fact:skylive:{fid}")
                        };
                        let spaced_en = match fid {
                            "DarkBrotherhood" => "Dark Brotherhood".to_string(),
                            "ThievesGuild" => "Thieves Guild".to_string(),
                            "CollegeOfWinterhold" => "College of Winterhold".to_string(),
                            "ImperialLegion" => "Imperial Legion".to_string(),
                            "SilverHand" => "Silver Hand".to_string(),
                            "KhajiitCaravans" => "Khajiit Caravans".to_string(),
                            other => other.replace('_', " "),
                        };
                        let ent = self.entities.entry(canon_id.clone()).or_insert_with(|| {
                            EntityRecord {
                                canonical_id: canon_id.clone(),
                                kind: EntityKind::Fact,
                                record_type: "FACT".to_string(),
                                plugin: "skylive".to_string(),
                                form_id_local: 0,
                                achr_ref_ids: Vec::new(),
                                editor_id: fid.to_string(),
                                name_ru: name_ru.to_string(),
                                name_en: spaced_en.clone(),
                                aliases: Vec::new(),
                                is_unique: true,
                                alive: None,
                                role: None,
                                gender: None,
                                race: None,
                                level: None,
                                gold: None,
                                home_terrain_id: None,
                                home_terrain_ru: None,
                                current_terrain_id: None,
                                faction_id: Some(fid.to_string()),
                                faction_ids: Vec::new(),
                                uid: None,
                                is_migrant: false,
                                migrant_generation: None,
                                death_info: None,
                                relationships: Vec::new(),
                                prompt_file_hint: None,
                            }
                        });
                        if !name_ru.is_empty() {
                            if !ent.name_ru.is_empty() && ent.name_ru != name_ru {
                                push_unique(&mut ent.aliases, ent.name_ru.clone());
                            }
                            ent.name_ru = name_ru.to_string();
                        }
                        if ent.editor_id.is_empty() {
                            ent.editor_id = fid.to_string();
                        }
                        ent.faction_id = Some(fid.to_string());
                        ent.is_unique = true;
                        // Also map `fact:skylive:<fid>` -> same canonical entity if it mapped to an ESM id
                        self.terrain_to_loc.insert(format!("FACTION:{fid}"), canon_id);
                    }
                }
            }
        }

        // Load world_graph.json smart_terrains
        let gpath = game_data.join("SKSE/Plugins/SkyLive/data/world_graph.json");
        if let Ok(text) = fs::read_to_string(gpath) {
            if let Ok(val) = serde_json::from_str::<Value>(&text) {
                if let Some(arr) = val.get("smart_terrains").and_then(|x| x.as_array()) {
                    for st in arr {
                        let Some(tid) = st.get("id").and_then(|x| x.as_str()) else {
                            continue;
                        };
                        let fk = st.get("form_key").and_then(|x| x.as_str()).unwrap_or("");
                        let name_ru = st.get("name_ru").and_then(|x| x.as_str()).unwrap_or("");
                        let name_en = st.get("name_en").and_then(|x| x.as_str()).unwrap_or("");
                        let hold_fact = st
                            .get("hold_faction_id")
                            .or_else(|| st.get("owner_faction_id"))
                            .and_then(|x| x.as_str())
                            .map(|s| s.to_string());

                        let canon_id = if fk.starts_with("skylive:") {
                            format!("loc:{fk}")
                        } else if !fk.is_empty() {
                            normalize_canonical_id(&format!("loc:{fk}"))
                                .map(|x| x.1)
                                .unwrap_or_else(|| format!("loc:skylive:{tid}"))
                        } else if let Some(found) = edid_to_loc.get(&tid.to_ascii_lowercase()) {
                            found.clone()
                        } else {
                            format!("loc:skylive:{tid}")
                        };

                        self.terrain_to_loc.insert(tid.to_string(), canon_id.clone());
                        self.loc_to_terrain.insert(canon_id.clone(), tid.to_string());

                        let ent = self.entities.entry(canon_id.clone()).or_insert_with(|| {
                            EntityRecord {
                                canonical_id: canon_id.clone(),
                                kind: EntityKind::Loc,
                                record_type: "LCTN".to_string(),
                                plugin: "skylive".to_string(),
                                form_id_local: 0,
                                achr_ref_ids: Vec::new(),
                                editor_id: tid.to_string(),
                                name_ru: name_ru.to_string(),
                                name_en: name_en.to_string(),
                                aliases: Vec::new(),
                                is_unique: true,
                                alive: None,
                                role: st.get("type").and_then(|x| x.as_str()).map(|s| s.to_string()),
                                gender: None,
                                race: None,
                                level: None,
                                gold: None,
                                home_terrain_id: Some(tid.to_string()),
                                home_terrain_ru: if name_ru.is_empty() {
                                    None
                                } else {
                                    Some(name_ru.to_string())
                                },
                                current_terrain_id: None,
                                faction_id: hold_fact.clone(),
                                faction_ids: Vec::new(),
                                uid: None,
                                is_migrant: false,
                                migrant_generation: None,
                                death_info: None,
                                relationships: Vec::new(),
                                prompt_file_hint: None,
                            }
                        });
                        if !name_ru.is_empty() {
                            if !ent.name_ru.is_empty() && ent.name_ru != name_ru {
                                push_unique(&mut ent.aliases, ent.name_ru.clone());
                            }
                            ent.name_ru = name_ru.to_string();
                        }
                        if !name_en.is_empty() {
                            if ent.name_en.is_empty() {
                                ent.name_en = name_en.to_string();
                            } else if ent.name_en != name_en {
                                push_unique(&mut ent.aliases, name_en.to_string());
                            }
                        }
                        if ent.faction_id.is_none() {
                            ent.faction_id = hold_fact;
                        }
                        ent.is_unique = true;
                        ent.home_terrain_id = Some(tid.to_string());
                    }
                }
            }
        }
    }

    fn merge_worldgen_snapshot(&mut self, game_data: &Path) {
        let project_root = game_data.parent().unwrap_or(game_data);
        let snap_path = project_root.join("src/skylive/output/worldgen_snapshot.json");
        let Ok(text) = fs::read_to_string(snap_path) else {
            return;
        };
        let Ok(val) = serde_json::from_str::<Value>(&text) else {
            return;
        };

        if let Some(fmap) = val.get("faction_names_ru").and_then(|x| x.as_object()) {
            for (k, v) in fmap {
                if let Some(nr) = v.as_str() {
                    self.faction_names_ru.insert(k.clone(), nr.to_string());
                }
            }
        }

        let mut terrain_names: HashMap<String, String> = HashMap::new();
        if let Some(arr) = val.get("smart_terrains").and_then(|x| x.as_array()) {
            for st in arr {
                if let (Some(id), Some(name_ru)) = (
                    st.get("id").and_then(|x| x.as_str()),
                    st.get("name_ru").and_then(|x| x.as_str()),
                ) {
                    terrain_names.insert(id.to_string(), name_ru.to_string());
                }
            }
        }

        let Some(npcs) = val.get("npcs").and_then(|x| x.as_array()) else {
            return;
        };

        // First map uid -> canonical_id so relationships resolve cleanly
        let mut uid_to_id: HashMap<u64, String> = HashMap::new();
        for n in npcs {
            let Some(uid) = n.get("uid").and_then(|x| x.as_u64()) else {
                continue;
            };
            let Some(fk) = n.get("form_key").and_then(|x| x.as_str()) else {
                continue;
            };
            if let Some((_, cid)) = normalize_canonical_id(&format!("npc:{fk}")) {
                uid_to_id.insert(uid, cid);
            }
        }

        for n in npcs {
            let Some(fk) = n.get("form_key").and_then(|x| x.as_str()) else {
                continue;
            };
            let Some((_, cid)) = normalize_canonical_id(&format!("npc:{fk}")) else {
                continue;
            };
            let name_ru = n.get("name_ru").and_then(|x| x.as_str()).unwrap_or("");
            let name_en = n.get("name_en").and_then(|x| x.as_str()).unwrap_or("");
            let editor_id = n.get("editor_id").and_then(|x| x.as_str()).unwrap_or("");
            let home_t = n
                .get("home_terrain")
                .and_then(|x| x.as_str())
                .map(|s| s.to_string());
            let home_ru = home_t
                .as_ref()
                .and_then(|t| terrain_names.get(t).cloned());
            let cur_t = n
                .get("current_terrain")
                .and_then(|x| x.as_str())
                .map(|s| s.to_string());

            let death_info = n.get("death_info").and_then(|d| {
                if d.is_null() {
                    None
                } else {
                    Some(DeathInfo {
                        death_date_ru: d
                            .get("death_date_ru")
                            .and_then(|x| x.as_str())
                            .unwrap_or("")
                            .to_string(),
                        killer_desc_ru: d
                            .get("killer_desc_ru")
                            .and_then(|x| x.as_str())
                            .unwrap_or("")
                            .to_string(),
                        killer_uid: d.get("killer_uid").and_then(|x| x.as_u64()).unwrap_or(0),
                    })
                }
            });

            let mut rels = Vec::new();
            if let Some(rarr) = n.get("relationships").and_then(|x| x.as_array()) {
                for r in rarr {
                    let t_uid = r.get("target_uid").and_then(|x| x.as_u64()).unwrap_or(0);
                    rels.push(NpcRelationship {
                        kind: r
                            .get("kind")
                            .and_then(|x| x.as_str())
                            .unwrap_or("Friend")
                            .to_string(),
                        target_uid: t_uid,
                        target_id: uid_to_id.get(&t_uid).cloned(),
                    });
                }
            }

            let plugin = cid
                .strip_prefix("npc:")
                .and_then(|x| x.split(':').next())
                .unwrap_or("skyrim.esm")
                .to_string();
            let local_fid = cid
                .rsplit(':')
                .next()
                .and_then(|h| u32::from_str_radix(h.trim_start_matches("0x"), 16).ok())
                .unwrap_or(0);

            let ent = self.entities.entry(cid.clone()).or_insert_with(|| EntityRecord {
                canonical_id: cid.clone(),
                kind: EntityKind::Npc,
                record_type: "NPC_".to_string(),
                plugin,
                form_id_local: local_fid,
                achr_ref_ids: Vec::new(),
                editor_id: editor_id.to_string(),
                name_ru: name_ru.to_string(),
                name_en: name_en.to_string(),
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
            });

            if !name_ru.is_empty() {
                if !ent.name_ru.is_empty() && ent.name_ru != name_ru {
                    push_unique(&mut ent.aliases, ent.name_ru.clone());
                }
                ent.name_ru = name_ru.to_string();
            }
            if !name_en.is_empty() {
                push_unique(&mut ent.aliases, ent.name_en.clone());
                if ent.name_en.is_empty() {
                    ent.name_en = name_en.to_string();
                }
            }
            if ent.editor_id.is_empty() && !editor_id.is_empty() {
                ent.editor_id = editor_id.to_string();
            }
            ent.is_unique = true;
            ent.alive = Some(n.get("alive").and_then(|x| x.as_bool()).unwrap_or(true));
            ent.role = n.get("role").and_then(|x| x.as_str()).map(|s| s.to_string());
            ent.gender = n.get("gender").and_then(|x| x.as_str()).map(|s| s.to_string());
            ent.race = n.get("race").and_then(|x| x.as_str()).map(|s| s.to_string());
            ent.level = n.get("level").and_then(|x| x.as_u64()).map(|v| v as u32);
            ent.gold = n.get("gold").and_then(|x| x.as_u64()).map(|v| v as u32);
            if home_t.is_some() {
                ent.home_terrain_id = home_t;
            }
            if home_ru.is_some() {
                ent.home_terrain_ru = home_ru;
            }
            if cur_t.is_some() {
                ent.current_terrain_id = cur_t;
            }
            ent.faction_id = n
                .get("faction_id")
                .and_then(|x| x.as_str())
                .map(|s| s.to_string());
            ent.uid = n.get("uid").and_then(|x| x.as_u64());
            ent.is_migrant = n.get("is_migrant").and_then(|x| x.as_bool()).unwrap_or(false);
            ent.migrant_generation = n
                .get("migrant_generation")
                .and_then(|x| x.as_u64())
                .map(|v| v as u32);
            ent.death_info = death_info;
            if !rels.is_empty() {
                ent.relationships = rels;
            }
        }
    }

    fn merge_sandbox_manifest(&mut self, game_data: &Path) {
        let mpath = game_data.join("SKSE/Plugins/SkyLive/skylive_sandbox_manifest.json");
        let Ok(text) = fs::read_to_string(mpath) else {
            return;
        };
        let Ok(val) = serde_json::from_str::<Value>(&text) else {
            return;
        };

        if let Some(arr) = val.get("resident_replacements").and_then(|x| x.as_array()) {
            for item in arr {
                let stock_fk = item
                    .get("stock_npc")
                    .and_then(|x| x.get("form_key"))
                    .and_then(|x| x.as_str())
                    .unwrap_or("");
                let new_fk = item
                    .get("new_npc")
                    .and_then(|x| x.get("form_key"))
                    .and_then(|x| x.as_str())
                    .unwrap_or("");
                let new_achr_fk = item
                    .get("new_achr")
                    .and_then(|x| x.get("form_key"))
                    .and_then(|x| x.as_str())
                    .unwrap_or("");
                let new_name_ru = item
                    .get("new_name_ru")
                    .and_then(|x| x.as_str())
                    .unwrap_or("");
                let new_slug = item
                    .get("new_slug")
                    .and_then(|x| x.as_str())
                    .unwrap_or("");
                let role = item
                    .get("role")
                    .and_then(|x| x.as_str())
                    .map(|s| s.to_string());
                let home_t = item
                    .get("home_terrain")
                    .and_then(|x| x.as_str())
                    .map(|s| s.to_string());
                let fact_id = item
                    .get("faction_id")
                    .and_then(|x| x.as_str())
                    .map(|s| s.to_string());
                let is_female = item
                    .get("is_female")
                    .and_then(|x| x.as_bool())
                    .unwrap_or(false);
                let edid = item
                    .get("editor_id")
                    .and_then(|x| x.as_str())
                    .unwrap_or("");

                let Some((_, new_id)) = normalize_canonical_id(&format!("npc:{new_fk}")) else {
                    continue;
                };
                let new_achr_norm = normalize_canonical_id(&format!("npc:{new_achr_fk}"))
                    .map(|x| x.1.trim_start_matches("npc:").to_string());

                if let Some(ref ak) = new_achr_norm {
                    self.achr_to_base.insert(ak.clone(), new_id.clone());
                }

                let fid_hex = new_fk.rsplit(':').next().unwrap_or("");
                let hex3 = fid_hex
                    .chars()
                    .rev()
                    .take(3)
                    .collect::<String>()
                    .chars()
                    .rev()
                    .collect::<String>()
                    .to_ascii_uppercase();
                let mut prompt_hint = None;
                if !new_slug.is_empty() && !hex3.is_empty() {
                    let pf = format!("{new_slug}_{hex3}.prompt");
                    self.prompt_file_to_id
                        .insert(pf.to_ascii_lowercase(), new_id.clone());
                    prompt_hint = Some(pf);
                }

                let resolved_loc_ru = home_t
                    .as_deref()
                    .and_then(|tid| self.terrain_to_loc.get(tid))
                    .and_then(|lid| self.entities.get(lid))
                    .map(|e| e.display_name().to_string())
                    .filter(|s| !s.is_empty())
                    .or_else(|| {
                        item.get("location_ru")
                            .and_then(|x| x.as_str())
                            .map(|s| s.to_string())
                            .filter(|s| !s.is_empty())
                    });

                let local_fid = u32::from_str_radix(fid_hex.trim_start_matches("0x"), 16).unwrap_or(0);
                let ent = self.entities.entry(new_id.clone()).or_insert_with(|| {
                    EntityRecord {
                        canonical_id: new_id.clone(),
                        kind: EntityKind::Npc,
                        record_type: "NPC_".to_string(),
                        plugin: "skylivesandbox.esp".to_string(),
                        form_id_local: local_fid,
                        achr_ref_ids: Vec::new(),
                        editor_id: edid.to_string(),
                        name_ru: new_name_ru.to_string(),
                        name_en: String::new(),
                        aliases: Vec::new(),
                        is_unique: true,
                        alive: Some(true),
                        role: role.clone(),
                        gender: Some(if is_female { "F" } else { "M" }.to_string()),
                        race: item
                            .get("race")
                            .and_then(|x| x.as_str())
                            .map(|s| s.to_string()),
                        level: None,
                        gold: None,
                        home_terrain_id: home_t.clone(),
                        home_terrain_ru: resolved_loc_ru.clone(),
                        current_terrain_id: home_t.clone(),
                        faction_id: fact_id.clone(),
                        faction_ids: Vec::new(),
                        uid: None,
                        is_migrant: false,
                        migrant_generation: None,
                        death_info: None,
                        relationships: Vec::new(),
                        prompt_file_hint: prompt_hint.clone(),
                    }
                });

                if !new_name_ru.is_empty() {
                    ent.name_ru = new_name_ru.to_string();
                }
                ent.is_unique = true;
                ent.gender = Some(if is_female { "F" } else { "M" }.to_string());
                if let Some(race) = item.get("race").and_then(|x| x.as_str()) {
                    if !race.is_empty() {
                        ent.race = Some(race.to_string());
                    }
                }
                if ent.alive.is_none() {
                    ent.alive = Some(true);
                }
                if role.is_some() {
                    ent.role = role;
                }
                if home_t.is_some() {
                    ent.home_terrain_id = home_t.clone();
                    if ent.current_terrain_id.is_none() {
                        ent.current_terrain_id = home_t;
                    }
                }
                if resolved_loc_ru.is_some() && ent.home_terrain_ru.as_deref().unwrap_or("").is_empty() {
                    ent.home_terrain_ru = resolved_loc_ru;
                }
                if fact_id.is_some() {
                    ent.faction_id = fact_id;
                }
                if let Some(ak) = new_achr_norm {
                    push_unique(&mut ent.achr_ref_ids, ak);
                }
                if prompt_hint.is_some() {
                    ent.prompt_file_hint = prompt_hint;
                }

                if let Some((_, stock_id)) = normalize_canonical_id(&format!("npc:{stock_fk}")) {
                    self.stock_to_replacement
                        .insert(stock_id.clone(), new_id.clone());
                    self.replacement_to_stock
                        .insert(new_id.clone(), stock_id.clone());
                    self.succession_map.insert(stock_id, new_id);
                }
            }
        }
    }

    fn merge_migrant_manifest(&mut self, game_data: &Path) {
        let mpath = game_data.join("SKSE/Plugins/SkyLive/runtime/migrant_manifest.json");
        let Ok(text) = fs::read_to_string(mpath) else {
            return;
        };
        let Ok(val) = serde_json::from_str::<Value>(&text) else {
            return;
        };
        let Some(slots) = val.get("slots").and_then(|x| x.as_array()) else {
            return;
        };
        for slot in slots {
            let Some(fk) = slot.get("form_key").and_then(|x| x.as_str()) else {
                continue;
            };
            let Some((_, cid)) = normalize_canonical_id(&format!("npc:{fk}")) else {
                continue;
            };
            let name_ru = slot.get("name_ru").and_then(|x| x.as_str()).unwrap_or("");
            let gen = slot.get("generation").and_then(|x| x.as_u64()).map(|n| n as u32);
            let pfile = slot.get("prompt_file").and_then(|x| x.as_str());
            if let Some(pf) = pfile {
                self.prompt_file_to_id
                    .insert(pf.to_ascii_lowercase(), cid.clone());
            }
            if let Some(ent) = self.entities.get_mut(&cid) {
                if !name_ru.is_empty() && ent.name_ru != name_ru {
                    if !ent.name_ru.is_empty() {
                        push_unique(&mut ent.aliases, ent.name_ru.clone());
                    }
                    ent.name_ru = name_ru.to_string();
                }
                ent.is_migrant = true;
                ent.is_unique = true;
                if gen.is_some() {
                    ent.migrant_generation = gen;
                }
                if let Some(a) = slot.get("alive").and_then(|x| x.as_bool()) {
                    ent.alive = Some(a);
                }
                if let Some(r) = slot.get("role").and_then(|x| x.as_str()) {
                    ent.role = Some(r.to_string());
                }
                if let Some(ht) = slot.get("home_terrain").and_then(|x| x.as_str()) {
                    ent.home_terrain_id = Some(ht.to_string());
                }
                if let Some(pf) = pfile {
                    ent.prompt_file_hint = Some(pf.to_string());
                }
            }
        }
    }

    fn merge_runtime_events(&mut self, game_data: &Path) {
        let rpath = game_data.join("SKSE/Plugins/SkyLive/runtime/runtime_events.jsonl");
        let Ok(text) = fs::read_to_string(rpath) else {
            return;
        };
        let mut events: Vec<Value> = Vec::new();
        let mut last_boot_idx = 0usize;
        for line in text.lines() {
            let t = line.trim();
            if t.is_empty() {
                continue;
            }
            if let Ok(v) = serde_json::from_str::<Value>(t) {
                if v.get("event").and_then(|x| x.as_str()) == Some("world_boot") {
                    last_boot_idx = events.len();
                }
                events.push(v);
            }
        }
        for ev in events.into_iter().skip(last_boot_idx) {
            let kind = ev.get("event").and_then(|x| x.as_str()).unwrap_or("");
            if kind == "npc_death" {
                let fk = ev
                    .get("victim_form_key")
                    .and_then(|x| x.as_str())
                    .unwrap_or("");
                if let Some((_, cid)) = normalize_canonical_id(&format!("npc:{fk}")) {
                    if let Some(ent) = self.entities.get_mut(&cid) {
                        ent.alive = Some(false);
                        ent.death_info = Some(DeathInfo {
                            death_date_ru: ev
                                .get("date_ru")
                                .and_then(|x| x.as_str())
                                .unwrap_or("")
                                .to_string(),
                            killer_desc_ru: ev
                                .get("killer_desc_ru")
                                .and_then(|x| x.as_str())
                                .unwrap_or("")
                                .to_string(),
                            killer_uid: 0,
                        });
                    }
                }
            }
        }
    }

    fn merge_virtual_and_custom_identity(&mut self, game_data: &Path) {
        let builtins = [
            ("Narrator", "Рассказчик"),
            ("Player Thoughts", "Внутренний голос"),
            ("Player", "Игрок"),
            ("Game Master", "Мастер игры"),
            ("System", "Система"),
            ("Martin Septim", "Мартин Септим"),
            ("Haskill", "Хаскилл"),
            ("Friga Shatter-Shield", "Фрига Расколотый Щит"),
            ("Lamae Bal", "Ламе Бал"),
        ];
        for (en, ru) in builtins {
            self.upsert_virtual_entity(en, ru, None);
        }
        // Historical off-screen canon lore figures are deceased/past-era
        for hist_id in [
            "virtual:Martin Septim",
            "virtual:Friga Shatter-Shield",
        ] {
            if let Some(ent) = self.entities.get_mut(hist_id) {
                ent.alive = Some(false);
            }
        }
        // English & Russian lore aliases on localized Skyrim.esm NPCs / virtuals
        for (cid, extras) in [
            ("npc:skyrim.esm:0x02AC6A", &["Pelagius", "Emperor Pelagius III", "Emperor Pelagius Septim III"][..]),
            ("npc:skyrim.esm:0x01338C", &["Verulus", "Brother Verulus"][..]),
            ("npc:skyrim.esm:0x013265", &["Брайлинг"][..]),
            ("npc:skyrim.esm:0x013274", &["Фолк Файрберд", "Файрберд"][..]),
            ("virtual:Peryite", &["Периайт"][..]),
        ] {
            if let Some(ent) = self.entities.get_mut(cid) {
                for a in extras {
                    push_unique(&mut ent.aliases, (*a).to_string());
                }
            }
        }
        self.prompt_file_to_id
            .insert("player_special.prompt".to_string(), "virtual:Player".to_string());

        let ent_dir = game_data.join("SKSE/Plugins/SkyrimNet/overlay/entities");
        if ent_dir.exists() {
            if let Ok(rd) = fs::read_dir(&ent_dir) {
                for entry in rd.flatten() {
                    let p = entry.path();
                    let fname = p
                        .file_name()
                        .and_then(|s| s.to_str())
                        .unwrap_or("")
                        .to_string();
                    if !fname.ends_with(".entity.yaml") {
                        continue;
                    }
                    let Ok(txt) = fs::read_to_string(&p) else {
                        continue;
                    };
                    let mut entity_name = String::new();
                    let mut display_name = String::new();
                    for line in txt.lines() {
                        let t = line.trim();
                        if let Some(v) = t.strip_prefix("entityName:") {
                            entity_name = unquote_yaml(v);
                        } else if let Some(v) = t.strip_prefix("displayName:") {
                            display_name = unquote_yaml(v);
                        }
                    }
                    if !entity_name.is_empty() {
                        let prompt_name = fname.replace(".entity.yaml", ".prompt").to_ascii_lowercase();
                        self.upsert_virtual_entity(&entity_name, &display_name, Some(prompt_name));
                    }
                }
            }
        }

        // Gods pack aliases (ensure display_name Russian forms attach cleanly)
        let gods_path = game_data.join("SKSE/Plugins/SkyrimNet/overlay/knowledge/gods.sknpack");
        if let Ok(text) = fs::read_to_string(gods_path) {
            if let Ok(val) = serde_json::from_str::<Value>(&text) {
                if let Some(entries) = val
                    .get("skyrimnet_knowledge_pack")
                    .and_then(|x| x.get("entries"))
                    .and_then(|x| x.as_array())
                {
                    for entry in entries {
                        let key = entry.get("key").and_then(|x| x.as_str()).unwrap_or("");
                        let dname = entry
                            .get("display_name")
                            .and_then(|x| x.as_str())
                            .unwrap_or("");
                        if key.is_empty() {
                            continue;
                        }
                        let matched_id = self
                            .entities
                            .values()
                            .find(|e| {
                                e.kind == EntityKind::Virtual
                                    && (e.name_ru.eq_ignore_ascii_case(dname)
                                        || e.canonical_id
                                            .strip_prefix("virtual:")
                                            .map(|s| s.replace(' ', "_").eq_ignore_ascii_case(key))
                                            .unwrap_or(false))
                            })
                            .map(|e| e.canonical_id.clone());
                        if let Some(vid) = matched_id {
                            if let Some(ent) = self.entities.get_mut(&vid) {
                                if !dname.is_empty() && ent.name_ru.is_empty() {
                                    ent.name_ru = dname.to_string();
                                }
                                push_unique(&mut ent.aliases, dname.to_string());
                            }
                        } else if !dname.is_empty() {
                            let title = titlecase_key(key);
                            self.upsert_virtual_entity(
                                &title,
                                dname,
                                Some(format!("{}_virtual.prompt", key.to_ascii_lowercase())),
                            );
                        }
                    }
                }
            }
        }

        // overlay/identity/custom_*.yaml succession rules
        let id_dir = game_data.join("SKSE/Plugins/SkyrimNet/overlay/identity");
        if id_dir.exists() {
            if let Ok(rd) = fs::read_dir(&id_dir) {
                for entry in rd.flatten() {
                    let p = entry.path();
                    if p.extension().and_then(|s| s.to_str()) != Some("yaml") {
                        continue;
                    }
                    if let Ok(txt) = fs::read_to_string(&p) {
                        let mut from_id = None;
                        let mut to_id = None;
                        for line in txt.lines() {
                            let t = line.trim();
                            if let Some(v) = t.strip_prefix("from:") {
                                from_id = normalize_canonical_id(&unquote_yaml(v)).map(|x| x.1);
                            } else if let Some(v) = t.strip_prefix("to:") {
                                to_id = normalize_canonical_id(&unquote_yaml(v)).map(|x| x.1);
                            }
                        }
                        if let (Some(f), Some(t)) = (from_id, to_id) {
                            self.succession_map.insert(f, t);
                        }
                    }
                }
            }
        }
    }

    fn upsert_virtual_entity(
        &mut self,
        entity_name: &str,
        display_name: &str,
        prompt_name: Option<String>,
    ) {
        let vid = format!("virtual:{entity_name}");
        if let Some(pn) = &prompt_name {
            self.prompt_file_to_id.insert(pn.clone(), vid.clone());
        }
        let ent = self.entities.entry(vid.clone()).or_insert_with(|| EntityRecord {
            canonical_id: vid,
            kind: EntityKind::Virtual,
            record_type: "VIRTUAL".to_string(),
            plugin: "overlay".to_string(),
            form_id_local: 0,
            achr_ref_ids: Vec::new(),
            editor_id: entity_name.to_string(),
            name_ru: display_name.to_string(),
            name_en: entity_name.to_string(),
            aliases: Vec::new(),
            is_unique: true,
            alive: Some(true),
            role: Some("virtual_entity".to_string()),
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
            prompt_file_hint: prompt_name,
        });
        if !display_name.is_empty() && ent.name_ru.is_empty() {
            ent.name_ru = display_name.to_string();
        }
        ent.is_unique = true;
        if entity_name == "Player" {
            push_unique(&mut ent.aliases, "Dragonborn".to_string());
            push_unique(&mut ent.aliases, "Драконорождённый".to_string());
            push_unique(&mut ent.aliases, "Artyomka".to_string());
            push_unique(&mut ent.aliases, "Артёмка".to_string());
        }
    }

    fn merge_bio_manifest_and_csvs(&mut self, game_data: &Path) {
        let project_root = game_data.parent().unwrap_or(game_data);

        // bio_manifest.json
        for cand in [
            project_root.join("src/skylive/output/stage2/bio_manifest.json"),
            game_data.join("SKSE/Plugins/SkyLive/bio_manifest.json"),
        ] {
            if let Ok(text) = fs::read_to_string(&cand) {
                if let Ok(val) = serde_json::from_str::<Value>(&text) {
                    if let Some(entries) = val.get("entries").and_then(|x| x.as_array()) {
                        for e in entries {
                            let fk = e.get("form_key").and_then(|x| x.as_str()).unwrap_or("");
                            let pf = e.get("prompt_file").and_then(|x| x.as_str()).unwrap_or("");
                            let name_en = e.get("name_en").and_then(|x| x.as_str()).unwrap_or("");
                            if let (Some((_, cid)), false) =
                                (normalize_canonical_id(&format!("npc:{fk}")), pf.is_empty())
                            {
                                self.prompt_file_to_id
                                    .insert(pf.to_ascii_lowercase(), cid.clone());
                                if let Some(ent) = self.entities.get_mut(&cid) {
                                    if !name_en.is_empty() && ent.name_en.is_empty() {
                                        ent.name_en = name_en.to_string();
                                    }
                                    if ent.prompt_file_hint.is_none() {
                                        ent.prompt_file_hint = Some(pf.to_string());
                                    }
                                }
                            }
                        }
                    }
                }
            }
        }

        // SkyrimNet translation CSVs (unique & generic)
        let trans_paths = [
            game_data.join("SKSE/Plugins/SkyrimNet/library/skyrimnet.base/prompts/translation/unique/00_SkyrimNet_unique.csv"),
            game_data.join("SKSE/Plugins/SkyrimNet/library/skylive.worldgen/prompts/translation/unique/90_skylive_residents.csv"),
            game_data.join("SKSE/Plugins/SkyrimNet/library/skyrimnet.base/prompts/translation/generic/00_SkyrimNet_generic.csv"),
            game_data.join("SKSE/Plugins/SkyrimNet/library/skylive.worldgen/prompts/translation/generic/90_skylive_residents.csv"),
        ];
        for (idx_csv, path) in trans_paths.iter().enumerate() {
            let Ok(text) = fs::read_to_string(path) else {
                continue;
            };
            let is_unique_ref = idx_csv < 2;
            for (line_no, raw_line) in text.lines().enumerate() {
                if line_no == 0 {
                    continue;
                }
                let cols = parse_csv_3cols(raw_line);
                if cols.len() < 3 {
                    continue;
                }
                let plugin = &cols[0];
                let fid_hex = &cols[1];
                let slug = &cols[2];
                if plugin.is_empty() || fid_hex.is_empty() || slug.is_empty() {
                    continue;
                }
                let Some((_, norm_key_npc)) =
                    normalize_canonical_id(&format!("npc:{plugin}:{fid_hex}"))
                else {
                    continue;
                };
                if is_unique_ref {
                    let ref_key = norm_key_npc.trim_start_matches("npc:").to_string();
                    let last3: String = fid_hex
                        .trim()
                        .chars()
                        .rev()
                        .take(3)
                        .collect::<String>()
                        .chars()
                        .rev()
                        .collect::<String>()
                        .to_ascii_lowercase();
                    let prompt_fn = format!("{}_{}.prompt", slug.to_ascii_lowercase(), last3);
                    let target_npc_id = self
                        .achr_to_base
                        .get(&ref_key)
                        .cloned()
                        .unwrap_or_else(|| norm_key_npc.clone());
                    self.prompt_file_to_id
                        .entry(prompt_fn)
                        .or_insert_with(|| target_npc_id.clone());
                    if let Some(ent) = self.entities.get_mut(&target_npc_id) {
                        let nice = slug.replace('_', " ");
                        push_unique(&mut ent.aliases, nice);
                    }
                } else if let Some(ent) = self.entities.get_mut(&norm_key_npc) {
                    let nice = slug.replace('_', " ");
                    push_unique(&mut ent.aliases, nice);
                }
            }
        }
    }

    pub fn merge_dynamic_entities(&mut self) {
        for q in self.dyn_registry.quests.values() {
            self.entities.insert(
                q.id.clone(),
                EntityRecord {
                    canonical_id: q.id.clone(),
                    kind: EntityKind::DynQuest,
                    record_type: "DYN_QUEST".to_string(),
                    plugin: "dynamic".to_string(),
                    form_id_local: 0,
                    achr_ref_ids: Vec::new(),
                    editor_id: q.id.clone(),
                    name_ru: q.title_ru.clone(),
                    name_en: String::new(),
                    aliases: Vec::new(),
                    is_unique: true,
                    alive: None,
                    role: Some(q.quest_type.clone()),
                    gender: None,
                    race: None,
                    level: None,
                    gold: None,
                    home_terrain_id: q.target_loc.clone(),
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
                },
            );
        }
        for it in self.dyn_registry.items.values() {
            self.entities.insert(
                it.id.clone(),
                EntityRecord {
                    canonical_id: it.id.clone(),
                    kind: EntityKind::DynItem,
                    record_type: "DYN_ITEM".to_string(),
                    plugin: "dynamic".to_string(),
                    form_id_local: 0,
                    achr_ref_ids: Vec::new(),
                    editor_id: it.id.clone(),
                    name_ru: it.name_ru.clone(),
                    name_en: String::new(),
                    aliases: Vec::new(),
                    is_unique: true,
                    alive: None,
                    role: None,
                    gender: None,
                    race: None,
                    level: None,
                    gold: None,
                    home_terrain_id: it.location_id.clone(),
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
                },
            );
        }
    }

    fn build_hold_courts(&mut self) {
        let mut by_terrain: HashMap<String, HoldCourtRoster> = HashMap::new();
        for (tid, loc_id) in &self.terrain_to_loc {
            if let Some(loc_ent) = self.entities.get(loc_id) {
                let role_t = loc_ent.role.as_deref().unwrap_or("");
                if matches!(role_t, "City" | "HoldCapital" | "Town")
                    || tid.ends_with("Location")
                {
                    by_terrain.insert(
                        tid.clone(),
                        HoldCourtRoster {
                            terrain_id: tid.clone(),
                            terrain_loc_id: loc_id.clone(),
                            terrain_name_ru: loc_ent.display_name().to_string(),
                            faction_id: loc_ent.faction_id.clone(),
                            rulers: Vec::new(),
                            stewards: Vec::new(),
                            court_mages: Vec::new(),
                            former_deceased: Vec::new(),
                        },
                    );
                }
            }
        }

        // Fill court rosters from entities
        for ent in self.entities.values() {
            if ent.kind != EntityKind::Npc {
                continue;
            }
            let Some(ref role) = ent.role else {
                continue;
            };
            if !matches!(role.as_str(), "jarl_ruler" | "steward" | "court_mage") {
                continue;
            }
            let Some(ref tid) = ent.home_terrain_id else {
                continue;
            };
            let Some(hc) = by_terrain.get_mut(tid) else {
                continue;
            };
            let is_replaced_stock = self.stock_to_replacement.contains_key(&ent.canonical_id);
            let is_alive = ent.alive.unwrap_or(true) && !is_replaced_stock;
            if !is_alive {
                push_unique(&mut hc.former_deceased, ent.canonical_id.clone());
                continue;
            }
            match role.as_str() {
                "jarl_ruler" => push_unique(&mut hc.rulers, ent.canonical_id.clone()),
                "steward" => push_unique(&mut hc.stewards, ent.canonical_id.clone()),
                "court_mage" => push_unique(&mut hc.court_mages, ent.canonical_id.clone()),
                _ => {}
            }
        }

        // Remove terrains with no court officials at all
        by_terrain.retain(|_, hc| {
            !hc.rulers.is_empty()
                || !hc.stewards.is_empty()
                || !hc.court_mages.is_empty()
                || !hc.former_deceased.is_empty()
        });
        self.hold_courts = by_terrain;
    }

    fn hydrate_home_terrains(&mut self) {
        let mut resolved: HashMap<String, String> = HashMap::new();
        for (id, ent) in &self.entities {
            if ent.home_terrain_ru.as_deref().unwrap_or("").is_empty() {
                if let Some(ref tid) = ent.home_terrain_id {
                    let loc_id = self
                        .terrain_to_loc
                        .get(tid)
                        .map(|s| s.as_str())
                        .unwrap_or(tid.as_str());
                    if let Some(loc_ent) = self.entities.get(loc_id) {
                        let nm = loc_ent.display_name();
                        if !nm.is_empty() {
                            resolved.insert(id.clone(), nm.to_string());
                        }
                    }
                }
            }
        }
        for (id, name_ru) in resolved {
            if let Some(ent) = self.entities.get_mut(&id) {
                ent.home_terrain_ru = Some(name_ru);
            }
        }
    }

    pub fn rebuild_secondary_indexes(&mut self) {
        self.name_index.clear();
        self.hex3_to_ids.clear();

        let ids: Vec<String> = self.entities.keys().cloned().collect();
        for id in ids {
            let Some(ent) = self.entities.get(&id) else {
                continue;
            };
            for raw_n in [&ent.name_ru, &ent.name_en, &ent.editor_id]
                .into_iter()
                .chain(ent.aliases.iter())
            {
                let norm = normalize_lookup(raw_n);
                if norm.chars().count() >= 3 {
                    let vec = self.name_index.entry(norm).or_default();
                    if !vec.contains(&id) {
                        vec.push(id.clone());
                    }
                }
            }
            if ent.kind == EntityKind::Npc && ent.form_id_local != 0 {
                let hx3 = format!("{:03X}", ent.form_id_local & 0x0FFF);
                let v = self.hex3_to_ids.entry(hx3).or_default();
                if !v.contains(&id) {
                    v.push(id.clone());
                }
                for achr in &ent.achr_ref_ids {
                    if let Some(hex) = achr.rsplit(':').next() {
                        let cleaned = hex.trim_start_matches("0x");
                        if cleaned.len() >= 3 {
                            let suf = cleaned[cleaned.len() - 3..].to_ascii_uppercase();
                            let v2 = self.hex3_to_ids.entry(suf).or_default();
                            if !v2.contains(&id) {
                                v2.push(id.clone());
                            }
                        }
                    }
                }
            }
        }
    }

    pub fn is_valid_id(&self, id: &str) -> bool {
        if id.starts_with("generic:") {
            return true;
        }
        self.entities.contains_key(id)
    }

    pub fn lookup_name(&self, query: &str) -> Vec<&EntityRecord> {
        let norm = normalize_lookup(query);
        self.name_index
            .get(&norm)
            .map(|ids| {
                ids.iter()
                    .filter_map(|id| self.entities.get(id))
                    .collect()
            })
            .unwrap_or_default()
    }

    pub fn search_entities(
        &self,
        query: &str,
        kind_filter: Option<EntityKind>,
        alive_only: bool,
        hold_filter: Option<&str>,
        limit: usize,
    ) -> Vec<&EntityRecord> {
        let q = normalize_lookup(query);
        let hf = hold_filter.map(normalize_lookup);
        let mut scored: Vec<(f64, &EntityRecord)> = Vec::new();

        for ent in self.entities.values() {
            if let Some(k) = kind_filter {
                if ent.kind != k {
                    continue;
                }
            }
            if alive_only && ent.alive == Some(false) {
                continue;
            }
            if let Some(ref hq) = hf {
                let ht = ent.home_terrain_id.as_deref().unwrap_or("");
                let hr = ent.home_terrain_ru.as_deref().unwrap_or("");
                let fid = ent.faction_id.as_deref().unwrap_or("");
                if !normalize_lookup(ht).contains(hq)
                    && !normalize_lookup(hr).contains(hq)
                    && !normalize_lookup(fid).contains(hq)
                {
                    continue;
                }
            }

            let score = if q.is_empty() {
                if ent.is_unique { 0.8 } else { 0.3 }
            } else {
                let mut best = 0.0f64;
                for cand in [&ent.name_ru, &ent.name_en, &ent.editor_id, &ent.canonical_id]
                    .into_iter()
                    .chain(ent.aliases.iter())
                {
                    let cn = normalize_lookup(cand);
                    if cn.is_empty() {
                        continue;
                    }
                    if cn == q {
                        best = 1.0;
                        break;
                    } else if cn.contains(&q) {
                        best = best.max(0.85);
                    } else {
                        let sim = strsim::jaro_winkler(&q, &cn);
                        if sim >= 0.72 {
                            best = best.max(sim * 0.8);
                        }
                    }
                }
                if best == 0.0 {
                    continue;
                }
                best
            };

            let alive_bonus = if ent.alive == Some(true) { 0.05 } else { 0.0 };
            let repl_penalty = if self.stock_to_replacement.contains_key(&ent.canonical_id) {
                -0.15
            } else {
                0.0
            };
            scored.push((score + alive_bonus + repl_penalty, ent));
        }

        scored.sort_by(|a, b| {
            b.0.partial_cmp(&a.0)
                .unwrap_or(std::cmp::Ordering::Equal)
                .then_with(|| a.1.canonical_id.cmp(&b.1.canonical_id))
        });
        scored.into_iter().take(limit).map(|(_, e)| e).collect()
    }
}

pub fn normalize_lookup(s: &str) -> String {
    s.trim()
        .to_lowercase()
        .replace('ё', "е")
        .split_whitespace()
        .collect::<Vec<_>>()
        .join(" ")
}

fn push_unique(vec: &mut Vec<String>, val: String) {
    if !val.is_empty() && !vec.contains(&val) {
        vec.push(val);
    }
}

fn unquote_yaml(raw: &str) -> String {
    let t = raw.trim();
    if (t.starts_with('"') && t.ends_with('"')) || (t.starts_with('\'') && t.ends_with('\'')) {
        if t.len() >= 2 {
            return t[1..t.len() - 1].to_string();
        }
    }
    t.to_string()
}

fn titlecase_key(k: &str) -> String {
    k.split('_')
        .filter(|s| !s.is_empty())
        .map(|w| {
            let mut ch = w.chars();
            match ch.next() {
                None => String::new(),
                Some(first) => first.to_uppercase().collect::<String>() + ch.as_str(),
            }
        })
        .collect::<Vec<_>>()
        .join(" ")
}

fn edid_to_english_alias(edid: &str, kind: EntityKind) -> Option<String> {
    let trimmed = edid.trim();
    if trimmed.len() < 4 {
        return None;
    }
    let cleaned = match kind {
        EntityKind::Loc => trimmed
            .trim_start_matches("DLC1")
            .trim_start_matches("DLC2")
            .trim_start_matches("dun")
            .trim_end_matches("Location")
            .trim_end_matches("Exterior")
            .trim_end_matches("Interior")
            .trim_end_matches("01")
            .trim_end_matches("02"),
        EntityKind::Npc => trimmed
            .trim_start_matches("DLC1")
            .trim_start_matches("DLC2")
            .trim_end_matches("REF"),
        _ => return None,
    };
    if cleaned.len() < 4 || cleaned.eq_ignore_ascii_case("default") {
        return None;
    }
    // Split CamelCase cleanly ("BluePalace" -> "Blue Palace", "Bthardamz" -> "Bthardamz")
    let mut out = String::with_capacity(cleaned.len() + 6);
    let chars: Vec<char> = cleaned.chars().collect();
    for (i, &c) in chars.iter().enumerate() {
        if i > 0 && c.is_uppercase() && chars[i - 1].is_lowercase() {
            out.push(' ');
        }
        if c == '_' {
            out.push(' ');
        } else {
            out.push(c);
        }
    }
    let res = out.trim().to_string();
    if res.chars().count() >= 4 && !res.chars().all(|c| c.is_ascii_digit()) {
        Some(res)
    } else {
        None
    }
}

fn parse_csv_3cols(line: &str) -> Vec<String> {
    let mut cols = Vec::new();
    let mut cur = String::new();
    let mut in_quotes = false;
    for ch in line.chars() {
        match ch {
            '"' => in_quotes = !in_quotes,
            ',' if !in_quotes => {
                cols.push(cur.trim().to_string());
                cur.clear();
            }
            _ => cur.push(ch),
        }
    }
    cols.push(cur.trim().to_string());
    cols
}

fn load_str_map(val: Option<&Value>, dst: &mut HashMap<String, String>) {
    if let Some(obj) = val.and_then(|x| x.as_object()) {
        for (k, v) in obj {
            if let Some(s) = v.as_str() {
                dst.insert(k.clone(), s.to_string());
            }
        }
    }
}

fn compute_sources_fingerprint(game_data: &Path) -> String {
    let mut items: Vec<(String, u64, u64)> = Vec::new();
    let mut push_file = |p: &Path| {
        if let Ok(md) = fs::metadata(p) {
            let mtime = md
                .modified()
                .ok()
                .and_then(|t| t.duration_since(UNIX_EPOCH).ok())
                .map(|d| d.as_secs())
                .unwrap_or(0);
            items.push((p.to_string_lossy().to_string(), md.len(), mtime));
        }
    };

    for p in discover_plugins(game_data) {
        push_file(&p);
    }
    if let Ok(rd) = fs::read_dir(game_data) {
        for e in rd.flatten() {
            let p = e.path();
            if p.extension()
                .and_then(|s| s.to_str())
                .map(|s| s.eq_ignore_ascii_case("bsa"))
                .unwrap_or(false)
            {
                push_file(&p);
            }
        }
    }

    let project_root = game_data.parent().unwrap_or(game_data);
    let extra_files = [
        project_root.join("src/skylive/output/worldgen_snapshot.json"),
        project_root.join("src/skylive/output/stage2/bio_manifest.json"),
        game_data.join("SKSE/Plugins/SkyLive/skylive_sandbox_manifest.json"),
        game_data.join("SKSE/Plugins/SkyLive/data/world_graph.json"),
        game_data.join("SKSE/Plugins/SkyLive/data/factions.json"),
        game_data.join("SKSE/Plugins/SkyLive/data/achr_index.json"),
        game_data.join("SKSE/Plugins/SkyLive/data/dynamic_entities.json"),
        game_data.join("SKSE/Plugins/SkyLive/runtime/migrant_manifest.json"),
        game_data.join("SKSE/Plugins/SkyLive/runtime/runtime_events.jsonl"),
        game_data.join("SKSE/Plugins/SkyrimNet/overlay/knowledge/gods.sknpack"),
    ];
    for ef in &extra_files {
        push_file(ef);
    }

    for dir in [
        game_data.join("SKSE/Plugins/SkyPatcher/npc"),
        game_data.join("SKSE/Plugins/SkyrimNet/overlay/entities"),
        game_data.join("SKSE/Plugins/SkyrimNet/overlay/identity"),
    ] {
        if dir.exists() {
            for e in WalkDir::new(dir).into_iter().filter_map(|x| x.ok()) {
                if e.file_type().is_file() {
                    push_file(e.path());
                }
            }
        }
    }

    items.sort_by(|a, b| a.0.cmp(&b.0));
    let mut hasher = Sha256::new();
    hasher.update(b"lorec_world_index_v3b\n");
    for (p, sz, mt) in items {
        hasher.update(p.as_bytes());
        hasher.update(b":");
        hasher.update(sz.to_le_bytes());
        hasher.update(mt.to_le_bytes());
    }
    let _ = has_cyrillic("");
    let digest = hasher.finalize();
    digest.iter().map(|b| format!("{b:02x}")).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn builds_full_world_index_with_replacements_and_virtuals() {
        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let idx = WorldIndex::build_fresh(&data_dir, "test_fp".to_string()).unwrap();

        assert!(
            idx.entities.len() > 20_000,
            "expected >20k entities, got {}",
            idx.entities.len()
        );
        assert!(idx.entities.contains_key("npc:skyrim.esm:0x013BBD"));
        assert!(idx.entities.contains_key("npc:skylivesandbox.esp:0x00114D"));
        assert_eq!(
            idx.stock_to_replacement
                .get("npc:skyrim.esm:0x013BBD")
                .map(|s| s.as_str()),
            Some("npc:skylivesandbox.esp:0x00114D")
        );
        assert!(idx.entities.contains_key("virtual:Azura"));
        assert!(idx.entities.contains_key("virtual:Narrator"));
        assert!(idx.entities.contains_key("virtual:Player"));
        assert!(idx.entities.contains_key("loc:skyrim.esm:0x018A56") || idx.terrain_to_loc.contains_key("WhiterunLocation"));

        let wh_court = idx.hold_courts.get("WhiterunLocation").expect("Whiterun court roster");
        assert!(
            wh_court.rulers.contains(&"npc:skylivesandbox.esp:0x00114D".to_string()),
            "expected Knud Pine-Forest in Whiterun court: {:?}",
            wh_court.rulers
        );
        assert!(
            wh_court.former_deceased.contains(&"npc:skyrim.esm:0x013BBD".to_string()),
            "expected Balgruuf in former_deceased: {:?}",
            wh_court.former_deceased
        );
    }
}
