use serde_json::{json, Value};
use std::fmt;

/// Supported canonical entity domains tracked by `skylive-lorec`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum EntityKind {
    Npc,
    Loc,
    Fact,
    Quest,
    Item,
    Virtual,
    DynQuest,
    DynItem,
    Generic,
}

impl EntityKind {
    pub fn prefix(self) -> &'static str {
        match self {
            Self::Npc => "npc",
            Self::Loc => "loc",
            Self::Fact => "fact",
            Self::Quest => "quest",
            Self::Item => "item",
            Self::Virtual => "virtual",
            Self::DynQuest => "dyn:quest",
            Self::DynItem => "dyn:item",
            Self::Generic => "generic",
        }
    }

    pub fn from_str_tag(s: &str) -> Option<Self> {
        match s.trim().to_ascii_lowercase().as_str() {
            "npc" => Some(Self::Npc),
            "loc" => Some(Self::Loc),
            "fact" => Some(Self::Fact),
            "quest" => Some(Self::Quest),
            "item" => Some(Self::Item),
            "virtual" => Some(Self::Virtual),
            "dyn:quest" => Some(Self::DynQuest),
            "dyn:item" => Some(Self::DynItem),
            "generic" => Some(Self::Generic),
            _ => None,
        }
    }

    pub fn label_ru(self) -> &'static str {
        match self {
            Self::Npc => "персонаж",
            Self::Loc => "локация",
            Self::Fact => "фракция",
            Self::Quest => "квест",
            Self::Item => "предмет",
            Self::Virtual => "виртуальная сущность",
            Self::DynQuest => "динамический квест",
            Self::DynItem => "динамический предмет",
            Self::Generic => "обобщённый шаблон",
        }
    }
}

impl fmt::Display for EntityKind {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        f.write_str(self.prefix())
    }
}

/// Normalize plugin filenames so `SkyLiveSandbox.esp`, `skylive_sandbox.esp`, and `skylivesandbox.esp`
/// resolve to one identical lowercase canonical key.
pub fn canonicalize_plugin(plugin: &str) -> String {
    let lower = plugin.trim().to_ascii_lowercase();
    match lower.as_str() {
        "skylive_sandbox.esp" | "skylive_sandbox" | "skylivesandbox" => {
            "skylivesandbox.esp".to_string()
        }
        other => other.to_string(),
    }
}

/// Format a canonical entity ID (`<kind>:<ns>:<0xXXXXXX>` or `<kind>:<name>`).
pub fn normalize_canonical_id(raw: &str) -> Option<(EntityKind, String)> {
    let trimmed = raw.trim();
    if trimmed.is_empty() {
        return None;
    }

    if let Some(rest) = strip_prefix_ci(trimmed, "dyn:quest:") {
        let slug = rest.trim();
        if slug.is_empty() {
            return None;
        }
        return Some((EntityKind::DynQuest, format!("dyn:quest:{slug}")));
    }
    if let Some(rest) = strip_prefix_ci(trimmed, "dyn:item:") {
        let slug = rest.trim();
        if slug.is_empty() {
            return None;
        }
        return Some((EntityKind::DynItem, format!("dyn:item:{slug}")));
    }
    if let Some(rest) = strip_prefix_ci(trimmed, "virtual:") {
        let name = rest.trim();
        if name.is_empty() {
            return None;
        }
        return Some((EntityKind::Virtual, format!("virtual:{name}")));
    }
    if let Some(rest) = strip_prefix_ci(trimmed, "generic:") {
        let stem = rest.trim().to_ascii_lowercase();
        if stem.is_empty() {
            return None;
        }
        return Some((EntityKind::Generic, format!("generic:{stem}")));
    }

    let (kind_str, rest) = trimmed.split_once(':')?;
    let kind = EntityKind::from_str_tag(kind_str)?;
    let (ns_raw, id_raw) = rest.split_once(':')?;
    let ns_lower = ns_raw.trim().to_ascii_lowercase();
    let id_trim = id_raw.trim();

    if ns_lower == "skylive" {
        if id_trim.is_empty() {
            return None;
        }
        return Some((kind, format!("{}:skylive:{}", kind.prefix(), id_trim)));
    }

    let plugin = canonicalize_plugin(&ns_lower);
    let hex_part = id_trim
        .strip_prefix("0x")
        .or_else(|| id_trim.strip_prefix("0X"))
        .unwrap_or(id_trim);
    if hex_part.is_empty() || hex_part.len() > 8 || !hex_part.chars().all(|c| c.is_ascii_hexdigit())
    {
        return None;
    }
    let val = u32::from_str_radix(hex_part, 16).ok()? & 0x00FF_FFFF;
    Some((kind, format!("{}:{}:0x{:06X}", kind.prefix(), plugin, val)))
}

fn strip_prefix_ci<'a>(s: &'a str, prefix: &str) -> Option<&'a str> {
    if s.len() < prefix.len() {
        return None;
    }
    let head = s.get(..prefix.len())?;
    if head.eq_ignore_ascii_case(prefix) {
        Some(&s[prefix.len()..])
    } else {
        None
    }
}

/// Format `<plugin>:0x<6_HEX>` -> normalized plugin-local key `<plugin>:<6_HEX>` (for SkyLive bridge compat).
pub fn plugin_form_key(plugin: &str, local_form_id: u32) -> String {
    format!("{}:0x{:06X}", canonicalize_plugin(plugin), local_form_id & 0x00FF_FFFF)
}

#[derive(Debug, Clone)]
pub struct DeathInfo {
    pub death_date_ru: String,
    pub killer_desc_ru: String,
    pub killer_uid: u64,
}

#[derive(Debug, Clone)]
pub struct NpcRelationship {
    pub kind: String,
    pub target_uid: u64,
    pub target_id: Option<String>,
}

#[derive(Debug, Clone)]
pub struct EntityRecord {
    pub canonical_id: String,
    pub kind: EntityKind,
    pub record_type: String,
    pub plugin: String,
    pub form_id_local: u32,
    pub achr_ref_ids: Vec<String>,
    pub editor_id: String,
    pub name_ru: String,
    pub name_en: String,
    pub aliases: Vec<String>,
    pub is_unique: bool,
    pub alive: Option<bool>,
    pub role: Option<String>,
    pub gender: Option<String>,
    pub race: Option<String>,
    pub level: Option<u32>,
    pub gold: Option<u32>,
    pub home_terrain_id: Option<String>,
    pub home_terrain_ru: Option<String>,
    pub current_terrain_id: Option<String>,
    pub faction_id: Option<String>,
    pub faction_ids: Vec<String>,
    pub uid: Option<u64>,
    pub is_migrant: bool,
    pub migrant_generation: Option<u32>,
    pub death_info: Option<DeathInfo>,
    pub relationships: Vec<NpcRelationship>,
    pub prompt_file_hint: Option<String>,
}

impl EntityRecord {
    pub fn display_name(&self) -> &str {
        if !self.name_ru.is_empty() {
            &self.name_ru
        } else if !self.name_en.is_empty() {
            &self.name_en
        } else if !self.editor_id.is_empty() {
            &self.editor_id
        } else {
            &self.canonical_id
        }
    }

    pub fn to_json(&self) -> Value {
        json!({
            "canonical_id": self.canonical_id,
            "kind": self.kind.prefix(),
            "record_type": self.record_type,
            "plugin": self.plugin,
            "form_id_local": format!("0x{:06X}", self.form_id_local),
            "achr_ref_ids": self.achr_ref_ids,
            "editor_id": self.editor_id,
            "name_ru": self.name_ru,
            "name_en": self.name_en,
            "aliases": self.aliases,
            "is_unique": self.is_unique,
            "alive": self.alive,
            "role": self.role,
            "gender": self.gender,
            "race": self.race,
            "level": self.level,
            "gold": self.gold,
            "home_terrain_id": self.home_terrain_id,
            "home_terrain_ru": self.home_terrain_ru,
            "current_terrain_id": self.current_terrain_id,
            "faction_id": self.faction_id,
            "faction_ids": self.faction_ids,
            "uid": self.uid,
            "is_migrant": self.is_migrant,
            "migrant_generation": self.migrant_generation,
            "death_info": self.death_info.as_ref().map(|d| json!({
                "death_date_ru": d.death_date_ru,
                "killer_desc_ru": d.killer_desc_ru,
                "killer_uid": d.killer_uid,
            })),
            "relationships": self.relationships.iter().map(|r| json!({
                "kind": r.kind,
                "target_uid": r.target_uid,
                "target_id": r.target_id,
            })).collect::<Vec<_>>(),
            "prompt_file_hint": self.prompt_file_hint,
        })
    }

    pub fn from_json(v: &Value) -> Option<Self> {
        let canonical_id = v.get("canonical_id")?.as_str()?.to_string();
        let kind_s = v.get("kind")?.as_str()?;
        let kind = EntityKind::from_str_tag(kind_s)?;
        let fid_s = v.get("form_id_local").and_then(|x| x.as_str()).unwrap_or("0x0");
        let fid = u32::from_str_radix(fid_s.trim_start_matches("0x"), 16).unwrap_or(0);
        Some(Self {
            canonical_id,
            kind,
            record_type: v.get("record_type").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            plugin: v.get("plugin").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            form_id_local: fid,
            achr_ref_ids: json_str_vec(v.get("achr_ref_ids")),
            editor_id: v.get("editor_id").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            name_ru: v.get("name_ru").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            name_en: v.get("name_en").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            aliases: json_str_vec(v.get("aliases")),
            is_unique: v.get("is_unique").and_then(|x| x.as_bool()).unwrap_or(false),
            alive: v.get("alive").and_then(|x| x.as_bool()),
            role: v.get("role").and_then(|x| x.as_str()).map(|s| s.to_string()),
            gender: v.get("gender").and_then(|x| x.as_str()).map(|s| s.to_string()),
            race: v.get("race").and_then(|x| x.as_str()).map(|s| s.to_string()),
            level: v.get("level").and_then(|x| x.as_u64()).map(|n| n as u32),
            gold: v.get("gold").and_then(|x| x.as_u64()).map(|n| n as u32),
            home_terrain_id: v.get("home_terrain_id").and_then(|x| x.as_str()).map(|s| s.to_string()),
            home_terrain_ru: v.get("home_terrain_ru").and_then(|x| x.as_str()).map(|s| s.to_string()),
            current_terrain_id: v.get("current_terrain_id").and_then(|x| x.as_str()).map(|s| s.to_string()),
            faction_id: v.get("faction_id").and_then(|x| x.as_str()).map(|s| s.to_string()),
            faction_ids: json_str_vec(v.get("faction_ids")),
            uid: v.get("uid").and_then(|x| x.as_u64()),
            is_migrant: v.get("is_migrant").and_then(|x| x.as_bool()).unwrap_or(false),
            migrant_generation: v.get("migrant_generation").and_then(|x| x.as_u64()).map(|n| n as u32),
            death_info: v.get("death_info").and_then(|d| {
                if d.is_null() {
                    None
                } else {
                    Some(DeathInfo {
                        death_date_ru: d.get("death_date_ru").and_then(|x| x.as_str()).unwrap_or("").to_string(),
                        killer_desc_ru: d.get("killer_desc_ru").and_then(|x| x.as_str()).unwrap_or("").to_string(),
                        killer_uid: d.get("killer_uid").and_then(|x| x.as_u64()).unwrap_or(0),
                    })
                }
            }),
            relationships: v
                .get("relationships")
                .and_then(|x| x.as_array())
                .map(|arr| {
                    arr.iter()
                        .map(|r| NpcRelationship {
                            kind: r.get("kind").and_then(|x| x.as_str()).unwrap_or("").to_string(),
                            target_uid: r.get("target_uid").and_then(|x| x.as_u64()).unwrap_or(0),
                            target_id: r.get("target_id").and_then(|x| x.as_str()).map(|s| s.to_string()),
                        })
                        .collect()
                })
                .unwrap_or_default(),
            prompt_file_hint: v.get("prompt_file_hint").and_then(|x| x.as_str()).map(|s| s.to_string()),
        })
    }
}

fn json_str_vec(v: Option<&Value>) -> Vec<String> {
    v.and_then(|x| x.as_array())
        .map(|arr| arr.iter().filter_map(|i| i.as_str().map(|s| s.to_string())).collect())
        .unwrap_or_default()
}

#[derive(Debug, Clone)]
pub struct HoldCourtRoster {
    pub terrain_id: String,
    pub terrain_loc_id: String,
    pub terrain_name_ru: String,
    pub faction_id: Option<String>,
    pub rulers: Vec<String>,
    pub stewards: Vec<String>,
    pub court_mages: Vec<String>,
    pub former_deceased: Vec<String>,
}

impl HoldCourtRoster {
    pub fn to_json(&self) -> Value {
        json!({
            "terrain_id": self.terrain_id,
            "terrain_loc_id": self.terrain_loc_id,
            "terrain_name_ru": self.terrain_name_ru,
            "faction_id": self.faction_id,
            "rulers": self.rulers,
            "stewards": self.stewards,
            "court_mages": self.court_mages,
            "former_deceased": self.former_deceased,
        })
    }

    pub fn from_json(v: &Value) -> Option<Self> {
        Some(Self {
            terrain_id: v.get("terrain_id")?.as_str()?.to_string(),
            terrain_loc_id: v.get("terrain_loc_id").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            terrain_name_ru: v.get("terrain_name_ru").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            faction_id: v.get("faction_id").and_then(|x| x.as_str()).map(|s| s.to_string()),
            rulers: json_str_vec(v.get("rulers")),
            stewards: json_str_vec(v.get("stewards")),
            court_mages: json_str_vec(v.get("court_mages")),
            former_deceased: json_str_vec(v.get("former_deceased")),
        })
    }
}

#[derive(Debug, Clone)]
pub struct DynamicQuestRecord {
    pub id: String,
    pub title_ru: String,
    pub quest_type: String,
    pub status: String,
    pub giver_npc: Option<String>,
    pub target_npc: Option<String>,
    pub target_loc: Option<String>,
    pub issuer_loc: Option<String>,
    pub participant_npcs: Vec<String>,
    pub reward_gold: u32,
    pub reward_items: Vec<String>,
    pub source: String,
    pub updated_at: String,
}

impl DynamicQuestRecord {
    pub fn to_json(&self) -> Value {
        json!({
            "id": self.id,
            "title_ru": self.title_ru,
            "quest_type": self.quest_type,
            "status": self.status,
            "giver_npc": self.giver_npc,
            "target_npc": self.target_npc,
            "target_loc": self.target_loc,
            "issuer_loc": self.issuer_loc,
            "participant_npcs": self.participant_npcs,
            "reward_gold": self.reward_gold,
            "reward_items": self.reward_items,
            "source": self.source,
            "updated_at": self.updated_at,
        })
    }

    pub fn from_json(v: &Value) -> Option<Self> {
        Some(Self {
            id: v.get("id")?.as_str()?.to_string(),
            title_ru: v.get("title_ru").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            quest_type: v.get("quest_type").and_then(|x| x.as_str()).unwrap_or("Contract").to_string(),
            status: v.get("status").and_then(|x| x.as_str()).unwrap_or("Open").to_string(),
            giver_npc: v.get("giver_npc").and_then(|x| x.as_str()).map(|s| s.to_string()),
            target_npc: v.get("target_npc").and_then(|x| x.as_str()).map(|s| s.to_string()),
            target_loc: v.get("target_loc").and_then(|x| x.as_str()).map(|s| s.to_string()),
            issuer_loc: v.get("issuer_loc").and_then(|x| x.as_str()).map(|s| s.to_string()),
            participant_npcs: json_str_vec(v.get("participant_npcs")),
            reward_gold: v.get("reward_gold").and_then(|x| x.as_u64()).unwrap_or(0) as u32,
            reward_items: json_str_vec(v.get("reward_items")),
            source: v.get("source").and_then(|x| x.as_str()).unwrap_or("manual").to_string(),
            updated_at: v.get("updated_at").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        })
    }
}

#[derive(Debug, Clone)]
pub struct DynamicItemRecord {
    pub id: String,
    pub name_ru: String,
    pub prototype_item_id: Option<String>,
    pub owner_npc_id: Option<String>,
    pub location_id: Option<String>,
    pub source_quest_id: Option<String>,
    pub note: String,
    pub updated_at: String,
}

impl DynamicItemRecord {
    pub fn to_json(&self) -> Value {
        json!({
            "id": self.id,
            "name_ru": self.name_ru,
            "prototype_item_id": self.prototype_item_id,
            "owner_npc_id": self.owner_npc_id,
            "location_id": self.location_id,
            "source_quest_id": self.source_quest_id,
            "note": self.note,
            "updated_at": self.updated_at,
        })
    }

    pub fn from_json(v: &Value) -> Option<Self> {
        Some(Self {
            id: v.get("id")?.as_str()?.to_string(),
            name_ru: v.get("name_ru").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            prototype_item_id: v.get("prototype_item_id").and_then(|x| x.as_str()).map(|s| s.to_string()),
            owner_npc_id: v.get("owner_npc_id").and_then(|x| x.as_str()).map(|s| s.to_string()),
            location_id: v.get("location_id").and_then(|x| x.as_str()).map(|s| s.to_string()),
            source_quest_id: v.get("source_quest_id").and_then(|x| x.as_str()).map(|s| s.to_string()),
            note: v.get("note").and_then(|x| x.as_str()).unwrap_or("").to_string(),
            updated_at: v.get("updated_at").and_then(|x| x.as_str()).unwrap_or("").to_string(),
        })
    }
}

#[derive(Debug, Clone)]
pub struct LoreTag {
    pub raw_comment: String,
    pub raw_id: String,
    pub kind: EntityKind,
    pub canonical_id: String,
    pub is_past: bool,
    pub line: usize,
    pub start_byte: usize,
    pub end_byte: usize,
    pub preceding_text: String,
}

#[derive(Debug, Clone)]
pub struct ObjCall {
    pub template: String,
    pub raw_call: String,
    pub target_id: Option<String>,
    pub raw_target: String,
    pub expected_kind: Option<EntityKind>,
    pub case: Option<String>,
    pub part: Option<String>,
    pub lang: Option<String>,
    pub relation: Option<String>,
    pub is_past: bool,
    pub valid_json: bool,
    pub line: usize,
    pub start_byte: usize,
    pub end_byte: usize,
}

#[derive(Debug, Clone)]
pub struct CardHeaderMeta {
    pub owner_id: Option<String>,
    pub form_key: Option<String>,
    pub name_ru: Option<String>,
    pub alive: Option<bool>,
    pub source: Option<String>,
    pub migrant_generation: Option<u32>,
    pub is_lore_card_header: bool,
    pub is_obj_card_header: bool,
    pub header_line_end: usize,
}

#[derive(Debug, Clone)]
pub struct PromptBlock {
    pub name: String,
    pub content: String,
    pub start_line: usize,
    pub full_start: usize,
    pub full_end: usize,
    pub body_start: usize,
    pub body_end: usize,
}

#[derive(Debug, Clone)]
pub struct PromptCard {
    pub path: String,
    pub rel_path: String,
    pub layer: String,
    pub raw_text: String,
    pub header: CardHeaderMeta,
    pub blocks: Vec<PromptBlock>,
    pub tags: Vec<LoreTag>,
    pub obj_calls: Vec<ObjCall>,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Severity {
    Error,
    Warning,
}

impl Severity {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Error => "error",
            Self::Warning => "warning",
        }
    }
}

#[derive(Debug, Clone)]
pub struct CandidateMatch {
    pub canonical_id: String,
    pub display_name: String,
    pub role: Option<String>,
    pub home_terrain: Option<String>,
    pub alive: Option<bool>,
    pub score: f64,
    pub reason: String,
}

impl CandidateMatch {
    pub fn to_json(&self) -> Value {
        json!({
            "canonical_id": self.canonical_id,
            "display_name": self.display_name,
            "role": self.role,
            "home_terrain": self.home_terrain,
            "alive": self.alive,
            "score": (self.score * 1000.0).round() / 1000.0,
            "reason": self.reason,
        })
    }
}

#[derive(Debug, Clone)]
pub struct Diagnostic {
    pub code: String,
    pub severity: Severity,
    pub file: String,
    pub block: String,
    pub line: usize,
    pub span_text: String,
    pub message: String,
    pub candidates: Vec<CandidateMatch>,
}

impl Diagnostic {
    pub fn to_json(&self) -> Value {
        json!({
            "code": self.code,
            "severity": self.severity.as_str(),
            "file": self.file,
            "block": self.block,
            "line": self.line,
            "span_text": self.span_text,
            "message": self.message,
            "candidates": self.candidates.iter().map(|c| c.to_json()).collect::<Vec<_>>(),
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn canonical_id_normalizes_plugin_and_hex() {
        let (k, id) = normalize_canonical_id("npc:skylive_sandbox.esp:801").unwrap();
        assert_eq!(k, EntityKind::Npc);
        assert_eq!(id, "npc:skylivesandbox.esp:0x000801");

        let (k2, id2) = normalize_canonical_id("LOC:Skyrim.esm:0x1a2b").unwrap();
        assert_eq!(k2, EntityKind::Loc);
        assert_eq!(id2, "loc:skyrim.esm:0x001A2B");

        let (k3, id3) = normalize_canonical_id("dyn:quest:wt_19").unwrap();
        assert_eq!(k3, EntityKind::DynQuest);
        assert_eq!(id3, "dyn:quest:wt_19");

        let (k4, id4) = normalize_canonical_id("generic:afflicted_generic").unwrap();
        assert_eq!(k4, EntityKind::Generic);
        assert_eq!(id4, "generic:afflicted_generic");
    }
}
