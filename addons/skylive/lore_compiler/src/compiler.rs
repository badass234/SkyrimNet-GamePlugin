use crate::candidates::{rank_candidates, CandidateQuery};
use crate::lore_ir::{
    mask_lore_tokens, parse_inline_tokens_with_file, parse_lore_doc, parse_lore_file, LoreDoc,
    LoreInlineToken, LoreRelItem, LoreSection, ResolveTarget, SelfField, ShowField, TenseMode,
};
use crate::morphology_ru::{inflect_entity_name, role_label_ru, MorphologyScanner};
use crate::types::{CandidateMatch, Diagnostic, EntityKind, EntityRecord, Severity};
use crate::validator::{
    collect_owner_names, discover_lore_files, is_historical_line, looks_like_generic_rel_heading,
    resolves_in_index, suggest_owner_for_filename, validate_dynamic_registry, LayerSelect,
};
use crate::world_index::{normalize_lookup, WorldIndex};
use rayon::prelude::*;
use regex::Regex;
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};
use walkdir::WalkDir;

#[derive(Debug, Default)]
pub struct BuildReport {
    pub files_scanned: usize,
    pub files_written: usize,
    pub unchanged: usize,
    pub failing_files: usize,
    pub error_count: usize,
    pub diagnostics: Vec<Diagnostic>,
}

pub fn lore_src_root(game_data: &Path) -> PathBuf {
    game_data.join("SKSE/Plugins/SkyLive/lore_src")
}

pub fn discover_lore_sources(game_data: &Path, layer: LayerSelect) -> Vec<(PathBuf, String, String)> {
    let root = lore_src_root(game_data);
    let mut out = Vec::new();
    if !root.exists() {
        return out;
    }

    let mut dirs: Vec<(PathBuf, &str)> = Vec::new();
    if matches!(layer, LayerSelect::Overlay | LayerSelect::All) {
        dirs.push((root.join("overlay/characters"), "overlay"));
    }
    if matches!(layer, LayerSelect::Worldgen | LayerSelect::All) {
        dirs.push((root.join("worldgen/characters"), "worldgen"));
        dirs.push((root.join("worldgen/submodules"), "worldgen"));
    }

    for (dir, lyr) in dirs {
        if !dir.exists() {
            continue;
        }
        for e in WalkDir::new(&dir).into_iter().filter_map(|x| x.ok()) {
            if e.file_type().is_file() && e.path().extension().and_then(|s| s.to_str()) == Some("lore")
            {
                let rel = e
                    .path()
                    .strip_prefix(&root)
                    .unwrap_or(e.path())
                    .to_string_lossy()
                    .to_string();
                out.push((e.into_path(), lyr.to_string(), rel));
            }
        }
    }
    out.sort_by(|a, b| a.2.cmp(&b.2));
    out
}

pub fn prompt_target_for_lore(
    game_data: &Path,
    lore_path: &Path,
    header_layer: &str,
    is_submodule: bool,
) -> PathBuf {
    let stem = lore_path
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("card");
    let fname = format!("{stem}.prompt");
    let path_str = lore_path.to_string_lossy();
    let sn_root = game_data.join("SKSE/Plugins/SkyrimNet");
    if is_submodule || path_str.contains("/submodules/") {
        sn_root
            .join("library/skylive.worldgen/prompts/submodules/character_bio")
            .join(fname)
    } else if header_layer.eq_ignore_ascii_case("overlay") || path_str.contains("/overlay/") {
        sn_root.join("overlay/prompts/characters").join(fname)
    } else {
        sn_root
            .join("library/skylive.worldgen/prompts/characters")
            .join(fname)
    }
}

pub fn lore_source_for_prompt(
    game_data: &Path,
    file: &Path,
) -> Option<(PathBuf, String, String)> {
    let root = lore_src_root(game_data);
    let abs = if file.is_absolute() {
        file.to_path_buf()
    } else if file.exists() {
        file.to_path_buf()
    } else {
        let stripped = file
            .to_string_lossy()
            .strip_prefix("Data/")
            .map(PathBuf::from)
            .unwrap_or_else(|| file.to_path_buf());
        let candidate = game_data.join(&stripped);
        if candidate.exists() {
            candidate
        } else {
            root.join(&stripped)
        }
    };

    let s = abs.to_string_lossy();
    if abs.extension().and_then(|e| e.to_str()) == Some("lore") {
        let lyr = if s.contains("overlay") { "overlay" } else { "worldgen" };
        let rel = abs
            .strip_prefix(&root)
            .unwrap_or(&abs)
            .to_string_lossy()
            .to_string();
        return Some((abs, lyr.to_string(), rel));
    }

    let stem = abs.file_stem()?.to_str()?;
    let lore_name = format!("{stem}.lore");
    if s.contains("submodules") {
        let p = root.join("worldgen/submodules").join(&lore_name);
        return Some((p, "worldgen".to_string(), format!("worldgen/submodules/{lore_name}")));
    }
    if s.contains("overlay") {
        let p = root.join("overlay/characters").join(&lore_name);
        return Some((p, "overlay".to_string(), format!("overlay/characters/{lore_name}")));
    }
    let p_wg = root.join("worldgen/characters").join(&lore_name);
    if p_wg.exists() || s.contains("worldgen") {
        return Some((p_wg, "worldgen".to_string(), format!("worldgen/characters/{lore_name}")));
    }
    let p_ov = root.join("overlay/characters").join(&lore_name);
    if p_ov.exists() {
        return Some((p_ov, "overlay".to_string(), format!("overlay/characters/{lore_name}")));
    }
    None
}

pub fn lore_path_for_prompt_entry(
    game_data: &Path,
    prompt_path: &Path,
    layer: &str,
) -> (PathBuf, String) {
    let root = lore_src_root(game_data);
    let stem = prompt_path
        .file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("card");
    let lname = format!("{stem}.lore");
    let is_sub = prompt_path.to_string_lossy().contains("submodules/");
    let rel = if is_sub {
        format!("worldgen/submodules/{lname}")
    } else if layer == "overlay" {
        format!("overlay/characters/{lname}")
    } else {
        format!("worldgen/characters/{lname}")
    };
    (root.join(&rel), rel)
}

pub fn validate_lore_text(
    rel_path: &str,
    layer: &str,
    raw_text: &str,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
) -> (LoreDoc, Vec<Diagnostic>) {
    let (doc, mut diags) = parse_lore_doc(rel_path, rel_path, layer, raw_text);
    diags.extend(validate_lore_doc(&doc, index, scanner));
    (doc, diags)
}

pub fn validate_lore_doc(
    doc: &LoreDoc,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
) -> Vec<Diagnostic> {
    let mut diags = Vec::new();
    let is_submodule = doc.header.is_submodule || doc.rel_path.contains("submodules/");
    let fname_lower = Path::new(&doc.rel_path)
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    let is_generic = fname_lower.ends_with("_generic.lore")
        || fname_lower.ends_with("_generic.prompt")
        || doc
            .header
            .owner_id
            .as_deref()
            .map(|o| o.starts_with("generic:"))
            .unwrap_or(false);

    let mut resolved_owner_id: Option<&str> = None;
    let mut owner_names_norm: HashSet<String> = HashSet::new();

    if !is_submodule {
        match &doc.header.owner_id {
            None => {
                diags.push(Diagnostic {
                    code: "E001_MISSING_OWNER".to_string(),
                    severity: Severity::Error,
                    file: doc.rel_path.clone(),
                    block: "__header__".to_string(),
                    line: 1,
                    span_text: String::new(),
                    message: format!("Карточка {} не содержит `owner = <id>`", doc.rel_path),
                    candidates: suggest_owner_for_filename(&doc.rel_path, index),
                });
            }
            Some(oid) => {
                if !index.is_valid_id(oid) {
                    diags.push(Diagnostic {
                        code: "E001_MISSING_OWNER".to_string(),
                        severity: Severity::Error,
                        file: doc.rel_path.clone(),
                        block: "__header__".to_string(),
                        line: 1,
                        span_text: oid.clone(),
                        message: format!(
                            "Заголовок `owner = {oid}` в {} не найден в WorldIndex",
                            doc.rel_path
                        ),
                        candidates: suggest_owner_for_filename(&doc.rel_path, index),
                    });
                } else {
                    resolved_owner_id = Some(oid.as_str());
                    owner_names_norm = collect_owner_names(resolved_owner_id, index);
                }
            }
        }
    }

    if let (Some(oid), Some(card_gen)) = (resolved_owner_id, doc.header.migrant_gen) {
        if let Some(ent) = index.entities.get(oid) {
            if let Some(live_gen) = ent.migrant_generation {
                if live_gen != card_gen {
                    diags.push(Diagnostic {
                        code: "E303_STALE_MIGRANT_GEN".to_string(),
                        severity: Severity::Error,
                        file: doc.rel_path.clone(),
                        block: "__header__".to_string(),
                        line: 1,
                        span_text: format!("migrant_gen = {card_gen}"),
                        message: format!(
                            "Устаревшее поколение мигранта для {oid}: указано {card_gen}, в живом мире {live_gen} ({})",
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

    let office_re = Regex::new(
        r"\b(?:[Яя]рл|[Уу]правител[ья]|[Сс]тюард|[Пп]ридворн(?:ый|ого)\s+[Мм]аг(?:а)?|[Jj]arl|[Ss]teward)\s+([А-ЯЁA-Z][А-ЯЁа-яёA-Za-z'\-]+(?:\s+[А-ЯЁA-Z][А-ЯЁа-яёA-Za-z'\-]+)?)",
    )
    .unwrap();
    let active_office_ref_re = Regex::new(
        r"(?i)(?:ярл(?:[ауе]|ом)?|управител(?:[яюе]|ем)?|стюард(?:[ауе]|ом)?|придворн(?:ый|ого|ому|ым|ом)\s+маг(?:[ауе]|ом)?|jarl|steward)\s+(?:«\s*)?@ref\(",
    )
    .unwrap();

    for sec in &doc.sections {
        match sec {
            LoreSection::Relationships { items, .. } => {
                for item in items {
                    match item {
                        LoreRelItem::Rel {
                            target_id,
                            expected_kind,
                            relation,
                            tense,
                            note,
                            line,
                            raw_line,
                            ..
                        } => {
                            let target_ent = validate_entity_ref(
                                target_id,
                                *expected_kind,
                                raw_line,
                                &doc.rel_path,
                                "relationships",
                                *line,
                                *tense == TenseMode::Past,
                                index,
                                &mut diags,
                            );
                            if let Some(ent) = target_ent {
                                if ent.kind == EntityKind::Npc && *tense == TenseMode::Current {
                                    if ent.alive == Some(false) {
                                        push_dead_active_diag(
                                            &doc.rel_path,
                                            "relationships",
                                            *line,
                                            raw_line,
                                            ent,
                                            index,
                                            &mut diags,
                                        );
                                    } else if index.stock_to_replacement.contains_key(&ent.canonical_id) {
                                        push_retired_active_diag(
                                            &doc.rel_path,
                                            "relationships",
                                            *line,
                                            raw_line,
                                            ent,
                                            index,
                                            &mut diags,
                                        );
                                    }
                                }
                            }
                            if !relation.trim().is_empty() && relation.trim() != "связь" {
                                validate_prose_snippet(
                                    relation,
                                    &doc.rel_path,
                                    "relationships",
                                    *line,
                                    resolved_owner_id,
                                    &owner_names_norm,
                                    is_generic,
                                    index,
                                    scanner,
                                    &office_re,
                                    &active_office_ref_re,
                                    &mut diags,
                                );
                            }
                            if let Some(note_str) = note {
                                validate_prose_snippet(
                                    note_str,
                                    &doc.rel_path,
                                    "relationships",
                                    *line,
                                    resolved_owner_id,
                                    &owner_names_norm,
                                    is_generic,
                                    index,
                                    scanner,
                                    &office_re,
                                    &active_office_ref_re,
                                    &mut diags,
                                );
                            }
                        }
                        LoreRelItem::Note { text, line, .. } => {
                            validate_prose_snippet(
                                text,
                                &doc.rel_path,
                                "relationships",
                                *line,
                                resolved_owner_id,
                                &owner_names_norm,
                                is_generic,
                                index,
                                scanner,
                                &office_re,
                                &active_office_ref_re,
                                &mut diags,
                            );
                        }
                    }
                }
            }
            LoreSection::Block { name, body, start_line } => {
                validate_prose_snippet(
                    body,
                    &doc.rel_path,
                    name,
                    *start_line + 1,
                    resolved_owner_id,
                    &owner_names_norm,
                    is_generic,
                    index,
                    scanner,
                    &office_re,
                    &active_office_ref_re,
                    &mut diags,
                );
            }
        }
    }

    diags
}

#[allow(clippy::too_many_arguments)]
fn validate_prose_snippet(
    text: &str,
    rel_path: &str,
    block_name: &str,
    start_line: usize,
    resolved_owner_id: Option<&str>,
    owner_names_norm: &HashSet<String>,
    is_generic: bool,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    office_re: &Regex,
    active_office_ref_re: &Regex,
    diags: &mut Vec<Diagnostic>,
) {
    let (toks, _) = parse_inline_tokens_with_file(text, rel_path, block_name, start_line);
    for tok in toks {
        match tok {
            LoreInlineToken::Ref(r) => {
                let ent_opt = validate_entity_ref(
                    &r.target_id,
                    r.expected_kind,
                    &r.raw_token,
                    rel_path,
                    block_name,
                    r.line,
                    r.tense == TenseMode::Past || r.resolve == ResolveTarget::Successor,
                    index,
                    diags,
                );
                if let Some(ent) = ent_opt {
                    if ent.kind == EntityKind::Npc
                        && r.tense != TenseMode::Past
                        && r.resolve != ResolveTarget::Successor
                    {
                        let line_txt = line_at_zero_based(text, r.line.saturating_sub(start_line));
                        let claims_dead = line_txt.contains("погиб")
                            || line_txt.contains("мёртв")
                            || line_txt.contains("мертв");
                        if ent.alive == Some(false) && !claims_dead {
                            if r.tense == TenseMode::Current || !is_historical_line(line_txt) {
                                push_dead_active_diag(
                                    rel_path,
                                    block_name,
                                    r.line,
                                    &r.raw_token,
                                    ent,
                                    index,
                                    diags,
                                );
                            }
                        } else if index.stock_to_replacement.contains_key(&ent.canonical_id) {
                            let is_owner = resolved_owner_id == Some(ent.canonical_id.as_str());
                            let has_office_prefix = !is_owner
                                && active_office_ref_re
                                    .find_iter(text)
                                    .any(|m| m.end() - "@ref(".len() == r.span_start);
                            if (r.tense == TenseMode::Current || has_office_prefix)
                                && !is_historical_line(line_txt)
                            {
                                push_retired_active_diag(
                                    rel_path,
                                    block_name,
                                    r.line,
                                    &r.raw_token,
                                    ent,
                                    index,
                                    diags,
                                );
                            }
                        }
                    }
                }
            }
            LoreInlineToken::Court {
                hold_faction: Some(hf),
                line,
                raw_token,
                ..
            } => {
                validate_entity_ref(
                    &hf,
                    Some(EntityKind::Fact),
                    &raw_token,
                    rel_path,
                    block_name,
                    line,
                    false,
                    index,
                    diags,
                );
            }
            LoreInlineToken::Quest {
                quest_id,
                line,
                raw_token,
                ..
            } => {
                validate_entity_ref(
                    &quest_id,
                    Some(EntityKind::DynQuest),
                    &raw_token,
                    rel_path,
                    block_name,
                    line,
                    false,
                    index,
                    diags,
                );
            }
            _ => {}
        }
    }

    let masked = mask_lore_tokens(text);
    for um in scanner.find_unlinked_with_mask(
        text,
        &masked,
        resolved_owner_id,
        owner_names_norm,
        is_generic,
    ) {
        let primary = &um.hits[0];
        let err_code = if matches!(
            primary.kind,
            EntityKind::Quest | EntityKind::DynQuest | EntityKind::DynItem
        ) {
            "E401_QUEST_CHAIN_INVALID"
        } else {
            "E201_UNLINKED_ENTITY"
        };
        diags.push(Diagnostic {
            code: err_code.to_string(),
            severity: Severity::Error,
            file: rel_path.to_string(),
            block: block_name.to_string(),
            line: start_line + um.line - 1,
            span_text: um.span_text.clone(),
            message: format!(
                "Непривязанное текстовое упоминание `{}` — в `.lore` разрешены только ссылки `@ref(...)` / `@self.*`",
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

    // Check unmasked prose for unknown office titleholders
    let masked_str = blank_masked_ranges(text, &masked);
    for (idx, line_str) in masked_str.lines().enumerate() {
        for caps in office_re.captures_iter(line_str) {
            let candidate = caps.get(1).map(|m| m.as_str().trim()).unwrap_or("");
            if candidate.len() >= 4
                && !looks_like_generic_rel_heading(candidate)
                && !owner_names_norm.contains(&normalize_lookup(candidate))
                && !resolves_in_index(candidate, index)
            {
                diags.push(Diagnostic {
                    code: "E202_HALLUCINATED_ACTOR".to_string(),
                    severity: Severity::Error,
                    file: rel_path.to_string(),
                    block: block_name.to_string(),
                    line: start_line + idx,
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
}

#[allow(clippy::too_many_arguments)]
fn validate_entity_ref<'a>(
    target_id: &str,
    expected_kind: Option<EntityKind>,
    span_text: &str,
    rel_path: &str,
    block_name: &str,
    line: usize,
    is_past: bool,
    index: &'a WorldIndex,
    diags: &mut Vec<Diagnostic>,
) -> Option<&'a EntityRecord> {
    if let Some(ent) = index.entities.get(target_id) {
        if let Some(ek) = expected_kind {
            if ent.kind != ek {
                diags.push(Diagnostic {
                    code: "E102_KIND_MISMATCH".to_string(),
                    severity: Severity::Error,
                    file: rel_path.to_string(),
                    block: block_name.to_string(),
                    line,
                    span_text: span_text.to_string(),
                    message: format!(
                        "Несовпадение типа `{target_id}`: указан `{}`, а в индексе это `{}` ({})",
                        ek.prefix(),
                        ent.kind.prefix(),
                        ent.display_name()
                    ),
                    candidates: vec![],
                });
            }
        }
        return Some(ent);
    }

    if let Some((_, rest)) = target_id.split_once(':') {
        for alt_prefix in ["npc", "loc", "fact", "quest", "item"] {
            let cand_id = format!("{alt_prefix}:{rest}");
            if let Some(alt_ent) = index.entities.get(&cand_id) {
                diags.push(Diagnostic {
                    code: "E102_KIND_MISMATCH".to_string(),
                    severity: Severity::Error,
                    file: rel_path.to_string(),
                    block: block_name.to_string(),
                    line,
                    span_text: span_text.to_string(),
                    message: format!(
                        "Несовпадение типа `{target_id}`: правильный объект `{} ({})`",
                        alt_ent.canonical_id,
                        alt_ent.display_name()
                    ),
                    candidates: vec![CandidateMatch {
                        canonical_id: alt_ent.canonical_id.clone(),
                        display_name: alt_ent.display_name().to_string(),
                        role: alt_ent.role.clone(),
                        home_terrain: alt_ent.home_terrain_ru.clone(),
                        alive: alt_ent.alive,
                        score: 1.0,
                        reason: format!("правильный тип `{}`", alt_ent.kind.prefix()),
                    }],
                });
                return None;
            }
        }
    }

    let err_code = if matches!(
        expected_kind,
        Some(EntityKind::Quest | EntityKind::DynQuest | EntityKind::DynItem)
    ) {
        "E401_QUEST_CHAIN_INVALID"
    } else {
        "E101_DANGLING_ID"
    };
    diags.push(Diagnostic {
        code: err_code.to_string(),
        severity: Severity::Error,
        file: rel_path.to_string(),
        block: block_name.to_string(),
        line,
        span_text: span_text.to_string(),
        message: format!("Ссылка `{target_id}` не найдена в WorldIndex/DynamicRegistry"),
        candidates: rank_candidates(
            index,
            &CandidateQuery {
                query_name: target_id.to_string(),
                target_kind: expected_kind,
                require_alive: expected_kind == Some(EntityKind::Npc) && !is_past,
                ..Default::default()
            },
            5,
        ),
    });
    None
}

fn push_dead_active_diag(
    rel_path: &str,
    block_name: &str,
    line: usize,
    span_text: &str,
    ent: &EntityRecord,
    index: &WorldIndex,
    diags: &mut Vec<Diagnostic>,
) {
    diags.push(Diagnostic {
        code: "E301_DEAD_NPC_ACTIVE".to_string(),
        severity: Severity::Error,
        file: rel_path.to_string(),
        block: block_name.to_string(),
        line,
        span_text: span_text.to_string(),
        message: format!(
            "Персонаж {} ({}) погиб в 4Э 211; укажите `tense=past` или замените на живого преемника",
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
}

fn push_retired_active_diag(
    rel_path: &str,
    block_name: &str,
    line: usize,
    span_text: &str,
    ent: &EntityRecord,
    index: &WorldIndex,
    diags: &mut Vec<Diagnostic>,
) {
    let rep_id = &index.stock_to_replacement[&ent.canonical_id];
    let rep_name = index
        .entities
        .get(rep_id)
        .map(|e| e.display_name())
        .unwrap_or(rep_id);
    diags.push(Diagnostic {
        code: "E302_ROLE_OFFICE_MISMATCH".to_string(),
        severity: Severity::Error,
        file: rel_path.to_string(),
        block: block_name.to_string(),
        line,
        span_text: span_text.to_string(),
        message: format!(
            "Устаревший персонаж 4Э 201 {} ({}) указан в активной роли без `tense=past`/`resolve=successor`; преемник в 4Э 211 — {} ({})",
            ent.display_name(),
            ent.canonical_id,
            rep_name,
            rep_id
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

pub fn compile_lore_doc(doc: &LoreDoc, index: &WorldIndex) -> anyhow::Result<String> {
    let mut out = String::new();
    let is_submodule = doc.header.is_submodule || doc.rel_path.contains("submodules/");

    if !is_submodule {
        if let Some(ref ph) = doc.header.preserve_header {
            out.push_str(ph.trim());
            out.push_str("\n\n");
        } else if let Some(ref oid) = doc.header.owner_id {
            out.push_str(&format!("{{#- SkyLive LoreCompiled Owner={oid} -#}}\n\n"));
        }
    }

    let owner_ent = doc
        .header
        .owner_id
        .as_deref()
        .and_then(|oid| index.entities.get(oid));

    let mut rendered_sections = Vec::new();
    for sec in &doc.sections {
        match sec {
            LoreSection::Relationships { items, .. } => {
                if items.is_empty() {
                    rendered_sections.push("{% block relationships %}{% endblock %}".to_string());
                    continue;
                }
                let mut lines = Vec::with_capacity(items.len());
                for item in items {
                    lines.push(render_rel_item(item, doc, owner_ent, index)?);
                }
                rendered_sections.push(format!(
                    "{{% block relationships %}}\n{}\n{{% endblock %}}",
                    lines.join("\n")
                ));
            }
            LoreSection::Block { name, body, .. } => {
                let rendered_body = expand_inline_tokens(body, doc, owner_ent, index)?;
                if name == "__file__" {
                    rendered_sections.push(rendered_body.trim_end().to_string());
                } else if rendered_body.contains('\n') {
                    rendered_sections.push(format!(
                        "{{% block {name} %}}\n{}\n{{% endblock %}}",
                        rendered_body.trim_matches('\n')
                    ));
                } else {
                    rendered_sections.push(format!("{{% block {name} %}}{rendered_body}{{% endblock %}}"));
                }
            }
        }
    }

    out.push_str(&rendered_sections.join("\n\n"));
    if is_submodule && !out.ends_with('\n') {
        out.push('\n');
    }
    Ok(out)
}

fn render_rel_item(
    item: &LoreRelItem,
    doc: &LoreDoc,
    owner_ent: Option<&EntityRecord>,
    index: &WorldIndex,
) -> anyhow::Result<String> {
    match item {
        LoreRelItem::Note { text, .. } => {
            let compiled = expand_inline_tokens(text, doc, owner_ent, index)?;
            let trimmed = compiled.trim();
            if trimmed.starts_with("- ") {
                Ok(trimmed.to_string())
            } else {
                Ok(format!("- {trimmed}"))
            }
        }
        LoreRelItem::Rel {
            target_id,
            relation,
            tense,
            note,
            ..
        } => {
            let ent = index
                .entities
                .get(target_id)
                .ok_or_else(|| anyhow::anyhow!("Неизвестный объект `{target_id}` в `@rel`"))?;
            let is_en = doc.header.lang.eq_ignore_ascii_case("en");
            let name = if is_en && !ent.name_en.is_empty() {
                ent.name_en.as_str()
            } else {
                ent.display_name()
            };
            let compiled_rel = expand_inline_tokens(relation.trim(), doc, owner_ent, index)?;
            let rel_clean = compiled_rel.trim();
            let role_ru = ent.role.as_deref().map(role_label_ru);
            let loc_ru = ent
                .home_terrain_ru
                .as_deref()
                .filter(|s| !s.is_empty());

            let rep_id_opt = if *tense != TenseMode::Current {
                index.stock_to_replacement.get(target_id)
            } else {
                None
            };

            let compiled_note = if let Some(n) = note {
                Some(expand_inline_tokens(n, doc, owner_ent, index)?)
            } else {
                None
            };

            if is_en {
                let mut meta_parts = Vec::new();
                if !rel_clean.is_empty() && rel_clean != "связь" {
                    meta_parts.push(rel_clean.to_string());
                }
                if let Some(rep_id) = rep_id_opt {
                    let rep_name = index
                        .entities
                        .get(rep_id)
                        .map(|r| if !r.name_en.is_empty() { r.name_en.as_str() } else { r.display_name() })
                        .unwrap_or(rep_id.as_str());
                    meta_parts.push(format!("former in 4E 201, succeeded in 4E 211 by {rep_name}"));
                } else if ent.alive == Some(false) {
                    meta_parts.push("deceased".to_string());
                }
                let head = if meta_parts.is_empty() {
                    name.to_string()
                } else {
                    format!("{name} ({})", meta_parts.join("; "))
                };
                return Ok(match compiled_note {
                    Some(cn) => format!("- {head}: {cn}"),
                    None => format!("- {head}"),
                });
            }

            // Russian compilation strictly from WorldIndex attributes
            let mut status_clause: Option<String> = None;
            if let Some(rep_id) = rep_id_opt {
                let rep = index.entities.get(rep_id);
                let pron = if ent.gender.as_deref() == Some("F") { "её" } else { "его" };
                let verb = if rep.and_then(|r| r.gender.as_deref()) == Some("F") {
                    "сменила"
                } else {
                    "сменил"
                };
                let rep_name = rep.map(|r| r.display_name()).unwrap_or(rep_id.as_str());
                let base_role_loc = match (role_ru, loc_ru) {
                    (Some(r), Some(l)) => format!("прежний {r} из «{l}»"),
                    (Some(r), None) => format!("прежний {r}"),
                    (None, Some(l)) => format!("прежний житель «{l}»"),
                    (None, None) => "лицо".to_string(),
                };
                status_clause = Some(format!(
                    "{base_role_loc} времён 4Э 201 — в 4Э 211 {pron} {verb} {rep_name}"
                ));
            } else if ent.alive == Some(false) {
                let dead_adj = if ent.gender.as_deref() == Some("F") {
                    "покойная"
                } else {
                    "покойный"
                };
                let d_clause = if compiled_note.is_some() {
                    if let Some(di) = &ent.death_info {
                        if !di.death_date_ru.is_empty() {
                            format!("{dead_adj}, дата гибели: {}", di.death_date_ru)
                        } else {
                            dead_adj.to_string()
                        }
                    } else {
                        dead_adj.to_string()
                    }
                } else {
                    match (role_ru, loc_ru) {
                        (Some(r), Some(l)) => format!("{r} из «{l}», {dead_adj}"),
                        (Some(r), None) => format!("{r}, {dead_adj}"),
                        (None, Some(l)) => format!("«{l}», {dead_adj}"),
                        (None, None) => dead_adj.to_string(),
                    }
                };
                status_clause = Some(d_clause);
            } else if compiled_note.is_none() {
                let life_clause = match (role_ru, loc_ru) {
                    (Some(r), Some(l)) => format!("{r}, «{l}»"),
                    (Some(r), None) => r.to_string(),
                    (None, Some(l)) => format!("«{l}»"),
                    (None, None) => String::new(),
                };
                if !life_clause.is_empty() {
                    status_clause = Some(life_clause);
                }
            }

            let mut paren_parts = Vec::new();
            if !rel_clean.is_empty() && rel_clean != "связь" {
                paren_parts.push(rel_clean.to_string());
            }
            if let Some(sc) = status_clause {
                paren_parts.push(sc);
            }

            let head = if paren_parts.is_empty() {
                name.to_string()
            } else {
                format!("{name} ({})", paren_parts.join("; "))
            };

            Ok(match compiled_note {
                Some(cn) => format!("- {head}: {cn}"),
                None => format!("- {head}"),
            })
        }
    }
}

pub fn expand_inline_tokens(
    text: &str,
    doc: &LoreDoc,
    owner_ent: Option<&EntityRecord>,
    index: &WorldIndex,
) -> anyhow::Result<String> {
    let (toks, _) = parse_inline_tokens_with_file(text, &doc.rel_path, "__compile__", 1);
    if toks.is_empty() {
        return Ok(text.to_string());
    }

    let mut out = String::with_capacity(text.len());
    let mut cursor = 0usize;

    for tok in toks {
        let (s, e) = tok.span();
        if s < cursor || e > text.len() {
            continue;
        }
        out.push_str(&text[cursor..s]);
        let rendered = match &tok {
            LoreInlineToken::Ref(r) => {
                let resolved_id = if r.resolve == ResolveTarget::Successor {
                    index
                        .stock_to_replacement
                        .get(&r.target_id)
                        .map(|x| x.as_str())
                        .unwrap_or(&r.target_id)
                } else {
                    &r.target_id
                };
                let ent = index
                    .entities
                    .get(resolved_id)
                    .ok_or_else(|| anyhow::anyhow!("Отсутствует `{resolved_id}` при компиляции"))?;
                let lang = r.lang_override.as_deref().unwrap_or(&doc.header.lang);
                match r.show {
                    ShowField::Name => inflect_entity_name(ent, lang, r.part_first, r.case),
                    ShowField::Role => ent
                        .role
                        .as_deref()
                        .map(role_label_ru)
                        .unwrap_or("житель")
                        .to_string(),
                    ShowField::Loc => ent.home_terrain_ru.clone().unwrap_or_default(),
                    ShowField::Faction => ent
                        .faction_id
                        .as_deref()
                        .and_then(|fid| index.faction_names_ru.get(fid))
                        .cloned()
                        .unwrap_or_default(),
                    ShowField::Full => {
                        let nm = inflect_entity_name(ent, lang, r.part_first, r.case);
                        let rl = ent.role.as_deref().map(role_label_ru).unwrap_or("житель");
                        format!("{nm} ({rl})")
                    }
                }
            }
            LoreInlineToken::SelfAttr {
                field,
                case,
                part_first,
                lang_override,
                ..
            } => {
                let owner = owner_ent.ok_or_else(|| {
                    anyhow::anyhow!("Токен `@self` требует корректный `owner` в {}", doc.rel_path)
                })?;
                let lang = lang_override.as_deref().unwrap_or(&doc.header.lang);
                match field {
                    SelfField::Name => inflect_entity_name(owner, lang, *part_first, *case),
                    SelfField::Role => owner
                        .role
                        .as_deref()
                        .map(role_label_ru)
                        .unwrap_or("житель")
                        .to_string(),
                    SelfField::Loc => {
                        let loc_ent = owner
                            .home_terrain_id
                            .as_deref()
                            .and_then(|tid| index.terrain_to_loc.get(tid))
                            .and_then(|lid| index.entities.get(lid));
                        if let Some(le) = loc_ent {
                            inflect_entity_name(le, lang, *part_first, *case)
                        } else {
                            owner.home_terrain_ru.clone().unwrap_or_default()
                        }
                    }
                    SelfField::Faction => owner
                        .faction_id
                        .as_deref()
                        .and_then(|fid| index.faction_names_ru.get(fid))
                        .cloned()
                        .or_else(|| owner.faction_id.clone())
                        .unwrap_or_default(),
                    SelfField::Successor => {
                        if let Some(rep_id) = index.stock_to_replacement.get(&owner.canonical_id) {
                            if let Some(rep) = index.entities.get(rep_id) {
                                inflect_entity_name(rep, lang, *part_first, *case)
                            } else {
                                rep_id.clone()
                            }
                        } else {
                            inflect_entity_name(owner, lang, *part_first, *case)
                        }
                    }
                    SelfField::Status => {
                        let is_fem = owner.gender.as_deref() == Some("F");
                        if let Some(rep_id) = index.stock_to_replacement.get(&owner.canonical_id) {
                            let rep_name = index
                                .entities
                                .get(rep_id)
                                .map(|r| r.display_name())
                                .unwrap_or(rep_id);
                            let left = if is_fem { "ушла" } else { "ушёл" };
                            let pron = if is_fem { "её" } else { "его" };
                            format!(
                                "Историческое лицо времён 4Э 201; к 4Э 211 {left} со сцены, а {pron} прежние обязанности теперь исполняет {rep_name}."
                            )
                        } else if owner.alive == Some(false) {
                            let died = if is_fem { "погибла" } else { "погиб" };
                            format!("К 4Э 211 {died}.")
                        } else {
                            let loc_clause = owner
                                .home_terrain_ru
                                .as_deref()
                                .map(|l| format!(" в локации «{l}»"))
                                .unwrap_or_default();
                            format!("Живёт и действует в 4Э 211{loc_clause}.")
                        }
                    }
                }
            }
            LoreInlineToken::Court { hold_faction, .. } => {
                render_court_summary(hold_faction.as_deref(), index)
            }
            LoreInlineToken::Quest { quest_id, .. } => index
                .entities
                .get(quest_id)
                .map(|q| q.display_name().to_string())
                .unwrap_or_else(|| quest_id.clone()),
        };
        out.push_str(&rendered);
        cursor = e;
    }
    out.push_str(&text[cursor..]);
    Ok(out)
}

fn render_court_summary(hold_faction: Option<&str>, index: &WorldIndex) -> String {
    let mut courts: Vec<_> = index.hold_courts.values().collect();
    if let Some(hf) = hold_faction {
        courts.retain(|c| c.faction_id.as_deref() == Some(hf) || c.terrain_id == hf);
    }
    courts.sort_by(|a, b| a.terrain_name_ru.cmp(&b.terrain_name_ru));
    let mut lines = Vec::new();
    for c in courts {
        let mut parts = Vec::new();
        if !c.rulers.is_empty() {
            let ns: Vec<&str> = c
                .rulers
                .iter()
                .filter_map(|id| index.entities.get(id).map(|e| e.display_name()))
                .collect();
            if !ns.is_empty() {
                parts.push(format!("правитель — {}", ns.join(", ")));
            }
        }
        if !c.stewards.is_empty() {
            let ns: Vec<&str> = c
                .stewards
                .iter()
                .filter_map(|id| index.entities.get(id).map(|e| e.display_name()))
                .collect();
            if !ns.is_empty() {
                parts.push(format!("управитель — {}", ns.join(", ")));
            }
        }
        if !c.court_mages.is_empty() {
            let ns: Vec<&str> = c
                .court_mages
                .iter()
                .filter_map(|id| index.entities.get(id).map(|e| e.display_name()))
                .collect();
            if !ns.is_empty() {
                parts.push(format!("придворный маг — {}", ns.join(", ")));
            }
        }
        if !parts.is_empty() {
            lines.push(format!("- {}: {}.", c.terrain_name_ru, parts.join(", ")));
        }
    }
    lines.join("\n")
}

pub fn validate_lore_workspace(
    game_data: &Path,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    layer: LayerSelect,
    single_file: Option<&Path>,
    verify_compiled: bool,
) -> Vec<Diagnostic> {
    let sources: Vec<(PathBuf, String, String)> = if let Some(sf) = single_file {
        if let Some(hit) = lore_source_for_prompt(game_data, sf) {
            vec![hit]
        } else {
            return vec![Diagnostic {
                code: "E501_LORE_SYNTAX_ERROR".to_string(),
                severity: Severity::Error,
                file: sf.to_string_lossy().to_string(),
                block: "__file__".to_string(),
                line: 1,
                span_text: String::new(),
                message: format!("Не найден `.lore` исходник для {}", sf.display()),
                candidates: vec![],
            }];
        }
    } else {
        discover_lore_sources(game_data, layer)
    };

    let mut all_diags: Vec<Diagnostic> = sources
        .par_iter()
        .flat_map(|(path, lyr, rel)| match parse_lore_file(path, lyr, rel) {
            Ok((doc, mut d)) => {
                d.extend(validate_lore_doc(&doc, index, scanner));
                if verify_compiled && d.is_empty() {
                    let target = prompt_target_for_lore(
                        game_data,
                        path,
                        &doc.header.layer,
                        doc.header.is_submodule,
                    );
                    match compile_lore_doc(&doc, index) {
                        Ok(expected) => {
                            let existing = fs::read_to_string(&target).unwrap_or_default();
                            if existing != expected {
                                d.push(Diagnostic {
                                    code: "E502_COMPILED_OUT_OF_SYNC".to_string(),
                                    severity: Severity::Error,
                                    file: rel.clone(),
                                    block: "__compiled__".to_string(),
                                    line: 1,
                                    span_text: target.to_string_lossy().to_string(),
                                    message: format!(
                                        "Скомпилированный `{}` устарел относительно `{}`; выполните `skylive-lorec build`",
                                        target.display(),
                                        rel
                                    ),
                                    candidates: vec![],
                                });
                            }
                        }
                        Err(e) => d.push(Diagnostic {
                            code: "E501_LORE_SYNTAX_ERROR".to_string(),
                            severity: Severity::Error,
                            file: rel.clone(),
                            block: "__compile__".to_string(),
                            line: 1,
                            span_text: String::new(),
                            message: format!("Ошибка компиляции: {e}"),
                            candidates: vec![],
                        }),
                    }
                }
                d
            }
            Err(e) => vec![Diagnostic {
                code: "E501_LORE_SYNTAX_ERROR".to_string(),
                severity: Severity::Error,
                file: rel.clone(),
                block: "__file__".to_string(),
                line: 1,
                span_text: String::new(),
                message: format!("Не удалось прочитать `.lore` файл: {e}"),
                candidates: vec![],
            }],
        })
        .collect();

    if single_file.is_none() && matches!(layer, LayerSelect::All) {
        all_diags.extend(validate_dynamic_registry(index));
        // Detect prompt files that have no corresponding `.lore` source
        let expected_prompts: HashSet<PathBuf> = sources
            .iter()
            .map(|(p, lyr, _)| {
                let is_sub = p.to_string_lossy().contains("submodules");
                prompt_target_for_lore(game_data, p, lyr, is_sub)
            })
            .collect();
        for (pp, _, prel) in discover_lore_files(game_data, layer) {
            if !expected_prompts.contains(&pp) {
                all_diags.push(Diagnostic {
                    code: "E502_COMPILED_OUT_OF_SYNC".to_string(),
                    severity: Severity::Error,
                    file: prel,
                    block: "__file__".to_string(),
                    line: 1,
                    span_text: String::new(),
                    message: "У `.prompt` файла отсутствует `.lore` исходник в `lore_src/`".to_string(),
                    candidates: vec![],
                });
            }
        }
    }

    all_diags
}

pub fn build_workspace(
    game_data: &Path,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    layer: LayerSelect,
    single_file: Option<&Path>,
) -> anyhow::Result<BuildReport> {
    let files_scanned = if single_file.is_some() {
        1
    } else {
        discover_lore_files(game_data, layer).len()
    };

    let graph_rep = crate::graph_export::export_world_graph(game_data, index, None)?;
    let diags = crate::validator::validate_workspace(game_data, index, scanner, layer, single_file);
    let mut failing_set: HashSet<&str> = HashSet::new();
    for d in &diags {
        failing_set.insert(d.file.as_str());
    }

    Ok(BuildReport {
        files_scanned,
        files_written: if graph_rep.world_dir.join("manifest.json").is_file() {
            7
        } else {
            6
        },
        unchanged: files_scanned.saturating_sub(failing_set.len()),
        failing_files: failing_set.len(),
        error_count: diags.len(),
        diagnostics: diags,
    })
}

#[allow(dead_code)]
fn blank_masked_ranges(text: &str, masked: &[bool]) -> String {
    let mut out = String::with_capacity(text.len());
    for (i, ch) in text.char_indices() {
        let is_masked = *masked.get(i).unwrap_or(&false);
        if is_masked && ch != '\n' {
            out.push(' ');
        } else {
            out.push(ch);
        }
    }
    out
}

fn line_at_zero_based(text: &str, zero_based_line: usize) -> &str {
    text.lines().nth(zero_based_line).unwrap_or("")
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::syntax::parse_card_text;
    use crate::validator::validate_card;
    use serde_json::Value;

    #[test]
    fn builds_world_graph_hydrates_objects_and_validates_v3_cards() {
        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let mut idx = WorldIndex::load_or_build(&data_dir, false).unwrap();
        let scanner = MorphologyScanner::build(&idx);

        let v3_card = concat!(
            "{#- SkyLive LoreObject Owner=npc:skyrim.esm:0x013264 -#}\n\n",
            "{% block summary %}{{ render_template(\"obj\\\\npc_summary\", {\"id\": \"npc:skyrim.esm:0x013264\"}) }}{% endblock %}\n",
            "{% block relationships %}\n",
            "{{ render_template(\"obj\\\\rel\", {\"to\": \"npc:skyrim.esm:0x01326A\", \"relation\": \"наниматель\", \"tense\": \"past\"}) }}\n",
            "{{ render_template(\"obj\\\\rel\", {\"to\": \"npc:skyrim.esm:0x013299\", \"relation\": \"знакомый\"}) }}\n",
            "{% endblock %}\n",
            "{% block background %}Посещал {{ render_template(\"obj\\\\ref\", {\"id\": \"loc:skyrim.esm:0x018A5A\", \"case\": \"acc\"}) }}.{% endblock %}\n"
        );
        let card = parse_card_text(
            "worldgen/characters/test.prompt",
            "worldgen/characters/test.prompt",
            "worldgen",
            v3_card,
        );
        let diags = validate_card(&card, &idx, &scanner);
        assert!(
            diags.is_empty(),
            "expected 0 diagnostics on valid v3 card, got: {:?}",
            diags
        );

        let tmp = std::env::temp_dir().join("skylive_lorec_compiler_v3_test");
        let _ = fs::remove_dir_all(&tmp);
        let chars_dir =
            tmp.join("SKSE/Plugins/SkyrimNet/library/skylive.worldgen/prompts/characters");
        fs::create_dir_all(&chars_dir).unwrap();
        fs::write(chars_dir.join("test.prompt"), v3_card).unwrap();

        let rep = crate::graph_export::export_world_graph(&tmp, &idx, None).unwrap();
        assert_eq!(rep.dangling_edges, 0);

        let npcs_val: Value = serde_json::from_str(
            &fs::read_to_string(tmp.join("SKSE/Plugins/SkyLive/world/npcs.json")).unwrap(),
        )
        .unwrap();
        let locs_val: Value = serde_json::from_str(
            &fs::read_to_string(tmp.join("SKSE/Plugins/SkyLive/world/locs.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(
            locs_val["loc:skyrim.esm:0x018A5A"]["cases"]["pre"].as_str(),
            Some("Солитьюде")
        );
        let elisif = &npcs_val["npc:skyrim.esm:0x01326A"];
        assert_eq!(elisif["status"].as_str(), Some("past"));
        assert!(elisif["replaced_by_id"].is_string());

        let melaran = &npcs_val["npc:skyrim.esm:0x013299"];
        assert_eq!(
            melaran["location_id"].as_str(),
            Some("loc:skyrim.esm:0x018A5A")
        );

        if let Some(succ) = idx.entities.get_mut("npc:skylivesandbox.esp:0x00100D") {
            succ.name_ru = "Халльдис Новая".to_string();
        }
        crate::graph_export::export_world_graph(&tmp, &idx, None).unwrap();
        let npcs_val2: Value = serde_json::from_str(
            &fs::read_to_string(tmp.join("SKSE/Plugins/SkyLive/world/npcs.json")).unwrap(),
        )
        .unwrap();
        assert_eq!(
            npcs_val2["npc:skylivesandbox.esp:0x00100D"]["name"].as_str(),
            Some("Халльдис Новая")
        );

        let bad_v3 = "{#- SkyLive LoreObject Owner=npc:skyrim.esm:0x013264 -#}\n{% block summary %}Служил в Солитьюде у Элисиф Прекрасной.{% endblock %}\n";
        let bad_card = parse_card_text("bad.prompt", "bad.prompt", "worldgen", bad_v3);
        let bad_diags = validate_card(&bad_card, &idx, &scanner);
        assert!(
            bad_diags.iter().any(|d| d.code == "E201_UNBOUND_ENTITY"),
            "bare mention must raise E201_UNBOUND_ENTITY: {:?}",
            bad_diags
        );

        let _ = fs::remove_dir_all(&tmp);
    }
}
