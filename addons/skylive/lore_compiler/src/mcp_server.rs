use crate::dyn_registry::DynamicRegistry;
use crate::graph_export::export_dynamic_shard;
use crate::morphology_ru::MorphologyScanner;
use crate::syntax::parse_card_text;
use crate::types::{Diagnostic, EntityKind};
use crate::validator::{
    discover_lore_files, validate_card, validate_workspace, LayerSelect,
};
use crate::world_index::WorldIndex;
use anyhow::Result;
use serde_json::{json, Value};
use std::collections::BTreeMap;
use std::fs;
use std::io::{BufRead, BufReader, Read, Write};
use std::net::{TcpListener, TcpStream};
use std::path::{Path, PathBuf};
use std::sync::{Arc, RwLock};
use std::thread;

pub struct LoreWorkspace {
    pub game_data: PathBuf,
    pub index: WorldIndex,
    pub scanner: MorphologyScanner,
}

impl LoreWorkspace {
    pub fn load(game_data: &Path, force_rebuild: bool) -> Result<Self> {
        let index = WorldIndex::load_or_build(game_data, force_rebuild)?;
        let scanner = MorphologyScanner::build(&index);
        Ok(Self {
            game_data: game_data.to_path_buf(),
            index,
            scanner,
        })
    }

    pub fn reload_dynamic(&mut self) -> Result<()> {
        self.index.reload_dynamic()?;
        self.scanner = MorphologyScanner::build(&self.index);
        Ok(())
    }
}

#[derive(Clone)]
pub struct McpDispatcher {
    pub workspace: Arc<RwLock<LoreWorkspace>>,
}

impl McpDispatcher {
    pub fn new(workspace: Arc<RwLock<LoreWorkspace>>) -> Self {
        Self { workspace }
    }

    pub fn tools_schema() -> Vec<Value> {
        vec![
            json!({
                "name": "lore_list_failing_cards",
                "description": "List prompt cards in SkyLive/SkyrimNet that currently fail compiler validation checks.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "layer": { "type": "string", "enum": ["overlay", "worldgen", "all"] },
                        "limit": { "type": "integer", "minimum": 1, "maximum": 500 },
                        "code_filter": { "type": "string" }
                    }
                }
            }),
            json!({
                "name": "lore_get_card",
                "description": "Read a character prompt card (blocks, header, tags) along with all compiler diagnostics and ranked replacement candidates.",
                "inputSchema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": { "type": "string" }
                    }
                }
            }),
            json!({
                "name": "lore_search_entities",
                "description": "Search ground-truth WorldIndex & DynamicRegistry entities by Russian/English name, EDID, or FormID.",
                "inputSchema": {
                    "type": "object",
                    "required": ["query"],
                    "properties": {
                        "query": { "type": "string" },
                        "kind": { "type": "string", "enum": ["npc", "loc", "fact", "quest", "item", "virtual", "dyn:quest", "dyn:item"] },
                        "alive_only": { "type": "boolean" },
                        "hold": { "type": "string" },
                        "limit": { "type": "integer", "minimum": 1, "maximum": 50 }
                    }
                }
            }),
            json!({
                "name": "lore_get_entity",
                "description": "Inspect full dossier of a single entity by canonical ID (status, role, hold, relationships, 4E 211 successor, aliases).",
                "inputSchema": {
                    "type": "object",
                    "required": ["id"],
                    "properties": {
                        "id": { "type": "string" }
                    }
                }
            }),
            json!({
                "name": "lore_get_hold_court",
                "description": "Return the acting 4E 211 rulers, stewards, court mages, and former/deceased 4E 201 officials for Skyrim holds.",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "hold": { "type": "string" }
                    }
                }
            }),
            json!({
                "name": "lore_check_block",
                "description": "Validate proposed card or single block text in memory without writing to disk.",
                "inputSchema": {
                    "type": "object",
                    "required": ["text"],
                    "properties": {
                        "file": { "type": "string" },
                        "block_name": { "type": "string" },
                        "owner_id": { "type": "string" },
                        "text": { "type": "string" }
                    }
                }
            }),
            json!({
                "name": "lore_apply_card_patch",
                "description": "Atomically validate and write updated blocks/header/full_text to a card file ONLY if compiler produces 0 errors.",
                "inputSchema": {
                    "type": "object",
                    "required": ["file"],
                    "properties": {
                        "file": { "type": "string" },
                        "full_text": { "type": "string" },
                        "new_owner_id": { "type": "string" },
                        "patched_blocks": {
                            "type": "object",
                            "additionalProperties": { "type": "string" }
                        }
                    }
                }
            }),
            json!({
                "name": "lore_register_dynamic_entity",
                "description": "Register a runtime dynamic quest (dyn:quest:*) or dynamic item (dyn:item:*) with grounded entity references.",
                "inputSchema": {
                    "type": "object",
                    "required": ["entity_type", "id", "name_ru"],
                    "properties": {
                        "entity_type": { "type": "string", "enum": ["quest", "item"] },
                        "id": { "type": "string" },
                        "name_ru": { "type": "string" },
                        "quest_type": { "type": "string" },
                        "status": { "type": "string" },
                        "giver_npc": { "type": "string" },
                        "target_npc": { "type": "string" },
                        "target_loc": { "type": "string" },
                        "prototype_item": { "type": "string" },
                        "owner_npc": { "type": "string" },
                        "source_quest_id": { "type": "string" },
                        "reward_gold": { "type": "integer" },
                        "note": { "type": "string" }
                    }
                }
            }),
        ]
    }

    pub fn handle_jsonrpc_value(&self, req: &Value) -> Option<Value> {
        let id = req.get("id").cloned();
        let method = req.get("method").and_then(|x| x.as_str()).unwrap_or("");
        let params = req.get("params").cloned().unwrap_or_else(|| json!({}));

        if method == "notifications/initialized" || id.is_none() && method.starts_with("notifications/") {
            return None;
        }

        let resp_body = match method {
            "initialize" => json!({
                "protocolVersion": "2024-11-05",
                "capabilities": { "tools": { "listChanged": false } },
                "serverInfo": { "name": "skylive-lorec", "version": env!("CARGO_PKG_VERSION") }
            }),
            "ping" => json!({}),
            "tools/list" => json!({ "tools": Self::tools_schema() }),
            "tools/call" => {
                let name = params.get("name").and_then(|x| x.as_str()).unwrap_or("");
                let args = params.get("arguments").cloned().unwrap_or_else(|| json!({}));
                match self.call_tool_json(name, &args) {
                    Ok(payload) => json!({
                        "content": [{ "type": "text", "text": serde_json::to_string_pretty(&payload).unwrap_or_default() }],
                        "isError": false
                    }),
                    Err(e) => json!({
                        "content": [{ "type": "text", "text": json!({"error": e.to_string()}).to_string() }],
                        "isError": true
                    }),
                }
            }
            _ => {
                return Some(json!({
                    "jsonrpc": "2.0",
                    "id": id.unwrap_or(Value::Null),
                    "error": { "code": -32601, "message": format!("Method not found: {method}") }
                }));
            }
        };

        Some(json!({
            "jsonrpc": "2.0",
            "id": id.unwrap_or(Value::Null),
            "result": resp_body
        }))
    }

    pub fn call_tool_json(&self, name: &str, args: &Value) -> Result<Value> {
        match name {
            "lore_list_failing_cards" => self.tool_list_failing_cards(args),
            "lore_get_card" => self.tool_get_card(args),
            "lore_search_entities" => self.tool_search_entities(args),
            "lore_get_entity" => self.tool_get_entity(args),
            "lore_get_hold_court" => self.tool_get_hold_court(args),
            "lore_check_block" => self.tool_check_block(args),
            "lore_apply_card_patch" => self.tool_apply_card_patch(args),
            "lore_register_dynamic_entity" => self.tool_register_dynamic_entity(args),
            _ => anyhow::bail!("Unknown MCP tool: {name}"),
        }
    }

    fn resolve_card_path(&self, raw_file: &str, ws: &LoreWorkspace) -> Result<(PathBuf, String, String)> {
        let cleaned = raw_file.trim().trim_start_matches("./");
        let direct = if Path::new(cleaned).is_absolute() {
            PathBuf::from(cleaned)
        } else {
            let p1 = ws.game_data.join(cleaned);
            if p1.exists() {
                p1
            } else {
                // Allow passing Data/... or filename
                let without_data = cleaned.strip_prefix("Data/").unwrap_or(cleaned);
                let p2 = ws.game_data.join(without_data);
                if p2.exists() {
                    p2
                } else {
                    discover_lore_files(&ws.game_data, LayerSelect::All)
                        .into_iter()
                        .find(|(_, _, rel)| rel == cleaned || rel.ends_with(&format!("/{cleaned}")))
                        .map(|(p, _, _)| p)
                        .unwrap_or(p2)
                }
            }
        };

        let canon_data = fs::canonicalize(&ws.game_data).unwrap_or_else(|_| ws.game_data.clone());
        let target_parent = direct
            .parent()
            .and_then(|p| fs::canonicalize(p).ok())
            .unwrap_or_else(|| canon_data.clone());
        if !target_parent.starts_with(canon_data.join("SKSE/Plugins/SkyrimNet"))
            && !target_parent.starts_with(canon_data.join("SKSE/Plugins/SkyLive"))
        {
            anyhow::bail!("Access denied outside SkyrimNet/SkyLive lore directories: {}", raw_file);
        }

        let rel = direct
            .strip_prefix(&ws.game_data)
            .unwrap_or(&direct)
            .to_string_lossy()
            .to_string();
        let layer = if rel.contains("overlay") {
            "overlay"
        } else {
            "worldgen"
        }
        .to_string();
        Ok((direct, rel, layer))
    }

    fn tool_list_failing_cards(&self, args: &Value) -> Result<Value> {
        let layer = LayerSelect::from_str(
            args.get("layer").and_then(|x| x.as_str()).unwrap_or("all"),
        );
        let limit = args.get("limit").and_then(|x| x.as_u64()).unwrap_or(100) as usize;
        let code_filter = args.get("code_filter").and_then(|x| x.as_str());

        let ws = self.workspace.read().unwrap();
        let diags = validate_workspace(&ws.game_data, &ws.index, &ws.scanner, layer, None);

        let mut grouped: BTreeMap<String, Vec<Diagnostic>> = BTreeMap::new();
        for d in diags {
            if let Some(cf) = code_filter {
                if !d.code.contains(cf) {
                    continue;
                }
            }
            grouped.entry(d.file.clone()).or_default().push(d);
        }

        let mut cards = Vec::new();
        for (file, errs) in grouped.into_iter().take(limit) {
            let codes: Vec<String> = errs.iter().map(|e| e.code.clone()).collect();
            cards.push(json!({
                "file": file,
                "error_count": errs.len(),
                "codes": codes,
                "first_message": errs.first().map(|e| e.message.as_str()).unwrap_or(""),
            }));
        }
        Ok(json!({
            "failing_card_count": cards.len(),
            "cards": cards,
        }))
    }

    fn tool_get_card(&self, args: &Value) -> Result<Value> {
        let file = args
            .get("file")
            .and_then(|x| x.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing `file`"))?;
        let ws = self.workspace.read().unwrap();
        let (path, rel, layer) = self.resolve_card_path(file, &ws)?;
        let raw = fs::read_to_string(&path)?;
        let card = parse_card_text(&path.to_string_lossy(), &rel, &layer, &raw);
        let diags = validate_card(&card, &ws.index, &ws.scanner);
        let mut blocks_map = serde_json::Map::new();
        for b in &card.blocks {
            blocks_map.insert(b.name.clone(), Value::String(b.content.clone()));
        }
        Ok(json!({
            "format": "v3_obj_prompt",
            "file": rel,
            "layer": layer,
            "owner_id": card.header.owner_id,
            "migrant_generation": card.header.migrant_generation,
            "raw_text": raw,
            "blocks": Value::Object(blocks_map),
            "error_count": diags.len(),
            "diagnostics": diags.iter().map(|d| d.to_json()).collect::<Vec<_>>(),
        }))
    }

    fn tool_search_entities(&self, args: &Value) -> Result<Value> {
        let query = args
            .get("query")
            .and_then(|x| x.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing `query`"))?;
        let kind = args.get("kind").and_then(|x| x.as_str()).and_then(EntityKind::from_str_tag);
        let alive_only = args.get("alive_only").and_then(|x| x.as_bool()).unwrap_or(false);
        let hold = args.get("hold").and_then(|x| x.as_str());
        let limit = args.get("limit").and_then(|x| x.as_u64()).unwrap_or(10) as usize;

        let ws = self.workspace.read().unwrap();
        let hits = ws.index.search_entities(query, kind, alive_only, hold, limit);
        let items: Vec<Value> = hits
            .into_iter()
            .map(|e| {
                json!({
                    "canonical_id": e.canonical_id,
                    "kind": e.kind.prefix(),
                    "display_name": e.display_name(),
                    "name_ru": e.name_ru,
                    "name_en": e.name_en,
                    "alive": e.alive,
                    "role": e.role,
                    "home_terrain": e.home_terrain_ru.as_deref().or(e.home_terrain_id.as_deref()),
                    "replaced_by": ws.index.stock_to_replacement.get(&e.canonical_id),
                })
            })
            .collect();
        Ok(json!({ "count": items.len(), "results": items }))
    }

    fn tool_get_entity(&self, args: &Value) -> Result<Value> {
        let id_raw = args
            .get("id")
            .and_then(|x| x.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing `id`"))?;
        let norm = crate::types::normalize_canonical_id(id_raw)
            .map(|x| x.1)
            .unwrap_or_else(|| id_raw.to_string());
        let ws = self.workspace.read().unwrap();
        let ent = ws
            .index
            .entities
            .get(&norm)
            .ok_or_else(|| anyhow::anyhow!("Entity not found: {id_raw}"))?;
        let mut obj = ent.to_json();
        if let Some(rep_id) = ws.index.stock_to_replacement.get(&norm) {
            obj["replaced_by"] = json!(rep_id);
        }
        Ok(obj)
    }

    fn tool_get_hold_court(&self, args: &Value) -> Result<Value> {
        let hold_q = args.get("hold").and_then(|x| x.as_str());
        let ws = self.workspace.read().unwrap();
        let mut courts = Vec::new();
        for hc in ws.index.hold_courts.values() {
            if let Some(hq) = hold_q {
                let qn = crate::world_index::normalize_lookup(hq);
                let matches = crate::world_index::normalize_lookup(&hc.terrain_id).contains(&qn)
                    || crate::world_index::normalize_lookup(&hc.terrain_name_ru).contains(&qn)
                    || hc
                        .faction_id
                        .as_deref()
                        .map(|f| crate::world_index::normalize_lookup(f).contains(&qn))
                        .unwrap_or(false);
                if !matches {
                    continue;
                }
            }
            let enrich = |ids: &[String]| -> Vec<Value> {
                ids.iter()
                    .filter_map(|id| ws.index.entities.get(id))
                    .map(|e| {
                        json!({
                            "canonical_id": e.canonical_id,
                            "name": e.display_name(),
                            "role": e.role,
                            "alive": e.alive,
                        })
                    })
                    .collect()
            };
            courts.push(json!({
                "terrain_id": hc.terrain_id,
                "terrain_loc_id": hc.terrain_loc_id,
                "terrain_name_ru": hc.terrain_name_ru,
                "faction_id": hc.faction_id,
                "rulers": enrich(&hc.rulers),
                "stewards": enrich(&hc.stewards),
                "court_mages": enrich(&hc.court_mages),
                "former_deceased": enrich(&hc.former_deceased),
            }));
        }
        courts.sort_by(|a, b| a["terrain_id"].as_str().cmp(&b["terrain_id"].as_str()));
        Ok(json!({ "courts": courts }))
    }

    fn tool_check_block(&self, args: &Value) -> Result<Value> {
        let text = args
            .get("text")
            .and_then(|x| x.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing `text`"))?;
        let rel = args
            .get("file")
            .and_then(|x| x.as_str())
            .unwrap_or("snippet.prompt");
        let block_name = args.get("block_name").and_then(|x| x.as_str());
        let owner_id = args.get("owner_id").and_then(|x| x.as_str());

        let wrapped = if let Some(bname) = block_name {
            let hdr = owner_id
                .map(|o| format!("{{#- SkyLive LoreObject Owner={o} -#}}\n"))
                .unwrap_or_default();
            if text.contains("{% block ") {
                format!("{hdr}{text}")
            } else {
                format!("{hdr}{{% block {bname} %}}{text}{{% endblock %}}\n")
            }
        } else if let Some(o) = owner_id {
            if !text.trim_start().starts_with("{#- SkyLive") {
                format!("{{#- SkyLive LoreObject Owner={o} -#}}\n{text}")
            } else {
                text.to_string()
            }
        } else {
            text.to_string()
        };

        let ws = self.workspace.read().unwrap();
        let layer = if rel.contains("overlay") { "overlay" } else { "worldgen" };
        let card = parse_card_text(rel, rel, layer, &wrapped);
        let diags = validate_card(&card, &ws.index, &ws.scanner);
        Ok(json!({
            "valid": diags.is_empty(),
            "error_count": diags.len(),
            "diagnostics": diags.iter().map(|d| d.to_json()).collect::<Vec<_>>(),
        }))
    }

    fn tool_apply_card_patch(&self, args: &Value) -> Result<Value> {
        let file = args
            .get("file")
            .and_then(|x| x.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing `file`"))?;
        let ws = self.workspace.read().unwrap();
        let (path, rel, layer) = self.resolve_card_path(file, &ws)?;
        let current = fs::read_to_string(&path)?;

        let mut next_text = if let Some(ft) = args.get("full_text").and_then(|x| x.as_str()) {
            ft.to_string()
        } else {
            let mut buf = current.clone();
            if let Some(patches) = args.get("patched_blocks").and_then(|x| x.as_object()) {
                for (bname, bval) in patches {
                    let Some(new_body) = bval.as_str() else {
                        continue;
                    };
                    buf = replace_block_body(&buf, bname, new_body)?;
                }
            }
            buf
        };

        if let Some(new_owner) = args.get("new_owner_id").and_then(|x| x.as_str()) {
            next_text = set_or_update_lorecard_header(&next_text, new_owner);
        }

        let card = parse_card_text(&path.to_string_lossy(), &rel, &layer, &next_text);
        let diags = validate_card(&card, &ws.index, &ws.scanner);
        if !diags.is_empty() {
            return Ok(json!({
                "committed": false,
                "file": rel,
                "error_count": diags.len(),
                "errors": diags.iter().map(|d| d.to_json()).collect::<Vec<_>>(),
            }));
        }

        let tmp = path.with_extension("prompt.tmp");
        fs::write(&tmp, &next_text)?;
        fs::rename(&tmp, &path)?;
        Ok(json!({
            "committed": true,
            "file": rel,
            "error_count": 0,
        }))
    }

    fn tool_register_dynamic_entity(&self, args: &Value) -> Result<Value> {
        let etype = args
            .get("entity_type")
            .and_then(|x| x.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing `entity_type`"))?;
        let id = args
            .get("id")
            .and_then(|x| x.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing `id`"))?;
        let name_ru = args
            .get("name_ru")
            .and_then(|x| x.as_str())
            .ok_or_else(|| anyhow::anyhow!("missing `name_ru`"))?;

        let mut ws = self.workspace.write().unwrap();
        let mut reg = DynamicRegistry::load(&ws.game_data)?;
        let registered = if etype == "quest" {
            let rec = reg.register_dynamic_quest(
                id,
                name_ru,
                args.get("quest_type").and_then(|x| x.as_str()).unwrap_or("Contract"),
                args.get("status").and_then(|x| x.as_str()).unwrap_or("Open"),
                args.get("giver_npc").and_then(|x| x.as_str()),
                args.get("target_npc").and_then(|x| x.as_str()),
                args.get("target_loc").and_then(|x| x.as_str()),
                args.get("reward_gold").and_then(|x| x.as_u64()).unwrap_or(0) as u32,
                &ws.index.entities,
            )?;
            rec.to_json()
        } else if etype == "item" {
            let rec = reg.register_dynamic_item(
                id,
                name_ru,
                args.get("prototype_item").and_then(|x| x.as_str()),
                args.get("owner_npc").and_then(|x| x.as_str()),
                args.get("target_loc").and_then(|x| x.as_str()),
                args.get("source_quest_id").and_then(|x| x.as_str()),
                args.get("note").and_then(|x| x.as_str()).unwrap_or(""),
                &ws.index.entities,
            )?;
            rec.to_json()
        } else {
            anyhow::bail!("Unsupported entity_type `{etype}`; expected `quest` or `item`");
        };

        reg.save_atomic(&ws.game_data)?;
        ws.reload_dynamic()?;
        let _ = export_dynamic_shard(&ws.game_data, &ws.index);
        Ok(json!({
            "registered": true,
            "entity": registered,
        }))
    }
}

fn strip_optional_block_wrapper<'a>(raw: &'a str, block_name: &str) -> &'a str {
    let mut s = raw;
    let open_re = regex::Regex::new(&format!(
        r"(?s)\A\s*\{{%-?\s*block\s+{}\s*-?%\}}",
        regex::escape(block_name)
    ))
    .ok();
    let close_re = regex::Regex::new(r"(?s)\{%-?\s*endblock\s*-?%\}\s*\z").ok();

    if let (Some(ore), Some(cre)) = (open_re, close_re) {
        while let Some(om) = ore.find(s) {
            let after_open = &s[om.end()..];
            if let Some(cm) = cre.find(after_open) {
                s = &after_open[..cm.start()];
            } else {
                s = after_open;
                break;
            }
        }
    }
    s
}

pub fn replace_block_body(card_text: &str, block_name: &str, new_body: &str) -> Result<String> {
    let parsed = parse_card_text("mem", "mem", "overlay", card_text);
    let Some(blk) = parsed.blocks.iter().find(|b| b.name == block_name) else {
        anyhow::bail!("Block `{block_name}` not found in card");
    };
    let clean_body = strip_optional_block_wrapper(new_body, block_name);
    let mut out = String::with_capacity(card_text.len() + clean_body.len());
    out.push_str(&card_text[..blk.body_start]);
    out.push_str(clean_body);
    out.push_str(&card_text[blk.body_end..]);
    Ok(out)
}

pub fn set_or_update_lorecard_header(card_text: &str, owner_id: &str) -> String {
    let tag = format!("{{#- SkyLive LoreObject Owner={owner_id} -#}}");
    let lines: Vec<&str> = card_text.lines().collect();
    if let Some(first) = lines.first() {
        let t = first.trim();
        if t.starts_with("{#- SkyLive LoreObject")
            || t.starts_with("{#- SkyLive LoreCard")
            || t.starts_with("{#- SkyLive LoreCompiled")
            || t.starts_with("{#- SkyLive Character")
        {
            let rest = if lines.len() > 1 {
                lines[1..].join("\n")
            } else {
                String::new()
            };
            return format!("{tag}\n{rest}\n");
        }
        if t.starts_with("{#- SkyLive Migrant") || t.starts_with("{#- SkyLive Resident") {
            let skip = if lines
                .get(1)
                .map(|l| {
                    let lt = l.trim();
                    lt.starts_with("{#- SkyLive LoreObject")
                        || lt.starts_with("{#- SkyLive LoreCard")
                        || lt.starts_with("{#- SkyLive LoreCompiled")
                })
                .unwrap_or(false)
            {
                2
            } else {
                1
            };
            let rest = if lines.len() > skip {
                lines[skip..].join("\n")
            } else {
                String::new()
            };
            return format!("{first}\n{tag}\n{rest}\n");
        }
    }
    format!("{tag}\n\n{card_text}")
}

pub fn serve_stdio(dispatcher: &McpDispatcher) -> Result<()> {
    let stdin = std::io::stdin();
    let stdout = std::io::stdout();
    let mut out = stdout.lock();
    for line_res in stdin.lock().lines() {
        let line = line_res?;
        let trimmed = line.trim();
        if trimmed.is_empty() {
            continue;
        }
        let Ok(req) = serde_json::from_str::<Value>(trimmed) else {
            let err = json!({
                "jsonrpc": "2.0",
                "id": Value::Null,
                "error": { "code": -32700, "message": "Parse error" }
            });
            writeln!(out, "{err}")?;
            out.flush()?;
            continue;
        };
        if let Some(resp) = dispatcher.handle_jsonrpc_value(&req) {
            writeln!(out, "{resp}")?;
            out.flush()?;
        }
    }
    Ok(())
}

pub fn serve_http(dispatcher: McpDispatcher, addr: &str) -> Result<()> {
    let listener = TcpListener::bind(addr)?;
    eprintln!("[skylive-lorec] MCP Streamable HTTP listening on http://{addr}/mcp");
    for stream in listener.incoming() {
        let Ok(stream) = stream else { continue };
        let disp = dispatcher.clone();
        thread::spawn(move || {
            let _ = handle_http_conn(stream, &disp);
        });
    }
    Ok(())
}

fn handle_http_conn(mut stream: TcpStream, dispatcher: &McpDispatcher) -> Result<()> {
    let mut reader = BufReader::new(stream.try_clone()?);
    let mut req_line = String::new();
    if reader.read_line(&mut req_line)? == 0 {
        return Ok(());
    }
    let parts: Vec<&str> = req_line.split_whitespace().collect();
    if parts.len() < 2 {
        return Ok(());
    }
    let method = parts[0];
    let path = parts[1];

    let mut content_len = 0usize;
    loop {
        let mut hline = String::new();
        if reader.read_line(&mut hline)? == 0 || hline == "\r\n" || hline == "\n" {
            break;
        }
        if let Some((k, v)) = hline.split_once(':') {
            if k.trim().eq_ignore_ascii_case("content-length") {
                content_len = v.trim().parse::<usize>().unwrap_or(0);
            }
        }
    }

    if method == "GET" && path == "/health" {
        let ent_cnt = dispatcher.workspace.read().unwrap().index.entities.len();
        let body = json!({ "status": "ok", "entities": ent_cnt }).to_string();
        return write_http_json(&mut stream, 200, &body);
    }

    if method != "POST" || !path.starts_with("/mcp") {
        return write_http_json(&mut stream, 404, r#"{"error":"not_found"}"#);
    }

    let mut body_buf = vec![0u8; content_len];
    reader.read_exact(&mut body_buf)?;
    let req: Value = serde_json::from_slice(&body_buf)?;
    if let Some(resp) = dispatcher.handle_jsonrpc_value(&req) {
        write_http_json(&mut stream, 200, &resp.to_string())
    } else {
        let msg = "HTTP/1.1 202 Accepted\r\nContent-Length: 0\r\nConnection: close\r\n\r\n";
        stream.write_all(msg.as_bytes())?;
        Ok(())
    }
}

fn write_http_json(stream: &mut TcpStream, status: u16, body: &str) -> Result<()> {
    let reason = if status == 200 { "OK" } else { "Not Found" };
    let hdr = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n",
        body.len()
    );
    stream.write_all(hdr.as_bytes())?;
    stream.write_all(body.as_bytes())?;
    stream.flush()?;
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::graph_export::export_world_graph;

    #[test]
    fn mcp_all_eight_tools_and_atomic_write_guard() {
        let tmp = std::env::temp_dir().join("skylive_lorec_mcp_test");
        let _ = fs::remove_dir_all(&tmp);
        let sn_chars = tmp.join("SKSE/Plugins/SkyrimNet/overlay/prompts/characters");
        fs::create_dir_all(&sn_chars).unwrap();

        let real_data = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let mut idx = WorldIndex::load_or_build(&real_data, false).unwrap();
        idx.game_data = tmp.clone();
        export_world_graph(&tmp, &idx, None).unwrap();

        let card_path = sn_chars.join("test_card.prompt");
        let initial = "{#- SkyLive LoreObject Owner=npc:skyrim.esm:0x013BBA -#}\n{% block summary %}Несуществующий {{ render_template(\"obj\\\\ref\", {\"id\": \"npc:skyrim.esm:0x999999\"}) }} в Вайтране.{% endblock %}\n";
        fs::write(&card_path, initial).unwrap();
        let scanner = MorphologyScanner::build(&idx);
        let ws = Arc::new(RwLock::new(LoreWorkspace {
            game_data: tmp.clone(),
            index: idx,
            scanner,
        }));
        let mcp = McpDispatcher::new(ws);

        // 1. initialize + tools/list (8 tools)
        let list_resp = mcp
            .handle_jsonrpc_value(&json!({"jsonrpc":"2.0","id":1,"method":"tools/list"}))
            .unwrap();
        assert_eq!(list_resp["result"]["tools"].as_array().unwrap().len(), 8);

        // 2. lore_list_failing_cards
        let failing = mcp.call_tool_json("lore_list_failing_cards", &json!({"layer":"overlay"})).unwrap();
        assert_eq!(failing["failing_card_count"].as_u64().unwrap(), 1);

        // 3. lore_get_card
        let gcard = mcp.call_tool_json("lore_get_card", &json!({"file":"SKSE/Plugins/SkyrimNet/overlay/prompts/characters/test_card.prompt"})).unwrap();
        assert!(gcard["error_count"].as_u64().unwrap() >= 1);

        // 4. lore_search_entities
        let search = mcp.call_tool_json("lore_search_entities", &json!({"query":"Кнуд Сосновый Бор","kind":"npc"})).unwrap();
        assert!(search["count"].as_u64().unwrap() >= 1);

        // 5. lore_get_entity
        let ent = mcp.call_tool_json("lore_get_entity", &json!({"id":"npc:skylivesandbox.esp:0x00114D"})).unwrap();
        assert_eq!(ent["name_ru"].as_str(), Some("Кнуд Сосновый Бор"));

        // 6. lore_get_hold_court
        let court = mcp.call_tool_json("lore_get_hold_court", &json!({"hold":"Вайтран"})).unwrap();
        assert_eq!(court["courts"].as_array().unwrap().len(), 1);

        // 7. lore_check_block (rejects unlinked Вайтран)
        let chk_bad = mcp.call_tool_json("lore_check_block", &json!({
            "owner_id": "npc:skyrim.esm:0x013BBA",
            "block_name": "summary",
            "text": "Живёт в Рифтене."
        })).unwrap();
        assert!(!chk_bad["valid"].as_bool().unwrap());

        // 8. lore_apply_card_patch refuses commit when errors remain!
        let bad_patch = mcp.call_tool_json("lore_apply_card_patch", &json!({
            "file": "SKSE/Plugins/SkyrimNet/overlay/prompts/characters/test_card.prompt",
            "patched_blocks": {
                "summary": "Поручение от Рифтена без тега."
            }
        })).unwrap();
        assert_eq!(bad_patch["committed"].as_bool(), Some(false));
        assert_eq!(fs::read_to_string(&card_path).unwrap(), initial);

        // 9. lore_register_dynamic_entity + valid commit!
        let dyn_reg = mcp.call_tool_json("lore_register_dynamic_entity", &json!({
            "entity_type": "quest",
            "id": "dyn_audit_q1",
            "name_ru": "Пробный динамический заказ",
            "giver_npc": "npc:skylivesandbox.esp:0x00114A",
            "reward_gold": 150
        })).unwrap();
        assert_eq!(dyn_reg["registered"].as_bool(), Some(true));

        let ok_patch = mcp.call_tool_json("lore_apply_card_patch", &json!({
            "file": "SKSE/Plugins/SkyrimNet/overlay/prompts/characters/test_card.prompt",
            "patched_blocks": {
                "summary": "{% block summary %}Служит в {{ render_template(\"obj\\\\ref\", {\"id\": \"loc:skyrim.esm:0x018A56\", \"case\": \"pre\"}) }} по делу {{ render_template(\"obj\\\\ref\", {\"id\": \"dyn:quest:dyn_audit_q1\", \"case\": \"gen\"}) }} {{ render_template(\"obj\\\\quest\", {\"id\": \"dyn:quest:dyn_audit_q1\"}) }}.{% endblock %}"
            }
        })).unwrap();
        assert_eq!(ok_patch["committed"].as_bool(), Some(true));
        assert_eq!(ok_patch["error_count"].as_u64(), Some(0));
        let final_text = fs::read_to_string(&card_path).unwrap();
        assert!(!final_text.contains("{% block summary %}{% block summary %}"));
        assert!(!final_text.contains("{% endblock %}{% endblock %}"));
        let dyn_shard = fs::read_to_string(tmp.join("SKSE/Plugins/SkyLive/world/dynamic.json")).unwrap();
        assert!(dyn_shard.contains("dyn:quest:dyn_audit_q1"), "{dyn_shard}");

        let _ = fs::remove_dir_all(&tmp);
    }

    #[test]
    fn mcp_v3_patch_enforces_zero_legacy_comments_and_hydrates_world_shards() {
        let tmp = std::env::temp_dir().join("skylive_lorec_mcp_v3_mode_test");
        let _ = fs::remove_dir_all(&tmp);
        let chars_dir = tmp.join("SKSE/Plugins/SkyrimNet/overlay/prompts/characters");
        fs::create_dir_all(&chars_dir).unwrap();
        let card_path = chars_dir.join("test_card.prompt");
        let initial_v3 = concat!(
            "{#- SkyLive LoreObject Owner=npc:skyrim.esm:0x013264 -#}\n\n",
            "{% block summary %}Служит в {{ render_template(\"obj\\\\ref\", {\"id\": \"loc:skyrim.esm:0x018A5A\", \"case\": \"pre\"}) }}.{% endblock %}\n",
            "{% block relationships %}\n{{ render_template(\"obj\\\\rel\", {\"to\": \"npc:skyrim.esm:0x01326A\", \"relation\": \"наниматель\", \"tense\": \"past\"}) }}\n{% endblock %}\n"
        );
        fs::write(&card_path, initial_v3).unwrap();

        let real_data = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let mut idx = WorldIndex::load_or_build(&real_data, false).unwrap();
        idx.game_data = tmp.clone();
        export_world_graph(&tmp, &idx, None).unwrap();
        let scanner = MorphologyScanner::build(&idx);
        let ws = Arc::new(RwLock::new(LoreWorkspace {
            game_data: tmp.clone(),
            index: idx,
            scanner,
        }));
        let mcp = McpDispatcher::new(ws);

        let legacy_bad = mcp.call_tool_json("lore_apply_card_patch", &json!({
            "file": "SKSE/Plugins/SkyrimNet/overlay/prompts/characters/test_card.prompt",
            "patched_blocks": {
                "summary": "Поехал в Вайтран {# loc:skyrim.esm:0x018A56 #}."
            }
        })).unwrap();
        assert_eq!(legacy_bad["committed"].as_bool(), Some(false));

        let ok_patch = mcp.call_tool_json("lore_apply_card_patch", &json!({
            "file": "SKSE/Plugins/SkyrimNet/overlay/prompts/characters/test_card.prompt",
            "patched_blocks": {
                "summary": "{{ render_template(\"obj\\\\npc_summary\", {\"id\": \"npc:skyrim.esm:0x013264\"}) }} Слышал о {{ render_template(\"obj\\\\ref\", {\"id\": \"loc:skyrim.esm:0x018A56\", \"case\": \"pre\"}) }}."
            }
        })).unwrap();
        assert_eq!(ok_patch["committed"].as_bool(), Some(true));
        let txt = fs::read_to_string(&card_path).unwrap();
        assert!(txt.contains("obj\\\\npc_summary"));
        assert!(!txt.contains("{# npc:"));

        let _ = fs::remove_dir_all(&tmp);
    }
}
