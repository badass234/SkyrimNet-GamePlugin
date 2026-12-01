use crate::candidates::{rank_candidates, CandidateQuery};
use crate::morphology_ru::{mask_inja_markup, MorphologyScanner};
use crate::syntax::{check_inja_syntax_balance, parse_card_file, parse_card_text};
use crate::types::{CandidateMatch, Diagnostic, EntityKind, PromptCard, Severity};
use crate::world_index::{normalize_lookup, WorldIndex};
use rayon::prelude::*;
use regex::Regex;
use serde_json::Value;
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use walkdir::WalkDir;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum LayerSelect {
    Overlay,
    Worldgen,
    All,
}

impl LayerSelect {
    pub fn from_str(s: &str) -> Self {
        match s.trim().to_ascii_lowercase().as_str() {
            "overlay" => Self::Overlay,
            "worldgen" => Self::Worldgen,
            _ => Self::All,
        }
    }
}

pub fn discover_lore_files(game_data: &Path, layer: LayerSelect) -> Vec<(PathBuf, String, String)> {
    let mut files = Vec::new();
    let sn_root = game_data.join("SKSE/Plugins/SkyrimNet");

    if matches!(layer, LayerSelect::Overlay | LayerSelect::All) {
        let ov_chars = sn_root.join("overlay/prompts/characters");
        if ov_chars.exists() {
            for e in WalkDir::new(&ov_chars).into_iter().filter_map(|x| x.ok()) {
                if e.file_type().is_file()
                    && e.path().extension().and_then(|s| s.to_str()) == Some("prompt")
                {
                    let rel = e
                        .path()
                        .strip_prefix(game_data)
                        .unwrap_or(e.path())
                        .to_string_lossy()
                        .to_string();
                    files.push((e.into_path(), "overlay".to_string(), rel));
                }
            }
        }
    }

    if matches!(layer, LayerSelect::Worldgen | LayerSelect::All) {
        let wg_root = sn_root.join("library/skylive.worldgen/prompts");
        for sub in [
            wg_root.join("characters"),
            wg_root.join("submodules/character_bio/0135_skylive_world_context.prompt"),
            wg_root.join("submodules/character_bio/0136_skylive_live_rumors.prompt"),
        ] {
            if sub.is_file() {
                let rel = sub
                    .strip_prefix(game_data)
                    .unwrap_or(&sub)
                    .to_string_lossy()
                    .to_string();
                files.push((sub, "worldgen".to_string(), rel));
            } else if sub.is_dir() {
                for e in WalkDir::new(&sub).into_iter().filter_map(|x| x.ok()) {
                    if e.file_type().is_file()
                        && e.path().extension().and_then(|s| s.to_str()) == Some("prompt")
                    {
                        let rel = e
                            .path()
                            .strip_prefix(game_data)
                            .unwrap_or(e.path())
                            .to_string_lossy()
                            .to_string();
                        files.push((e.into_path(), "worldgen".to_string(), rel));
                    }
                }
            }
        }
    }

    files.sort_by(|a, b| a.2.cmp(&b.2));
    files
}

pub fn validate_workspace(
    game_data: &Path,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    layer: LayerSelect,
    single_file: Option<&Path>,
) -> Vec<Diagnostic> {
    let mut diags: Vec<Diagnostic> = if let Some(sf) = single_file {
        let layer_name = if sf.to_string_lossy().contains("overlay") {
            "overlay"
        } else {
            "worldgen"
        };
        let rel = sf
            .strip_prefix(game_data)
            .unwrap_or(sf)
            .to_string_lossy()
            .to_string();
        match parse_card_file(sf, layer_name, &rel) {
            Ok(card) => validate_card(&card, index, scanner),
            Err(e) => vec![Diagnostic {
                code: "E001_MISSING_OWNER".to_string(),
                severity: Severity::Error,
                file: rel,
                block: "__file__".to_string(),
                line: 1,
                span_text: String::new(),
                message: format!("Failed to read card file: {e}"),
                candidates: vec![],
            }],
        }
    } else {
        let targets = discover_lore_files(game_data, layer);
        targets
            .par_iter()
            .flat_map(|(path, lyr, rel)| match parse_card_file(path, lyr, rel) {
                Ok(card) => validate_card(&card, index, scanner),
                Err(_) => Vec::new(),
            })
            .collect()
    };

    if single_file.is_none() && !matches!(layer, LayerSelect::Overlay) {
        diags.extend(validate_dynamic_registry(index));
    }

    if single_file.is_none() {
        diags.extend(validate_world_shards(game_data, layer));
    }

    diags
}

pub fn validate_world_shards(game_data: &Path, layer: LayerSelect) -> Vec<Diagnostic> {
    let mut diags = Vec::new();
    let wdir = crate::graph_export::world_dir(game_data);
    let shard_files = ["npcs.json", "locs.json", "factions.json", "quests.json", "items.json", "dynamic.json"];

    let mut all_ids: HashSet<String> = HashSet::new();
    let mut missing_shards = Vec::new();
    for sf in shard_files {
        let p = wdir.join(sf);
        if !p.is_file() {
            missing_shards.push(sf);
            continue;
        }
        match fs::read_to_string(&p) {
            Ok(txt) => match serde_json::from_str::<Value>(&txt) {
                Ok(Value::Object(map)) => {
                    for k in map.keys() {
                        all_ids.insert(k.clone());
                    }
                }
                Ok(_) => diags.push(Diagnostic {
                    code: "E_GRAPH_DANGLING_EDGE".to_string(),
                    severity: Severity::Error,
                    file: format!("SKSE/Plugins/SkyLive/world/{sf}"),
                    block: "__graph__".to_string(),
                    line: 1,
                    span_text: sf.to_string(),
                    message: format!("Шард `{sf}` не является JSON-объектом"),
                    candidates: vec![],
                }),
                Err(e) => diags.push(Diagnostic {
                    code: "E_GRAPH_DANGLING_EDGE".to_string(),
                    severity: Severity::Error,
                    file: format!("SKSE/Plugins/SkyLive/world/{sf}"),
                    block: "__graph__".to_string(),
                    line: 1,
                    span_text: sf.to_string(),
                    message: format!("Повреждённый JSON в `{sf}`: {e}"),
                    candidates: vec![],
                }),
            },
            Err(e) => diags.push(Diagnostic {
                code: "E_GRAPH_DANGLING_EDGE".to_string(),
                severity: Severity::Error,
                file: format!("SKSE/Plugins/SkyLive/world/{sf}"),
                block: "__graph__".to_string(),
                line: 1,
                span_text: sf.to_string(),
                message: format!("Ошибка чтения шарда `{sf}`: {e}"),
                candidates: vec![],
            }),
        }
    }

    if !missing_shards.is_empty() {
        diags.push(Diagnostic {
            code: "E_GRAPH_DANGLING_EDGE".to_string(),
            severity: Severity::Error,
            file: "SKSE/Plugins/SkyLive/world/manifest.json".to_string(),
            block: "__graph__".to_string(),
            line: 1,
            span_text: missing_shards.join(", "),
            message: format!(
                "Отсутствуют шарды графа объектов `{}` — выполните `skylive-lorec build-graph`",
                missing_shards.join(", ")
            ),
            candidates: vec![],
        });
        return diags;
    }

    // Ensure every ID used in `.prompt` files is present in exported `world/*.json`
    for (path, lyr, rel) in discover_lore_files(game_data, layer) {
        let Ok(card) = parse_card_file(&path, &lyr, &rel) else {
            continue;
        };
        if let Some(ref oid) = card.header.owner_id {
            if !all_ids.contains(oid) {
                diags.push(Diagnostic {
                    code: "E_GRAPH_DANGLING_EDGE".to_string(),
                    severity: Severity::Error,
                    file: rel.clone(),
                    block: "__header__".to_string(),
                    line: 1,
                    span_text: oid.clone(),
                    message: format!(
                        "Владелец `{oid}` отсутствует в шардах `SKSE/Plugins/SkyLive/world/*.json` (пересоберите `build-graph`)"
                    ),
                    candidates: vec![],
                });
            }
        }
        for call in &card.obj_calls {
            if let Some(ref tid) = call.target_id {
                if !all_ids.contains(tid) {
                    diags.push(Diagnostic {
                        code: "E_GRAPH_DANGLING_EDGE".to_string(),
                        severity: Severity::Error,
                        file: rel.clone(),
                        block: block_for_offset(&card, call.start_byte),
                        line: call.line,
                        span_text: tid.clone(),
                        message: format!(
                            "Ссылка на объект `{tid}` отсутствует в шардах `SKSE/Plugins/SkyLive/world/*.json`"
                        ),
                        candidates: vec![],
                    });
                }
            }
        }
    }

    diags
}

pub fn validate_dynamic_registry(index: &WorldIndex) -> Vec<Diagnostic> {
    let mut diags = Vec::new();
    let file = "SKSE/Plugins/SkyLive/data/dynamic_entities.json".to_string();

    for q in index.dyn_registry.quests.values() {
        for (role_lbl, npc_opt) in [("giver_npc", &q.giver_npc), ("target_npc", &q.target_npc)] {
            if let Some(nid) = npc_opt {
                match index.entities.get(nid) {
                    None => {
                        diags.push(Diagnostic {
                            code: "E401_QUEST_CHAIN_INVALID".to_string(),
                            severity: Severity::Error,
                            file: file.clone(),
                            block: q.id.clone(),
                            line: 1,
                            span_text: nid.clone(),
                            message: format!(
                                "Динамический квест {} ({role_lbl}) ссылается на несуществующего NPC {nid}",
                                q.id
                            ),
                            candidates: rank_candidates(
                                index,
                                &CandidateQuery {
                                    query_name: q.title_ru.clone(),
                                    target_kind: Some(EntityKind::Npc),
                                    require_alive: true,
                                    ..Default::default()
                                },
                                5,
                            ),
                        });
                    }
                    Some(ent)
                        if ent.alive == Some(false) || index.stock_to_replacement.contains_key(nid) =>
                    {
                        diags.push(Diagnostic {
                            code: "E401_QUEST_CHAIN_INVALID".to_string(),
                            severity: Severity::Error,
                            file: file.clone(),
                            block: q.id.clone(),
                            line: 1,
                            span_text: nid.clone(),
                            message: format!(
                                "Динамический квест {} ({role_lbl}) указывает на погибшего/выбывшего NPC {} ({nid})",
                                q.id,
                                ent.display_name()
                            ),
                            candidates: rank_candidates(
                                index,
                                &CandidateQuery {
                                    query_name: ent.display_name().to_string(),
                                    target_kind: Some(EntityKind::Npc),
                                    expected_role: ent.role.clone(),
                                    expected_hold_terrain: ent.home_terrain_id.clone(),
                                    expected_faction: ent.faction_id.clone(),
                                    require_alive: true,
                                    dead_or_replaced_id: Some(nid.clone()),
                                },
                                5,
                            ),
                        });
                    }
                    _ => {}
                }
            }
        }
        if let Some(tloc) = &q.target_loc {
            if !index.entities.contains_key(tloc) {
                diags.push(Diagnostic {
                    code: "E401_QUEST_CHAIN_INVALID".to_string(),
                    severity: Severity::Error,
                    file: file.clone(),
                    block: q.id.clone(),
                    line: 1,
                    span_text: tloc.clone(),
                    message: format!(
                        "Динамический квест {} ссылается на несуществующую локацию {tloc}",
                        q.id
                    ),
                    candidates: vec![],
                });
            }
        }
    }
    diags
}

pub fn validate_raw_snippet(
    rel_path: &str,
    layer: &str,
    raw_text: &str,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
) -> Vec<Diagnostic> {
    let card = parse_card_text(rel_path, rel_path, layer, raw_text);
    validate_card(&card, index, scanner)
}

pub fn validate_card(
    card: &PromptCard,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
) -> Vec<Diagnostic> {
    let mut diags = Vec::new();
    let is_submodule = card.rel_path.contains("submodules/");
    let fname_lower = Path::new(&card.rel_path)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let is_generic = fname_lower.ends_with("_generic.prompt")
        || card
            .header
            .owner_id
            .as_deref()
            .map(|o| o.starts_with("generic:"))
            .unwrap_or(false);

    // 1. E001_MISSING_OWNER & enforce LoreObject header on character cards
    let mut owner_names_norm: HashSet<String> = HashSet::new();
    let mut resolved_owner_id: Option<&str> = None;

    if !is_submodule {
        match &card.header.owner_id {
            None => {
                let cands = suggest_owner_for_filename(&card.rel_path, index);
                diags.push(Diagnostic {
                    code: "E001_MISSING_OWNER".to_string(),
                    severity: Severity::Error,
                    file: card.rel_path.clone(),
                    block: "__header__".to_string(),
                    line: 1,
                    span_text: String::new(),
                    message: format!(
                        "Карточка {} не содержит заголовок `{{# - SkyLive LoreObject Owner=<id> -#}}`",
                        card.rel_path
                    ),
                    candidates: cands,
                });
            }
            Some(oid) => {
                if !index.is_valid_id(oid) {
                    let cands = suggest_owner_for_filename(&card.rel_path, index);
                    diags.push(Diagnostic {
                        code: "E001_MISSING_OWNER".to_string(),
                        severity: Severity::Error,
                        file: card.rel_path.clone(),
                        block: "__header__".to_string(),
                        line: 1,
                        span_text: oid.clone(),
                        message: format!(
                            "Заголовок Owner=`{oid}` в карточке {} не найден в WorldIndex",
                            card.rel_path
                        ),
                        candidates: cands,
                    });
                } else {
                    resolved_owner_id = Some(oid.as_str());
                    owner_names_norm = collect_owner_names(resolved_owner_id, index);
                    if !card.header.is_obj_card_header {
                        diags.push(Diagnostic {
                            code: "E001_MISSING_OWNER".to_string(),
                            severity: Severity::Error,
                            file: card.rel_path.clone(),
                            block: "__header__".to_string(),
                            line: 1,
                            span_text: oid.clone(),
                            message: format!(
                                "Карточка {} использует устаревший заголовок вместо `{{#- SkyLive LoreObject Owner={oid} -#}}`",
                                card.rel_path
                            ),
                            candidates: vec![],
                        });
                    }
                }
            }
        }
    }

    // 2. E303_STALE_MIGRANT_GEN
    if let (Some(oid), Some(card_gen)) = (resolved_owner_id, card.header.migrant_generation) {
        if let Some(ent) = index.entities.get(oid) {
            if let Some(live_gen) = ent.migrant_generation {
                if live_gen != card_gen {
                    diags.push(Diagnostic {
                        code: "E303_STALE_MIGRANT_GEN".to_string(),
                        severity: Severity::Error,
                        file: card.rel_path.clone(),
                        block: "__header__".to_string(),
                        line: 1,
                        span_text: format!("Gen={card_gen}"),
                        message: format!(
                            "Устаревшее поколение мигранта для {oid}: в карточке Gen={card_gen}, в живом мире Gen={live_gen} ({})",
                            ent.display_name()
                        ),
                        candidates: vec![CandidateMatch {
                            canonical_id: ent.canonical_id.clone(),
                            display_name: ent.display_name().to_string(),
                            role: ent.role.clone(),
                            home_terrain: ent.home_terrain_ru.clone(),
                            alive: ent.alive,
                            score: 1.0,
                            reason: format!("актуальный мигрант Gen={live_gen}"),
                        }],
                    });
                }
            }
        }
    }

    // 3. Reject legacy {# npc:... #} inline comments strictly
    for tag in &card.tags {
        let block_name = block_for_offset(card, tag.start_byte);
        diags.push(Diagnostic {
            code: "E_LEGACY_COMMENT".to_string(),
            severity: Severity::Error,
            file: card.rel_path.clone(),
            block: block_name,
            line: tag.line,
            span_text: tag.raw_comment.clone(),
            message: format!(
                "Устаревший inline-комментарий `{}` запрещён в v3; замените на `{{{{ render_template(\"obj\\\\ref\", {{\"id\": \"{}\"}}) }}}}`",
                tag.raw_comment, tag.canonical_id
            ),
            candidates: vec![],
        });
    }

    // 4. Inja block/control-flow balance check
    for (line, msg) in check_inja_syntax_balance(&card.raw_text) {
        diags.push(Diagnostic {
            code: "E_OBJ_SYNTAX".to_string(),
            severity: Severity::Error,
            file: card.rel_path.clone(),
            block: "__file__".to_string(),
            line,
            span_text: line_at(&card.raw_text, line).trim().to_string(),
            message: msg,
            candidates: vec![],
        });
    }

    let owner_is_retired_or_dead = resolved_owner_id
        .and_then(|oid| index.entities.get(oid))
        .map(|ent| ent.alive == Some(false) || index.stock_to_replacement.contains_key(&ent.canonical_id))
        .unwrap_or(false);

    // 5. Validate all {{ render_template("obj\\...", {...}) }} calls
    for call in &card.obj_calls {
        let block_name = block_for_offset(card, call.start_byte);
        let valid_tpl = matches!(
            call.template.as_str(),
            "ref" | "rel" | "npc_summary" | "npc_occupation" | "npc_relationships" | "quest"
        );
        if !valid_tpl {
            diags.push(Diagnostic {
                code: "E_OBJ_SYNTAX".to_string(),
                severity: Severity::Error,
                file: card.rel_path.clone(),
                block: block_name,
                line: call.line,
                span_text: call.raw_call.clone(),
                message: format!("Неизвестный объектный шаблон `obj\\{}`", call.template),
                candidates: vec![],
            });
            continue;
        }
        if !call.valid_json || call.raw_target.is_empty() {
            diags.push(Diagnostic {
                code: "E_OBJ_SYNTAX".to_string(),
                severity: Severity::Error,
                file: card.rel_path.clone(),
                block: block_name,
                line: call.line,
                span_text: call.raw_call.clone(),
                message: format!(
                    "Некорректный JSON или отсутствует ключ `{}` в вызове `obj\\{}`",
                    if call.template == "rel" { "to" } else { "id" },
                    call.template
                ),
                candidates: vec![],
            });
            continue;
        }
        if call.template == "rel" && call.relation.as_deref().unwrap_or("").is_empty() {
            diags.push(Diagnostic {
                code: "E_OBJ_SYNTAX".to_string(),
                severity: Severity::Error,
                file: card.rel_path.clone(),
                block: block_name,
                line: call.line,
                span_text: call.raw_call.clone(),
                message: "В вызове `obj\\rel` отсутствует непустой ключ `relation`".to_string(),
                candidates: vec![],
            });
            continue;
        }

        let Some(ref cid) = call.target_id else {
            let err_code = if matches!(
                call.expected_kind,
                Some(EntityKind::Quest | EntityKind::DynQuest | EntityKind::DynItem)
            ) {
                "E401_QUEST_CHAIN_INVALID"
            } else {
                "E101_DANGLING_ID"
            };
            diags.push(Diagnostic {
                code: err_code.to_string(),
                severity: Severity::Error,
                file: card.rel_path.clone(),
                block: block_name,
                line: call.line,
                span_text: call.raw_call.clone(),
                message: format!("Невалидный формат ID `{}`", call.raw_target),
                candidates: vec![],
            });
            continue;
        };

        if cid.starts_with("generic:") {
            continue;
        }

        let Some(ent) = index.entities.get(cid) else {
            // Check wrong-prefix E102_KIND_MISMATCH before E101
            let mut alt_hit = None;
            if let (Some(ek), Some((_, rest))) = (call.expected_kind, cid.split_once(':')) {
                for alt_p in ["npc", "loc", "fact", "quest", "item"] {
                    if alt_p != ek.prefix() {
                        let cand = format!("{alt_p}:{rest}");
                        if let Some(ae) = index.entities.get(&cand) {
                            alt_hit = Some(ae);
                            break;
                        }
                    }
                }
            }
            if let Some(ae) = alt_hit {
                diags.push(Diagnostic {
                    code: "E102_KIND_MISMATCH".to_string(),
                    severity: Severity::Error,
                    file: card.rel_path.clone(),
                    block: block_name,
                    line: call.line,
                    span_text: call.raw_call.clone(),
                    message: format!(
                        "Несовпадение типа ID `{cid}`: ожидается `{}` ({})",
                        ae.kind.prefix(),
                        ae.canonical_id
                    ),
                    candidates: vec![CandidateMatch {
                        canonical_id: ae.canonical_id.clone(),
                        display_name: ae.display_name().to_string(),
                        role: ae.role.clone(),
                        home_terrain: ae.home_terrain_ru.clone(),
                        alive: ae.alive,
                        score: 1.0,
                        reason: format!("правильный тип `{}`", ae.kind.prefix()),
                    }],
                });
                continue;
            }

            let err_code = if matches!(
                call.expected_kind,
                Some(EntityKind::Quest | EntityKind::DynQuest | EntityKind::DynItem)
            ) {
                "E401_QUEST_CHAIN_INVALID"
            } else {
                "E101_DANGLING_ID"
            };
            diags.push(Diagnostic {
                code: err_code.to_string(),
                severity: Severity::Error,
                file: card.rel_path.clone(),
                block: block_name,
                line: call.line,
                span_text: call.raw_call.clone(),
                message: format!(
                    "Объектная ссылка `{cid}` не существует в WorldIndex/DynamicRegistry"
                ),
                candidates: rank_candidates(
                    index,
                    &CandidateQuery {
                        query_name: call.raw_target.clone(),
                        target_kind: call.expected_kind,
                        require_alive: call.expected_kind == Some(EntityKind::Npc) && !call.is_past,
                        ..Default::default()
                    },
                    5,
                ),
            });
            continue;
        };

        // Check dead/retired 4E 201 NPC targets in active context (obj\ref / obj\rel / obj\quest)
        if matches!(call.template.as_str(), "ref" | "rel" | "quest")
            && ent.kind == EntityKind::Npc
            && !call.is_past
        {
            let is_owner_self = resolved_owner_id == Some(ent.canonical_id.as_str());
            let line_txt = line_at(&card.raw_text, call.line);
            let exempt_past_ctx = (is_submodule && is_historical_line(line_txt))
                || (owner_is_retired_or_dead && (is_owner_self || block_name == "relationships" || is_historical_line(line_txt)))
                || (!is_submodule && is_owner_self && block_name == "summary" && is_historical_line(line_txt));

            if !exempt_past_ctx {
                if ent.alive == Some(false) {
                    diags.push(Diagnostic {
                        code: "E301_DEAD_NPC_ACTIVE".to_string(),
                        severity: Severity::Error,
                        file: card.rel_path.clone(),
                        block: block_name.clone(),
                        line: call.line,
                        span_text: call.raw_call.clone(),
                        message: format!(
                            "Персонаж {} ({}) погиб в 4Э 211; укажите `\"tense\": \"past\"` или замените на живого преемника",
                            ent.display_name(),
                            ent.canonical_id
                        ),
                        candidates: rank_candidates(
                            index,
                            &CandidateQuery {
                                query_name: ent.display_name().to_string(),
                                target_kind: Some(EntityKind::Npc),
                                expected_role: ent.role.clone(),
                                expected_hold_terrain: ent.home_terrain_id.clone(),
                                expected_faction: ent.faction_id.clone(),
                                require_alive: true,
                                dead_or_replaced_id: Some(ent.canonical_id.clone()),
                            },
                            5,
                        ),
                    });
                } else if let Some(rep_id) = index.stock_to_replacement.get(&ent.canonical_id) {
                    let rep_name = index
                        .entities
                        .get(rep_id)
                        .map(|e| e.display_name())
                        .unwrap_or(rep_id);
                    diags.push(Diagnostic {
                        code: "E302_ROLE_OFFICE_MISMATCH".to_string(),
                        severity: Severity::Error,
                        file: card.rel_path.clone(),
                        block: block_name.clone(),
                        line: call.line,
                        span_text: call.raw_call.clone(),
                        message: format!(
                            "Упомянут ушедший персонаж 4Э 201 {} ({}) без `\"tense\": \"past\"`; в 4Э 211 его место занимает {} ({rep_id})",
                            ent.display_name(),
                            ent.canonical_id,
                            rep_name
                        ),
                        candidates: rank_candidates(
                            index,
                            &CandidateQuery {
                                query_name: ent.display_name().to_string(),
                                target_kind: Some(EntityKind::Npc),
                                expected_role: ent.role.clone(),
                                expected_hold_terrain: ent.home_terrain_id.clone(),
                                expected_faction: ent.faction_id.clone(),
                                require_alive: true,
                                dead_or_replaced_id: Some(ent.canonical_id.clone()),
                            },
                            5,
                        ),
                    });
                }
            }
        }
    }

    // 6. Strict per-block E201_UNBOUND_ENTITY & E202_HALLUCINATED_ACTOR scan
    for block in &card.blocks {
        let masked = mask_inja_markup(&block.content);
        let skip_owner = is_generic
            || resolved_owner_id
                .map(|o| o.starts_with("generic:"))
                .unwrap_or(true);
        let unlinked = scanner.find_unlinked_with_mask_opts(
            &block.content,
            &masked,
            resolved_owner_id,
            &owner_names_norm,
            is_generic,
            skip_owner,
            false,
        );
        for um in unlinked {
            let line_in_file = block.start_line + um.line - 1;
            let primary = &um.hits[0];
            let err_code = if matches!(
                primary.kind,
                EntityKind::Quest | EntityKind::DynQuest | EntityKind::DynItem
            ) {
                "E401_QUEST_CHAIN_INVALID"
            } else {
                "E201_UNBOUND_ENTITY"
            };
            diags.push(Diagnostic {
                code: err_code.to_string(),
                severity: Severity::Error,
                file: card.rel_path.clone(),
                block: block.name.clone(),
                line: line_in_file,
                span_text: um.span_text.clone(),
                message: format!(
                    "Голое упоминание сущности `{}` без объектного вызова `{{{{ render_template(\"obj\\\\ref\", ...) }}}}`",
                    um.span_text
                ),
                candidates: um
                    .hits
                    .iter()
                    .filter_map(|h| index.entities.get(&h.canonical_id))
                    .map(|e| CandidateMatch {
                        canonical_id: e.canonical_id.clone(),
                        display_name: e.display_name().to_string(),
                        role: e.role.clone(),
                        home_terrain: e.home_terrain_ru.clone().or_else(|| e.home_terrain_id.clone()),
                        alive: e.alive,
                        score: 0.95,
                        reason: format!("объект ({})", e.kind.label_ru()),
                    })
                    .take(5)
                    .collect(),
            });
        }

        diags.extend(check_hallucinated_actors_in_block(
            card,
            block,
            index,
            &owner_names_norm,
        ));
    }

    // 7. Static dead/retired owner active-text contradiction check
    if let Some(oid) = resolved_owner_id {
        if let Some(owner_ent) = index.entities.get(oid) {
            let plain_body = blank_masked(&card.raw_text, &mask_inja_markup(&card.raw_text));
            if owner_ent.alive == Some(false) && plain_body.contains("Живёт и действует на") {
                diags.push(Diagnostic {
                    code: "E301_DEAD_NPC_ACTIVE".to_string(),
                    severity: Severity::Error,
                    file: card.rel_path.clone(),
                    block: "summary".to_string(),
                    line: 1,
                    span_text: "Живёт и действует".to_string(),
                    message: format!(
                        "Карточка {} утверждает, что {} живёт и действует, но NPC погиб по состоянию 4Э 211",
                        card.rel_path,
                        owner_ent.display_name()
                    ),
                    candidates: vec![],
                });
            } else if owner_is_retired_or_dead
                && plain_body.contains("Живёт и действует на")
                && index.stock_to_replacement.contains_key(oid)
            {
                let rep_id = &index.stock_to_replacement[oid];
                let rep_ent = index.entities.get(rep_id);
                diags.push(Diagnostic {
                    code: "E302_ROLE_OFFICE_MISMATCH".to_string(),
                    severity: Severity::Error,
                    file: card.rel_path.clone(),
                    block: "summary".to_string(),
                    line: 1,
                    span_text: owner_ent.display_name().to_string(),
                    message: format!(
                        "Персонаж {} ({oid}) ушёл со сцены до 4Э 211 (заменён на {} ({rep_id})), но карточка описывает активную службу в 4Э 211",
                        owner_ent.display_name(),
                        rep_ent.map(|e| e.display_name()).unwrap_or(rep_id)
                    ),
                    candidates: rep_ent
                        .map(|e| {
                            vec![CandidateMatch {
                                canonical_id: e.canonical_id.clone(),
                                display_name: e.display_name().to_string(),
                                role: e.role.clone(),
                                home_terrain: e.home_terrain_ru.clone(),
                                alive: e.alive,
                                score: 1.0,
                                reason: "действующий преемник 4Э 211".to_string(),
                            }]
                        })
                        .unwrap_or_default(),
                });
            }
        }
    }

    diags
}

fn blank_masked(text: &str, masked: &[bool]) -> String {
    let mut out = String::with_capacity(text.len());
    for (i, ch) in text.char_indices() {
        if masked.get(i).copied().unwrap_or(false) {
            if ch == '\n' {
                out.push('\n');
            } else {
                out.push(' ');
            }
        } else {
            out.push(ch);
        }
    }
    out
}

pub(crate) fn collect_owner_names(owner_id: Option<&str>, index: &WorldIndex) -> HashSet<String> {
    let mut owner_names_norm = HashSet::new();
    let Some(oid) = owner_id else {
        return owner_names_norm;
    };
    if let Some(owner_ent) = index.entities.get(oid) {
        for n in [&owner_ent.name_ru, &owner_ent.name_en, &owner_ent.editor_id]
            .into_iter()
            .chain(owner_ent.aliases.iter())
        {
            let nn = normalize_lookup(n);
            if !nn.is_empty() {
                for form in crate::morphology_ru::generate_surface_forms(&nn, owner_ent.kind) {
                    owner_names_norm.insert(form);
                }
                owner_names_norm.insert(nn);
            }
        }
        for tok in normalize_lookup(owner_ent.display_name()).split_whitespace() {
            if tok.chars().count() >= 4 {
                for form in crate::morphology_ru::inflect_ru_word(tok) {
                    owner_names_norm.insert(form);
                }
            }
        }
    }
    owner_names_norm
}

pub(crate) fn suggest_owner_for_filename(rel_path: &str, index: &WorldIndex) -> Vec<CandidateMatch> {
    let fname = Path::new(rel_path)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let fname_prompt = if fname.ends_with(".lore") {
        format!("{}.prompt", fname.trim_end_matches(".lore"))
    } else {
        fname.clone()
    };
    if let Some(id) = index.prompt_file_to_id.get(&fname_prompt) {
        if let Some(ent) = index.entities.get(id) {
            return vec![CandidateMatch {
                canonical_id: ent.canonical_id.clone(),
                display_name: ent.display_name().to_string(),
                role: ent.role.clone(),
                home_terrain: ent.home_terrain_ru.clone(),
                alive: ent.alive,
                score: 1.0,
                reason: "точное совпадение по имени файла / manifest".to_string(),
            }];
        }
    }
    let stem = fname.trim_end_matches(".prompt").trim_end_matches(".lore");
    let query = stem.replace('_', " ");
    rank_candidates(
        index,
        &CandidateQuery {
            query_name: query,
            target_kind: None,
            ..Default::default()
        },
        5,
    )
}

fn check_hallucinated_actors_in_block(
    card: &PromptCard,
    block: &crate::types::PromptBlock,
    index: &WorldIndex,
    owner_names_norm: &HashSet<String>,
) -> Vec<Diagnostic> {
    let mut diags = Vec::new();
    if block.name != "relationships" && block.name != "summary" {
        return diags;
    }

    let rel_line_re = Regex::new(
        r"(?m)^\s*-\s+\*{0,2}([А-ЯЁA-Z][А-ЯЁа-яёA-Za-z'\-]+(?:\s+[А-ЯЁA-Z][А-ЯЁа-яёA-Za-z'\-]+){0,2})\*{0,2}\s*(?:\(|\{|[:—])",
    )
    .unwrap();
    let office_re = Regex::new(
        r"\b(?:[Яя]рл|[Уу]правител[ья]|[Сс]тюард|[Пп]ридворн(?:ый|ого)\s+[Мм]аг(?:а)?|[Jj]arl|[Ss]teward)\s+([А-ЯЁA-Z][А-ЯЁа-яёA-Za-z'\-]+(?:\s+[А-ЯЁA-Z][А-ЯЁа-яёA-Za-z'\-]+)?)",
    )
    .unwrap();

    for (line_idx, raw_line) in block.content.lines().enumerate() {
        let masked = mask_inja_markup(raw_line);
        let plain = blank_masked(raw_line, &masked);
        let file_line = block.start_line + line_idx;

        if block.name == "relationships" {
            let trimmed_raw = raw_line.trim_start();
            // Pure obj\rel / obj\npc_relationships line is fully bound
            if trimmed_raw.starts_with("{{ render_template(\"obj\\\\rel\"")
                || trimmed_raw.starts_with("{{ render_template(\"obj\\\\npc_relationships\"")
                || trimmed_raw.starts_with("{{ render_template(\"obj/rel\"")
            {
                continue;
            }
            let subj_prefix = trimmed_raw
                .split(':')
                .next()
                .unwrap_or(trimmed_raw)
                .split('(')
                .next()
                .unwrap_or(trimmed_raw);
            if subj_prefix.contains("render_template(\"obj\\\\")
                || subj_prefix.contains("render_template(\"obj/")
            {
                continue;
            }
            if let Some(caps) = rel_line_re.captures(&plain) {
                let candidate = caps.get(1).map(|m| m.as_str().trim()).unwrap_or("");
                if !candidate.is_empty()
                    && !looks_like_generic_rel_heading(candidate)
                    && !owner_names_norm.contains(&normalize_lookup(candidate))
                    && !resolves_in_index(candidate, index)
                {
                    diags.push(Diagnostic {
                        code: "E202_HALLUCINATED_ACTOR".to_string(),
                        severity: Severity::Error,
                        file: card.rel_path.clone(),
                        block: block.name.clone(),
                        line: file_line,
                        span_text: candidate.to_string(),
                        message: format!(
                            "Упомянут неизвестный персонаж `{candidate}` без записи в WorldIndex/Virtual"
                        ),
                        candidates: rank_candidates(
                            index,
                            &CandidateQuery {
                                query_name: candidate.to_string(),
                                target_kind: Some(EntityKind::Npc),
                                require_alive: true,
                                ..Default::default()
                            },
                            5,
                        ),
                    });
                }
            }
        }

        for caps in office_re.captures_iter(&plain) {
            let candidate = caps.get(1).map(|m| m.as_str().trim()).unwrap_or("");
            if candidate.len() >= 4
                && !looks_like_generic_rel_heading(candidate)
                && !owner_names_norm.contains(&normalize_lookup(candidate))
                && !resolves_in_index(candidate, index)
            {
                diags.push(Diagnostic {
                    code: "E202_HALLUCINATED_ACTOR".to_string(),
                    severity: Severity::Error,
                    file: card.rel_path.clone(),
                    block: block.name.clone(),
                    line: file_line,
                    span_text: candidate.to_string(),
                    message: format!(
                        "Несуществующий носитель титула/должности `{candidate}` отсутствует в базе NPC"
                    ),
                    candidates: rank_candidates(
                        index,
                        &CandidateQuery {
                            query_name: candidate.to_string(),
                            target_kind: Some(EntityKind::Npc),
                            require_alive: true,
                            ..Default::default()
                        },
                        5,
                    ),
                });
            }
        }
    }

    diags
}

pub(crate) fn looks_like_generic_rel_heading(name: &str) -> bool {
    let n = normalize_lookup(name);
    let words: Vec<&str> = n.split_whitespace().collect();
    if words.is_empty() {
        return true;
    }
    if matches!(
        n.as_str(),
        "жители"
            | "община"
            | "стража"
            | "путник"
            | "путники"
            | "смертные"
            | "последователи"
            | "даэдрические принцессы"
            | "девять богов"
            | "боги"
            | "игрок"
            | "драконорожденный"
            | "клиенты"
            | "горожане"
            | "соседи"
            | "друзья"
            | "враги"
            | "союзники"
            | "семья"
            | "родители"
            | "просители"
            | "торговцы"
            | "караванщики"
            | "незнакомцы"
            | "чужаки"
            | "кредитор"
            | "ученики"
            | "братья"
            | "сестры"
            | "отец"
            | "мать"
            | "сын"
            | "дочь"
            | "брат"
            | "сестра"
            | "муж"
            | "жена"
            | "девять богинь"
            | "первозданная пустота"
            | "купцы"
            | "двор"
            | "круг"
            | "тан"
            | "ярл"
            | "jarl"
            | "brother"
            | "sister"
            | "father"
            | "mother"
            | "son"
            | "daughter"
            | "family"
            | "parents"
            | "friends"
            | "allies"
            | "enemies"
            | "outsiders"
            | "mortal"
            | "mortals"
            | "dragonborn"
            | "player"
            | "strangers"
            | "customers"
            | "clients"
            | "travelers"
            | "travellers"
            | "locals"
            | "residents"
            | "villagers"
            | "citizens"
            | "guards"
            | "merchants"
            | "adventurers"
            | "followers"
            | "acolytes"
            | "initiates"
            | "supplicants"
            | "worshippers"
            | "cultists"
            | "victims"
            | "intruder"
            | "intruders"
            | "afflicted"
            | "peryite"
            | "orchendor"
    ) {
        return true;
    }
    if matches!(
        words[0],
        "жители"
            | "горожане"
            | "воины"
            | "стража"
            | "последователи"
            | "жрецы"
            | "местные"
            | "прочие"
            | "другие"
            | "купцы"
            | "двор"
            | "all"
            | "any"
            | "fellow"
            | "other"
            | "local"
            | "city"
            | "hold"
            | "the"
            | "dwemer"
            | "daedric"
            | "thieves"
            | "dark"
            | "college"
            | "companions"
            | "stormcloak"
            | "imperial"
            | "bandit"
            | "forsworn"
            | "vampire"
            | "silver"
            | "unnamed"
            | "current"
            | "identical"
            | "tribunal"
            | "undead"
            | "listener"
            | "civil"
            | "reachman"
            | "war"
            | "tonal"
            | "hircine's"
    ) {
        return true;
    }
    if words.len() == 1
        && (words[0].ends_with('s') && !words[0].ends_with("us") && !words[0].ends_with("is")
            || words[0].ends_with("цы")
            || words[0].ends_with("ки")
            || words[0].ends_with("ые")
            || words[0].ends_with("ие"))
    {
        return true;
    }
    let last_w = *words.last().unwrap_or(&"");
    if words.len() >= 2
        && (last_w.ends_with("ers")
            || last_w.ends_with("ors")
            || last_w.ends_with("ists")
            || last_w.ends_with("ants")
            || last_w.ends_with("ons")
            || last_w.ends_with("ards")
            || last_w.ends_with("folk")
            || last_w.ends_with("born")
            || matches!(
                last_w,
                "brother"
                    | "sister"
                    | "guards"
                    | "merchants"
                    | "people"
                    | "gods"
                    | "princes"
                    | "witches"
                    | "bandits"
                    | "factions"
                    | "clans"
                    | "brothers"
                    | "architects"
                    | "temple"
                    | "leader"
                    | "champion"
                    | "opponent"
                    | "bodyguard"
                    | "assistant"
            ))
    {
        return true;
    }
    false
}

pub(crate) fn resolves_in_index(name: &str, index: &WorldIndex) -> bool {
    let n = normalize_lookup(name);
    if index.name_index.contains_key(&n) {
        return true;
    }
    for ent in index.entities.values() {
        if !matches!(ent.kind, EntityKind::Npc | EntityKind::Virtual | EntityKind::Fact) {
            continue;
        }
        let target = normalize_lookup(ent.display_name());
        if !target.is_empty() && strsim::jaro_winkler(&n, &target) >= 0.90 {
            return true;
        }
    }
    false
}

fn block_for_offset(card: &PromptCard, offset: usize) -> String {
    for b in &card.blocks {
        if offset >= b.full_start && offset <= b.full_end {
            return b.name.clone();
        }
    }
    "__header__".to_string()
}

fn line_at(text: &str, one_based_line: usize) -> &str {
    text.lines()
        .nth(one_based_line.saturating_sub(1))
        .unwrap_or("")
}

pub(crate) fn is_historical_line(line: &str) -> bool {
    let l = normalize_lookup(line);
    l.contains("4э 201")
        || l.contains("времён 4э")
        || l.contains("времен 4э")
        || l.contains("прежн")
        || l.contains("бывш")
        || l.contains("давно не сост")
        || l.contains("ушёл")
        || l.contains("ушел")
        || l.contains("ушла со сцены")
        || l.contains("погиб")
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn validates_v3_object_calls_and_rejects_bare_entities_and_legacy_comments() {
        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let idx = WorldIndex::load_or_build(&data_dir, false).unwrap();
        let scanner = MorphologyScanner::build(&idx);

        // Catch: E001, E_LEGACY_COMMENT, E_OBJ_SYNTAX, E101, E102, E201 (even bare owner/Solitude/Tullius/Stonehills!), E202, E302, E401
        let bad_v3 = concat!(
            "{%- block summary %}Брайлинг и Туллий пошли в Солитьюд {# loc:skyrim.esm:0x018A5A #} ",
            "от Каменных Холмов с {{ render_template(\"obj\\\\ref\", {\"id\": \"npc:skyrim.esm:0x999999\"}) }} ",
            "и {{ render_template(\"obj\\\\ref\", {\"id\": \"npc:skyrim.esm:0x018A56\"}) }} ",
            "и {{ render_template(\"obj\\\\ref\", {\"id\": \"npc:skyrim.esm:0x013BBD\"}) }} ",
            "и {{ render_template(\"obj\\\\quest\", {\"id\": \"dyn:quest:nonexistent_q\"}) }} ",
            "и {{ render_template(\"obj\\\\rel\", {\"to\": \"npc:skyrim.esm:0x013299\"}) }}.{% endblock %}\n",
            "{% block relationships %}\n- Ярл Выдуманный (правитель, жив)\n{% endblock %}\n"
        );
        let diags = validate_raw_snippet("bryling_8BF.prompt", "worldgen", bad_v3, &idx, &scanner);
        let codes: HashSet<&str> = diags.iter().map(|d| d.code.as_str()).collect();
        assert!(codes.contains("E001_MISSING_OWNER"), "missing E001: {:?}", codes);
        assert!(codes.contains("E_LEGACY_COMMENT"), "missing E_LEGACY_COMMENT: {:?}", codes);
        assert!(codes.contains("E_OBJ_SYNTAX"), "missing E_OBJ_SYNTAX: {:?}", codes);
        assert!(codes.contains("E101_DANGLING_ID"), "missing E101: {:?}", codes);
        assert!(codes.contains("E102_KIND_MISMATCH"), "missing E102: {:?}", codes);
        assert!(codes.contains("E201_UNBOUND_ENTITY"), "missing E201: {:?}", codes);
        assert!(codes.contains("E202_HALLUCINATED_ACTOR"), "missing E202: {:?}", codes);
        assert!(codes.contains("E302_ROLE_OFFICE_MISMATCH"), "missing E302: {:?}", codes);
        assert!(codes.contains("E401_QUEST_CHAIN_INVALID"), "missing E401: {:?}", codes);

        // Verify valid v3 Bryling card (with zero bare words & explicit obj\npc_summary / obj\rel / obj\ref) produces 0 errors!
        let valid_v3 = concat!(
            "{#- SkyLive LoreObject Owner=npc:skyrim.esm:0x013265 -#}\n\n",
            "{% block summary %}{{ render_template(\"obj\\\\npc_summary\", {\"id\": \"npc:skyrim.esm:0x013265\"}) }}{% endblock %}\n\n",
            "{% block relationships %}\n",
            "{{ render_template(\"obj\\\\rel\", {\"to\": \"npc:skyrim.esm:0x013299\", \"relation\": \"близкий друг\"}) }}\n",
            "{% endblock %}\n\n",
            "{% block speech_style %}«{{ render_template(\"obj\\\\ref\", {\"id\": \"npc:skyrim.esm:0x01327E\", \"tense\": \"past\"}) }} забирает последних стражников. ",
            "От {{ render_template(\"obj\\\\ref\", {\"id\": \"loc:skyrim.esm:0x018A52\", \"case\": \"gen\"}) }} нет вестей, ",
            "пока {{ render_template(\"obj\\\\ref\", {\"id\": \"npc:skyrim.esm:0x013265\"}) }} сидит в {{ render_template(\"obj\\\\ref\", {\"id\": \"loc:skyrim.esm:0x018A5A\", \"case\": \"pre\"}) }}.»{% endblock %}\n"
        );
        let ok_diags = validate_raw_snippet("bryling_8BF.prompt", "worldgen", valid_v3, &idx, &scanner);
        assert!(ok_diags.is_empty(), "expected 0 errors on valid v3 card, got {:?}", ok_diags);
    }
}
