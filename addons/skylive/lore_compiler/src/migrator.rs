use crate::lifter::{find_preceding_entity_span, normalize_relation_label, strip_bogus_cell_tags, trim_space_before};
use crate::lore_ir::{
    parse_inline_tokens, parse_lore_file, LoreDoc, LoreInlineToken, LoreRelItem, LoreSection,
    ResolveTarget, SelfField, TenseMode,
};
use crate::morphology_ru::{
    detect_case_and_part, mask_inja_markup, role_label_ru, GramCase, MorphologyScanner,
};
use crate::syntax::{
    format_obj_ref, format_obj_rel, format_obj_simple, parse_card_file, parse_card_text,
    parse_lore_tags,
};
use crate::types::{normalize_canonical_id, EntityKind, EntityRecord};
use crate::validator::{collect_owner_names, discover_lore_files, is_historical_line, validate_card, LayerSelect};
use crate::world_index::{normalize_lookup, WorldIndex};
use anyhow::Result;
use regex::Regex;
use std::collections::HashSet;
use std::fs;
use std::path::{Path, PathBuf};

const OVERLAY_CLEAN_BACKUP_DIR: &str =
    "/home/user/.gemini/antigravity/brain/ca5070eb-0787-46a7-bf48-6770b9588467/scratch/overlay_backup";
const WORLDGEN_LORE_ARCHIVE_DIR: &str =
    "/home/user/.gemini/antigravity/brain/ca5070eb-0787-46a7-bf48-6770b9588467/scratch/lore_src_v2_archive";

#[derive(Debug, Default)]
pub struct MigrateReport {
    pub files_scanned: usize,
    pub files_modified: usize,
    pub headers_bound: usize,
    pub tags_inserted: usize,
    pub dead_or_retired_fixed: usize,
    pub remaining_errors: usize,
}

pub fn migrate_layer(
    game_data: &Path,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    layer: LayerSelect,
) -> Result<MigrateReport> {
    let files = discover_lore_files(game_data, layer);
    migrate_target_list(game_data, index, scanner, files)
}

pub fn migrate_single_file(
    game_data: &Path,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    file: &Path,
) -> Result<MigrateReport> {
    let layer = if file.to_string_lossy().contains("overlay") {
        "overlay"
    } else {
        "worldgen"
    }
    .to_string();
    let rel = file
        .strip_prefix(game_data)
        .unwrap_or(file)
        .to_string_lossy()
        .to_string();
    let rep = migrate_target_list(
        game_data,
        index,
        scanner,
        vec![(file.to_path_buf(), layer, rel.clone())],
    )?;
    if rel.contains("submodules/") {
        let _ = crate::graph_export::export_dynamic_shard(game_data, index);
    }
    Ok(rep)
}

fn migrate_target_list(
    game_data: &Path,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    files: Vec<(PathBuf, String, String)>,
) -> Result<MigrateReport> {
    let mut rep = MigrateReport {
        files_scanned: files.len(),
        ..Default::default()
    };

    for (path, lyr, rel) in files {
        let Ok(raw_disk) = fs::read_to_string(&path) else {
            continue;
        };
        let is_submodule = rel.contains("submodules/")
            || path
                .file_name()
                .and_then(|s| s.to_str())
                .map(|f| {
                    f.starts_with("0135_")
                        || f.starts_with(".0135_")
                        || f.starts_with("0136_")
                        || f.starts_with(".0136_")
                })
                .unwrap_or(false);
        let is_temp_test = is_temp_test_path(&path, game_data);
        let orig_card = parse_card_text(&path.to_string_lossy(), &rel, &lyr, &raw_disk);

        let mut updated = raw_disk.clone();
        let mut migrated_from_lore = false;

        // Worldgen character cards: prefer clean .lore source before destructive v2 compilation
        if !is_submodule && lyr == "worldgen" && !orig_card.header.is_obj_card_header && !is_temp_test {
            if let Some(lore_path) = find_worldgen_lore_path(game_data, &path) {
                if let Ok((doc, _)) = parse_lore_file(&lore_path, &lyr, &lore_path.to_string_lossy()) {
                    let owner_opt = doc
                        .header
                        .owner_id
                        .clone()
                        .filter(|id| index.is_valid_id(id))
                        .or_else(|| resolve_owner_for_file(&rel, index));
                    updated = convert_lore_doc_to_v3(
                        &doc,
                        &rel,
                        owner_opt.as_deref(),
                        index,
                        scanner,
                        &mut rep,
                    );
                    migrated_from_lore = true;
                }
            }
        }

        if !migrated_from_lore {
            // Overlay character cards: restore pre-v2 clean source when prompt has v2 contamination or lacks LoreObject header
            if !is_submodule && lyr == "overlay" && !orig_card.header.is_obj_card_header && !is_temp_test {
                if let Some(backup_text) = read_overlay_clean_backup(&path) {
                    updated = backup_text;
                }
            }

            updated = migrate_prompt_text_to_v3(
                &updated,
                &path,
                &rel,
                &lyr,
                is_submodule,
                index,
                scanner,
                &mut rep,
            );
        }

        if updated != raw_disk {
            let tmp = path.with_extension("prompt.tmp");
            fs::write(&tmp, &updated)?;
            fs::rename(&tmp, &path)?;
            rep.files_modified += 1;
        }

        let card_final = parse_card_file(&path, &lyr, &rel)?;
        let diags = validate_card(&card_final, index, scanner);
        rep.remaining_errors += diags.len();
    }

    Ok(rep)
}

fn is_temp_test_path(path: &Path, game_data: &Path) -> bool {
    let ps = path.to_string_lossy();
    let gs = game_data.to_string_lossy();
    ps.starts_with("/tmp/") || gs.starts_with("/tmp/")
}

fn read_overlay_clean_backup(prompt_path: &Path) -> Option<String> {
    let fname = prompt_path.file_name()?;
    let cand = Path::new(OVERLAY_CLEAN_BACKUP_DIR).join(fname);
    fs::read_to_string(cand).ok()
}

fn find_worldgen_lore_path(game_data: &Path, prompt_path: &Path) -> Option<PathBuf> {
    let stem = prompt_path.file_stem()?.to_str()?;
    let fname = format!("{stem}.lore");
    let primary = game_data
        .join("SKSE/Plugins/SkyLive/lore_src/worldgen/characters")
        .join(&fname);
    if primary.is_file() {
        return Some(primary);
    }
    let archive = Path::new(WORLDGEN_LORE_ARCHIVE_DIR)
        .join("worldgen/characters")
        .join(&fname);
    if archive.is_file() {
        return Some(archive);
    }
    None
}

fn format_lore_object_header(owner_id: &str, index: &WorldIndex) -> String {
    let gen = index
        .entities
        .get(owner_id)
        .and_then(|e| e.migrant_generation);
    match gen {
        Some(g) => format!("{{#- SkyLive LoreObject Owner={owner_id} Gen={g} -#}}"),
        None => format!("{{#- SkyLive LoreObject Owner={owner_id} -#}}"),
    }
}

fn is_real_npc_or_virtual(owner_id: Option<&str>, index: &WorldIndex) -> bool {
    owner_id
        .and_then(|id| index.entities.get(id))
        .map(|e| matches!(e.kind, EntityKind::Npc | EntityKind::Virtual))
        .unwrap_or(false)
}

fn is_generic_card(rel: &str, owner_id: Option<&str>) -> bool {
    Path::new(rel)
        .file_name()
        .and_then(|s| s.to_str())
        .map(|s| s.to_ascii_lowercase().ends_with("_generic.prompt"))
        .unwrap_or(false)
        || owner_id
            .map(|s| s.starts_with("generic:"))
            .unwrap_or(false)
}

fn detect_block_lang(text: &str) -> &'static str {
    let masked = mask_inja_markup(text);
    let mut cyr = 0usize;
    let mut lat = 0usize;
    for (idx, ch) in text.char_indices() {
        if masked.get(idx).copied().unwrap_or(false) {
            continue;
        }
        if ('\u{0400}'..='\u{04FF}').contains(&ch) {
            cyr += 1;
        } else if ch.is_ascii_alphabetic() {
            lat += 1;
        }
    }
    if cyr == 0 || (lat > 20 && cyr * 5 < lat) {
        "en"
    } else {
        "ru"
    }
}

fn is_entity_past(ent: &EntityRecord, index: &WorldIndex) -> bool {
    ent.kind == EntityKind::Npc
        && (ent.alive == Some(false) || index.stock_to_replacement.contains_key(&ent.canonical_id))
}

fn remap_or_unwrap_spurious_id(
    raw_id: &str,
    surface_hint: Option<&str>,
    owner_id: Option<&str>,
    index: &WorldIndex,
) -> Option<String> {
    let canon = normalize_canonical_id(raw_id)
        .map(|(_, c)| c)
        .unwrap_or_else(|| raw_id.trim().to_string());

    match canon.as_str() {
        "npc:aetherium forge destroys items.esp:0x000D65" => Some("virtual:Azura".to_string()),
        "npc:aetherium forge destroys items.esp:0x000D68" => Some("virtual:Hircine".to_string()),
        "npc:aetherium forge destroys items.esp:0x000EA3" => Some("virtual:Peryite".to_string()),
        "npc:children of the green.esp:0x000822" => Some("npc:skyrim.esm:0x045F78".to_string()),
        "npc:3dnpc.esp:0x1C51AA" if owner_id != Some("npc:3dnpc.esp:0x1C51AA") => None,
        "npc:3dnpc.esp:0x1EA270" if owner_id != Some("npc:3dnpc.esp:0x1EA270") => None,
        "quest:dawnguard.esm:0x004C1B" => {
            let low = surface_hint.unwrap_or("").trim().to_ascii_lowercase();
            if low.is_empty() || low == "hunting" || low == "hunt" {
                None
            } else {
                Some(canon)
            }
        }
        other if other.starts_with("npc:aetherium forge destroys items.esp:") => {
            if let Some(ent) = index.entities.get(other) {
                let target_v = format!("virtual:{}", ent.name_en.trim());
                if index.entities.contains_key(&target_v) {
                    return Some(target_v);
                }
            }
            None
        }
        _ => Some(canon),
    }
}

fn convert_lore_doc_to_v3(
    doc: &LoreDoc,
    rel: &str,
    owner_id_opt: Option<&str>,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    rep: &mut MigrateReport,
) -> String {
    let mut out = String::new();

    if let Some(oid) = owner_id_opt {
        let obj_hdr = format_lore_object_header(oid, index);
        if let Some(ref ph) = doc.header.preserve_header {
            let mut l1 = ph.trim().to_string();
            if let Some(live_gen) = index.entities.get(oid).and_then(|e| e.migrant_generation) {
                if let Some(idx_g) = l1.find("Gen=") {
                    let tail = &l1[idx_g + 4..];
                    let digits_len = tail.chars().take_while(|c| c.is_ascii_digit()).count();
                    if digits_len > 0 {
                        l1.replace_range(idx_g + 4..idx_g + 4 + digits_len, &live_gen.to_string());
                    }
                }
            }
            out.push_str(&format!("{l1}\n{obj_hdr}\n\n"));
        } else {
            out.push_str(&format!("{obj_hdr}\n\n"));
        }
        rep.headers_bound += 1;
    }

    let owner_names_norm = collect_owner_names(owner_id_opt, index);
    let is_gen = is_generic_card(rel, owner_id_opt);
    let real_owner = is_real_npc_or_virtual(owner_id_opt, index);

    for (idx, sec) in doc.sections.iter().enumerate() {
        if idx > 0 {
            out.push('\n');
        }
        match sec {
            LoreSection::Block { name, body, .. } => {
                let converted = if name == "summary" && real_owner {
                    convert_worldgen_summary_to_v3(
                        body,
                        owner_id_opt.unwrap(),
                        is_gen,
                        &owner_names_norm,
                        index,
                        scanner,
                        rep,
                    )
                } else if name == "occupation" && real_owner && looks_like_standard_occupation(body) {
                    convert_worldgen_occupation_to_v3(
                        body,
                        owner_id_opt.unwrap(),
                        is_gen,
                        &owner_names_norm,
                        index,
                        scanner,
                        rep,
                    )
                } else {
                    convert_lore_prose_to_v3(
                        body,
                        owner_id_opt,
                        is_gen,
                        false,
                        &owner_names_norm,
                        index,
                        scanner,
                        rep,
                    )
                };
                out.push_str(&format!("{{% block {name} %}}{converted}{{% endblock %}}\n"));
            }
            LoreSection::Relationships { items, .. } => {
                let rel_body = render_relationships_v3(
                    items,
                    owner_id_opt,
                    is_gen,
                    &owner_names_norm,
                    index,
                    scanner,
                    rep,
                );
                if rel_body.trim().is_empty() {
                    out.push_str("{% block relationships %}{% endblock %}\n");
                } else {
                    out.push_str(&format!("{{% block relationships %}}\n{rel_body}\n{{% endblock %}}\n"));
                }
            }
        }
    }

    out
}

fn looks_like_standard_occupation(body: &str) -> bool {
    let t = body.trim();
    t.contains("Основная роль —") || t.contains("Текущее местонахождение —")
}

fn convert_worldgen_summary_to_v3(
    body: &str,
    owner_id: &str,
    is_gen: bool,
    owner_names_norm: &HashSet<String>,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    rep: &mut MigrateReport,
) -> String {
    let trimmed = body.trim();
    if !trimmed.starts_with("@self.name") {
        return convert_lore_prose_to_v3(
            body,
            Some(owner_id),
            is_gen,
            false,
            owner_names_norm,
            index,
            scanner,
            rep,
        );
    }

    let base_call = format_obj_simple("npc_summary", owner_id);
    // Preserve rich unique details (migrant origin/reason, custom death timestamp & killer cause)
    let mut extras = Vec::new();
    for sent in split_lore_sentences(trimmed) {
        let s = sent.trim();
        if s.is_empty()
            || s.starts_with("@self.name")
            || s.starts_with("@self.status")
            || s.starts_with("Она несёт повседневную службу")
            || s.starts_with("Он несёт повседневную службу")
            || s.starts_with("Она широко известна")
            || s.starts_with("Он широко известен")
            || s.starts_with("Она имеет крепкую репутацию")
            || s.starts_with("Он имеет крепкую репутацию")
            || s.starts_with("Живёт и действует на ")
            || s.starts_with("Историческое лицо времён ")
        {
            continue;
        }
        if s.starts_with("Переселенец из региона")
            || s.contains("числится погибш")
            || s.contains("погиб")
            || s.contains("причина:")
        {
            let conv = convert_lore_prose_to_v3(
                s,
                Some(owner_id),
                is_gen,
                false,
                owner_names_norm,
                index,
                scanner,
                rep,
            );
            if !conv.trim().is_empty() {
                extras.push(conv.trim().to_string());
            }
        }
    }

    if extras.is_empty() {
        base_call
    } else {
        format!("{base_call} {}", extras.join(" "))
    }
}

fn convert_worldgen_occupation_to_v3(
    body: &str,
    owner_id: &str,
    is_gen: bool,
    owner_names_norm: &HashSet<String>,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    rep: &mut MigrateReport,
) -> String {
    let base_call = format_obj_simple("npc_occupation", owner_id);
    let mut extras = Vec::new();
    for sent in split_lore_sentences(body.trim()) {
        let s = sent.trim();
        if s.is_empty()
            || s.starts_with("Основная роль")
            || s.starts_with("Текущее местонахождение")
            || s.starts_with("Несёт постоянную занятость")
        {
            continue;
        }
        let conv = convert_lore_prose_to_v3(
            s,
            Some(owner_id),
            is_gen,
            false,
            owner_names_norm,
            index,
            scanner,
            rep,
        );
        if !conv.trim().is_empty() {
            extras.push(conv.trim().to_string());
        }
    }
    if extras.is_empty() {
        base_call
    } else {
        format!("{base_call} {}", extras.join(" "))
    }
}

fn split_lore_sentences(text: &str) -> Vec<String> {
    let mut out = Vec::new();
    let mut cur = String::new();
    let mut paren_depth = 0i32;
    let chars: Vec<char> = text.chars().collect();
    let mut i = 0usize;
    while i < chars.len() {
        let ch = chars[i];
        cur.push(ch);
        if ch == '(' {
            paren_depth += 1;
        } else if ch == ')' && paren_depth > 0 {
            paren_depth -= 1;
        } else if ch == '.' && paren_depth == 0 {
            let next_is_space_or_end = i + 1 >= chars.len() || chars[i + 1].is_whitespace();
            let tail_low = cur.trim_end_matches('.').trim();
            let looks_like_abbrev = tail_low.ends_with("зол") || tail_low.ends_with("ур");
            if next_is_space_or_end && !looks_like_abbrev {
                out.push(cur.trim().to_string());
                cur.clear();
            }
        }
        i += 1;
    }
    if !cur.trim().is_empty() {
        out.push(cur.trim().to_string());
    }
    out
}

fn render_relationships_v3(
    items: &[LoreRelItem],
    owner_id_opt: Option<&str>,
    is_gen: bool,
    owner_names_norm: &HashSet<String>,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    rep: &mut MigrateReport,
) -> String {
    let mut lines = Vec::new();
    for item in items {
        match item {
            LoreRelItem::Rel {
                target_id,
                relation,
                tense,
                note,
                raw_line,
                ..
            } => {
                let remapped = remap_or_unwrap_spurious_id(target_id, None, owner_id_opt, index);
                let Some(cid) = remapped.filter(|id| index.is_valid_id(id)) else {
                    let conv = convert_lore_prose_to_v3(
                        raw_line,
                        owner_id_opt,
                        is_gen,
                        false,
                        owner_names_norm,
                        index,
                        scanner,
                        rep,
                    );
                    if !conv.trim().is_empty() {
                        lines.push(if conv.trim_start().starts_with("- ") {
                            conv
                        } else {
                            format!("- {conv}")
                        });
                    }
                    continue;
                };

                let target_ent = index.entities.get(&cid);
                let is_past = *tense == TenseMode::Past
                    || target_ent.map(|e| is_entity_past(e, index)).unwrap_or(false);
                if is_past {
                    rep.dead_or_retired_fixed += 1;
                }

                // Relation label must remain pure descriptive text without `@ref(...)` markup inside JSON
                let clean_rel = strip_lore_tokens_to_display(relation, owner_id_opt, index);
                let norm_rel = normalize_relation_label(&clean_rel);

                if let Some(n) = note {
                    let conv_note = convert_lore_prose_to_v3(
                        n,
                        owner_id_opt,
                        is_gen,
                        false,
                        owner_names_norm,
                        index,
                        scanner,
                        rep,
                    );
                    if conv_note.contains("render_template(") {
                        let base_rel = format_obj_rel(&cid, &norm_rel, None, is_past);
                        lines.push(format!("{base_rel} — {conv_note}"));
                    } else {
                        lines.push(format_obj_rel(&cid, &norm_rel, Some(&conv_note), is_past));
                    }
                } else {
                    lines.push(format_obj_rel(&cid, &norm_rel, None, is_past));
                }
                rep.tags_inserted += 1;
            }
            LoreRelItem::Note { text, .. } => {
                let conv = convert_lore_prose_to_v3(
                    text,
                    owner_id_opt,
                    is_gen,
                    false,
                    owner_names_norm,
                    index,
                    scanner,
                    rep,
                );
                let t = conv.trim();
                if !t.is_empty() {
                    lines.push(if t.starts_with("- ") {
                        t.to_string()
                    } else {
                        format!("- {t}")
                    });
                }
            }
        }
    }
    lines.join("\n")
}

fn strip_lore_tokens_to_display(text: &str, owner_id: Option<&str>, index: &WorldIndex) -> String {
    if !text.contains("@ref(") && !text.contains("@self.") {
        return text.trim().to_string();
    }
    let (tokens, _) = parse_inline_tokens(text, 1);
    if tokens.is_empty() {
        return text.trim().to_string();
    }
    let mut out = String::new();
    let mut cursor = 0usize;
    for tok in tokens {
        let (s, e) = tok.span();
        if s < cursor || e > text.len() {
            continue;
        }
        out.push_str(&text[cursor..s]);
        match &tok {
            LoreInlineToken::Ref(r) => {
                let name = index
                    .entities
                    .get(&r.target_id)
                    .map(|ent| ent.display_name().to_string())
                    .unwrap_or_else(|| r.target_id.clone());
                out.push_str(&name);
            }
            LoreInlineToken::SelfAttr { .. } => {
                if let Some(oid) = owner_id {
                    if let Some(ent) = index.entities.get(oid) {
                        out.push_str(ent.display_name());
                    }
                }
            }
            _ => {}
        }
        cursor = e;
    }
    out.push_str(&text[cursor..]);
    out.trim().to_string()
}

fn convert_lore_prose_to_v3(
    body: &str,
    owner_id: Option<&str>,
    is_generic: bool,
    is_submodule: bool,
    owner_names_norm: &HashSet<String>,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    rep: &mut MigrateReport,
) -> String {
    let block_lang = detect_block_lang(body);
    let default_lang_opt = if block_lang == "en" { Some("en") } else { None };
    let owner_ent = owner_id.and_then(|o| index.entities.get(o));
    let owner_is_past = owner_ent.map(|e| is_entity_past(e, index)).unwrap_or(false);

    // 1. Expand all `.lore` inline tokens (`@ref`, `@self`, `@quest`, `@court`) -> `obj\ref` / `obj\quest`
    let (tokens, _) = parse_inline_tokens(body, 1);
    let mut step1 = String::with_capacity(body.len());
    let mut cursor = 0usize;
    for tok in tokens {
        let (s, e) = tok.span();
        if s < cursor || e > body.len() {
            continue;
        }
        step1.push_str(&body[cursor..s]);
        match tok {
            LoreInlineToken::SelfAttr {
                field,
                case,
                part_first,
                lang_override,
                ..
            } => {
                let eff_lang = lang_override
                    .as_deref()
                    .filter(|l| *l != "ru")
                    .or(default_lang_opt);
                let case_opt = if case == GramCase::Nom {
                    None
                } else {
                    Some(case.as_str())
                };
                match field {
                    SelfField::Name => {
                        if let Some(oid) = owner_id.filter(|o| !o.starts_with("generic:") && index.is_valid_id(o)) {
                            step1.push_str(&format_obj_ref(oid, case_opt, part_first, eff_lang, owner_is_past));
                            rep.tags_inserted += 1;
                        } else if let Some(ent) = owner_ent {
                            step1.push_str(ent.display_name());
                        }
                    }
                    SelfField::Loc => {
                        if let Some(lid) = resolve_owner_loc_id(owner_ent, index) {
                            step1.push_str(&format_obj_ref(&lid, case_opt, false, eff_lang, false));
                            rep.tags_inserted += 1;
                        }
                    }
                    SelfField::Faction => {
                        if let Some(fid) = resolve_owner_fact_id(owner_ent, index) {
                            step1.push_str(&format_obj_ref(&fid, case_opt, false, eff_lang, false));
                            rep.tags_inserted += 1;
                        }
                    }
                    SelfField::Successor => {
                        if let Some(oid) = owner_id {
                            if let Some(rep_id) = index.stock_to_replacement.get(oid) {
                                step1.push_str(&format_obj_ref(rep_id, case_opt, part_first, eff_lang, false));
                                rep.tags_inserted += 1;
                            }
                        }
                    }
                    SelfField::Role => {
                        if let Some(r) = owner_ent.and_then(|e| e.role.as_deref()) {
                            step1.push_str(role_label_ru(r));
                        }
                    }
                    SelfField::Status => {}
                }
            }
            LoreInlineToken::Ref(r) => {
                let eff_lang = r
                    .lang_override
                    .as_deref()
                    .filter(|l| *l != "ru")
                    .or(default_lang_opt);
                let case_opt = if r.case == GramCase::Nom {
                    None
                } else {
                    Some(r.case.as_str())
                };
                if let Some(cid) = remap_or_unwrap_spurious_id(&r.target_id, None, owner_id, index) {
                    let final_id = if r.resolve == ResolveTarget::Successor {
                        index
                            .stock_to_replacement
                            .get(&cid)
                            .cloned()
                            .unwrap_or(cid)
                    } else {
                        cid
                    };
                    if index.is_valid_id(&final_id) {
                        let target_ent = index.entities.get(&final_id);
                        let is_past = r.tense == TenseMode::Past
                            || (r.tense != TenseMode::Current
                                && target_ent.map(|e| is_entity_past(e, index)).unwrap_or(false));
                        step1.push_str(&format_obj_ref(
                            &final_id,
                            case_opt,
                            r.part_first,
                            eff_lang,
                            is_past,
                        ));
                        rep.tags_inserted += 1;
                    }
                }
            }
            LoreInlineToken::Quest { quest_id, show, .. } => {
                if show == "full" {
                    step1.push_str(&format_obj_simple("quest", &quest_id));
                } else {
                    step1.push_str(&format_obj_ref(&quest_id, None, false, default_lang_opt, false));
                }
                rep.tags_inserted += 1;
            }
            LoreInlineToken::Court { hold_faction, .. } => {
                if let Some(fid) = hold_faction {
                    if let Some(hc) = index
                        .hold_courts
                        .values()
                        .find(|c| c.faction_id.as_deref().map(|f| f.eq_ignore_ascii_case(&fid)).unwrap_or(false))
                    {
                        let mut parts = Vec::new();
                        if let Some(jid) = hc.rulers.first() {
                            parts.push(format!(
                                "правитель — {}",
                                format_obj_ref(jid, None, false, default_lang_opt, false)
                            ));
                        }
                        if let Some(sid) = hc.stewards.first() {
                            parts.push(format!(
                                "управитель — {}",
                                format_obj_ref(sid, None, false, default_lang_opt, false)
                            ));
                        }
                        if let Some(mid) = hc.court_mages.first() {
                            parts.push(format!(
                                "придворный маг — {}",
                                format_obj_ref(mid, None, false, default_lang_opt, false)
                            ));
                        }
                        step1.push_str(&parts.join(", "));
                    }
                }
            }
        }
        cursor = e;
    }
    step1.push_str(&body[cursor..]);

    // 2. Clean any trailing spaces before newlines left by removed `@self.status`
    let step1_clean = cleanup_spacing_after_removals(&step1);

    // 3. Upgrade any stray legacy `{# ... #}` tags if present, then wrap bare entities with MorphologyScanner
    let step2 = convert_legacy_tags_to_v3(
        &step1_clean,
        block_lang,
        owner_id,
        is_submodule,
        index,
        rep,
    );
    auto_wrap_unlinked_v3(
        &step2,
        owner_id,
        owner_names_norm,
        is_generic,
        is_submodule,
        index,
        scanner,
        rep,
    )
}

fn migrate_prompt_text_to_v3(
    raw: &str,
    path: &Path,
    rel: &str,
    lyr: &str,
    is_submodule: bool,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    rep: &mut MigrateReport,
) -> String {
    let mut updated = raw.to_string();

    // 1. Resolve owner and enforce SkyLive LoreObject header (preserving SkyLive Migrant/Resident on line 1)
    let card0 = parse_card_text(&path.to_string_lossy(), rel, lyr, &updated);
    let mut resolved_owner = card0
        .header
        .owner_id
        .clone()
        .and_then(|id| remap_or_unwrap_spurious_id(&id, None, None, index))
        .filter(|id| index.is_valid_id(id));

    if resolved_owner.is_none() && !is_submodule {
        resolved_owner = resolve_owner_for_file(rel, index);
    }

    if !is_submodule {
        if let Some(ref oid) = resolved_owner {
            let with_hdr = apply_v3_header(&updated, oid, index);
            if with_hdr != updated {
                updated = with_hdr;
                rep.headers_bound += 1;
            }
        }
    }

    let owner_id_opt = resolved_owner.as_deref();
    let owner_names_norm = collect_owner_names(owner_id_opt, index);
    let is_gen = is_generic_card(rel, owner_id_opt);

    if is_submodule {
        let conv = migrate_submodule_body(&updated, rel, owner_id_opt, &owner_names_norm, index, scanner, rep);
        return conv;
    }

    // 2. Process each {% block %} body independently
    let card1 = parse_card_text(&path.to_string_lossy(), rel, lyr, &updated);
    if card1.blocks.is_empty() {
        let lang = detect_block_lang(&updated);
        let step1 = convert_legacy_tags_to_v3(&updated, lang, owner_id_opt, false, index, rep);
        return auto_wrap_unlinked_v3(
            &step1,
            owner_id_opt,
            &owner_names_norm,
            is_gen,
            false,
            index,
            scanner,
            rep,
        );
    }

    let mut edits: Vec<(usize, usize, String)> = Vec::new();
    for b in &card1.blocks {
        let block_lang = detect_block_lang(&b.content);
        let cleaned = strip_bogus_cell_tags(&b.content, index);
        let fixed_dead = rewrite_dead_retired_phrases_v3(&cleaned, owner_id_opt, index, rep);
        let step_tags =
            convert_legacy_tags_to_v3(&fixed_dead, block_lang, owner_id_opt, false, index, rep);
        let step_obj = auto_wrap_unlinked_v3(
            &step_tags,
            owner_id_opt,
            &owner_names_norm,
            is_gen,
            false,
            index,
            scanner,
            rep,
        );
        if step_obj != b.content {
            edits.push((b.body_start, b.body_end, step_obj));
        }
    }

    edits.sort_by(|a, b| b.0.cmp(&a.0));
    let mut out = updated;
    for (s, e, nb) in edits {
        if s <= e && e <= out.len() {
            out.replace_range(s..e, &nb);
        }
    }
    out
}

fn migrate_submodule_body(
    raw: &str,
    rel: &str,
    owner_id_opt: Option<&str>,
    owner_names_norm: &HashSet<String>,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    rep: &mut MigrateReport,
) -> String {
    let is_rumors = rel.contains("0136_skylive_live_rumors");
    let mut out_lines = Vec::new();
    let contract_re = Regex::new(
        r"^(?P<pfx>\s*-\s*Открытый контракт:\s*)(?P<title>.+?)\s*\{#\s*(?P<qid>dyn:quest:[^|}\s]+)\s*#\}\s*(?P<tail>.*)$",
    )
    .ok();

    for line in raw.lines() {
        let trimmed = line.trim();
        // Leave pure Inja control lines completely untouched
        if trimmed.starts_with("{%") || trimmed.starts_with("{#") {
            out_lines.push(line.to_string());
            continue;
        }
        if is_rumors {
            if let Some(ref cre) = contract_re {
                if let Some(caps) = cre.captures(line) {
                    let pfx = &caps["pfx"];
                    let qid_raw = caps["qid"].trim();
                    let tail = caps["tail"].trim();
                    let qid = normalize_canonical_id(qid_raw)
                        .map(|(_, c)| c)
                        .unwrap_or_else(|| qid_raw.to_string());
                    if index.is_valid_id(&qid) {
                        let ref_call = format_obj_ref(&qid, None, false, None, false);
                        let quest_call = format_obj_simple("quest", &qid);
                        let tail_part = if tail.is_empty() {
                            String::new()
                        } else {
                            format!(" {tail}")
                        };
                        out_lines.push(format!("{pfx}{ref_call}{tail_part} {quest_call}"));
                        rep.tags_inserted += 2;
                        continue;
                    }
                }
            }
        }

        let lang = detect_block_lang(line);
        let step1 = convert_legacy_tags_to_v3(line, lang, owner_id_opt, true, index, rep);
        let step2 = auto_wrap_unlinked_v3(
            &step1,
            owner_id_opt,
            owner_names_norm,
            false,
            true,
            index,
            scanner,
            rep,
        );
        out_lines.push(step2);
    }

    let mut res = out_lines.join("\n");
    if raw.ends_with('\n') && !res.ends_with('\n') {
        res.push('\n');
    }
    res
}

fn convert_legacy_tags_to_v3(
    text: &str,
    lang: &str,
    owner_id: Option<&str>,
    is_submodule: bool,
    index: &WorldIndex,
    rep: &mut MigrateReport,
) -> String {
    let cleaned = strip_bogus_cell_tags(text, index);
    let tags = parse_lore_tags(&cleaned);
    if tags.is_empty() {
        return cleaned;
    }

    let lang_opt = if lang == "en" { Some("en") } else { None };
    let mut replacements: Vec<(usize, usize, String)> = Vec::new();

    for tag in &tags {
        let prefix = &cleaned[..tag.start_byte];
        let trimmed_keep_paren =
            prefix.trim_end_matches(|c: char| matches!(c, ' ' | '\t' | '»' | '"' | '\''));
        let trimmed_no_paren = trimmed_keep_paren
            .trim_end_matches(|c: char| matches!(c, ' ' | '\t' | '»' | '"' | '\'' | ')'));

        let remapped = remap_or_unwrap_spurious_id(
            &tag.canonical_id,
            trimmed_no_paren.split_whitespace().last(),
            owner_id,
            index,
        );

        let Some(cid) = remapped else {
            let cs = trim_space_before(&cleaned, tag.start_byte);
            replacements.push((cs, tag.end_byte, String::new()));
            continue;
        };

        let Some(ent) = index.entities.get(&cid) else {
            let cs = trim_space_before(&cleaned, tag.start_byte);
            replacements.push((cs, tag.end_byte, String::new()));
            continue;
        };

        let (used_prefix, (surf_start, surface)) = {
            let first_try = find_preceding_entity_span(trimmed_keep_paren, ent, lang);
            if !first_try.1.is_empty() || trimmed_keep_paren.len() == trimmed_no_paren.len() {
                (trimmed_keep_paren, first_try)
            } else {
                (
                    trimmed_no_paren,
                    find_preceding_entity_span(trimmed_no_paren, ent, lang),
                )
            }
        };

        let is_past = if tag.is_past {
            true
        } else if ent.kind == EntityKind::Npc && is_entity_past(ent, index) {
            let is_owner_self = !is_submodule && owner_id == Some(ent.canonical_id.as_str());
            !is_owner_self || is_historical_line(&cleaned[..tag.end_byte])
        } else {
            false
        };

        let (case, part_first) = if !surface.is_empty() {
            detect_case_and_part(surface, ent, lang)
        } else {
            (GramCase::Nom, false)
        };
        let case_opt = if case == GramCase::Nom {
            None
        } else {
            Some(case.as_str())
        };
        let call = format_obj_ref(&ent.canonical_id, case_opt, part_first, lang_opt, is_past);

        if !surface.is_empty() {
            let space_before = trim_space_before(&cleaned, tag.start_byte);
            let between = if space_before >= used_prefix.len() {
                &cleaned[used_prefix.len()..space_before]
            } else {
                ""
            };
            replacements.push((surf_start, tag.end_byte, format!("{call}{between}")));
            rep.tags_inserted += 1;
        } else {
            // Legacy mis-placed tag with no matching preceding name: drop bare `{# ... #}` comment cleanly
            let cs = trim_space_before(&cleaned, tag.start_byte);
            replacements.push((cs, tag.end_byte, String::new()));
        }
    }

    replacements.sort_by_key(|r| (r.0, r.1));
    let mut out = String::with_capacity(cleaned.len());
    let mut cursor = 0usize;
    for (s, e, rep_str) in replacements {
        if s < cursor || e > cleaned.len() || s > e {
            continue;
        }
        out.push_str(&cleaned[cursor..s]);
        out.push_str(&rep_str);
        cursor = e;
    }
    out.push_str(&cleaned[cursor..]);
    out
}

fn auto_wrap_unlinked_v3(
    text: &str,
    owner_id: Option<&str>,
    owner_names_norm: &HashSet<String>,
    is_generic: bool,
    is_submodule: bool,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    rep: &mut MigrateReport,
) -> String {
    let block_lang = detect_block_lang(text);
    let lang_opt = if block_lang == "en" { Some("en") } else { None };
    let mentions = scanner.find_unlinked_v3(text, owner_id, owner_names_norm, is_generic);
    if mentions.is_empty() {
        return text.to_string();
    }

    let owner_is_past = owner_id
        .and_then(|o| index.entities.get(o))
        .map(|e| is_entity_past(e, index))
        .unwrap_or(false);

    // Filter overlapping hits strictly right-to-left
    let mut sorted = mentions;
    sorted.sort_by(|a, b| a.span_start.cmp(&b.span_start).then(b.span_end.cmp(&a.span_end)));
    let mut non_overlapping = Vec::new();
    let mut last_end = 0usize;
    for um in sorted {
        if um.span_start < last_end || um.span_end > text.len() || um.span_start >= um.span_end {
            continue;
        }
        last_end = um.span_end;
        non_overlapping.push(um);
    }

    let mut out = text.to_string();
    for um in non_overlapping.into_iter().rev() {
        // Prefer owner entity if multiple homonyms share this surface
        let chosen_hit = owner_id
            .and_then(|oid| um.hits.iter().find(|h| h.canonical_id == oid))
            .unwrap_or(&um.hits[0]);
        let Some(ent) = index.entities.get(&chosen_hit.canonical_id) else {
            continue;
        };

        let mut replace_end = um.span_end;
        let tail = &out[um.span_end..];
        let (case, part_first) = if block_lang == "en"
            && (tail.starts_with("'s") || tail.starts_with("’s"))
            && !tail[2..]
                .chars()
                .next()
                .map(|c| c.is_alphanumeric())
                .unwrap_or(false)
        {
            let apos_len = if tail.starts_with("’s") {
                "’s".len()
            } else {
                2
            };
            replace_end = um.span_end + apos_len;
            let (_, pf) = detect_case_and_part(&um.span_text, ent, "en");
            (GramCase::Poss, pf)
        } else {
            detect_case_and_part(&um.span_text, ent, block_lang)
        };

        let is_past = if ent.kind == EntityKind::Npc && is_entity_past(ent, index) {
            if !is_submodule && owner_id == Some(ent.canonical_id.as_str()) {
                owner_is_past
            } else {
                true
            }
        } else {
            false
        };
        if is_past {
            rep.dead_or_retired_fixed += 1;
        }

        let case_opt = if case == GramCase::Nom {
            None
        } else {
            Some(case.as_str())
        };
        let obj_call = format_obj_ref(&ent.canonical_id, case_opt, part_first, lang_opt, is_past);
        out.replace_range(um.span_start..replace_end, &obj_call);
        rep.tags_inserted += 1;
    }

    out
}

fn rewrite_dead_retired_phrases_v3(
    text: &str,
    owner_id: Option<&str>,
    index: &WorldIndex,
    rep: &mut MigrateReport,
) -> String {
    let Some(oid) = owner_id else {
        return text.to_string();
    };
    let Some(owner_ent) = index.entities.get(oid) else {
        return text.to_string();
    };

    let mut out = text.to_string();
    if owner_ent.alive == Some(false) && out.contains("Живёт и действует на") {
        let obj_ref = format_obj_ref(oid, None, false, None, true);
        out = out.replace(
            "Живёт и действует на 17 Последнего зерна, 4Э 211, 08:00, сохраняя верность укладу",
            &format!("Погиб(ла) в хрониках SkyLive {obj_ref}; ранее следовал(а) укладу"),
        );
        out = out.replace(
            "Живёт и действует на",
            &format!("Погиб(ла) в хрониках SkyLive {obj_ref} (архив на"),
        );
        rep.dead_or_retired_fixed += 1;
    } else if let Some(rep_id) = index.stock_to_replacement.get(oid) {
        if out.contains("Живёт и действует на ") {
            if let Some(pos) = out.find("Живёт и действует на ") {
                let past_ref = format_obj_ref(oid, None, false, None, true);
                let succ_ref = format_obj_ref(rep_id, None, false, None, false);
                out.replace_range(
                    pos..,
                    &format!(
                        "Историческое лицо времён 4Э 201 {past_ref}; к 4Э 211 ушёл со сцены, а его прежние обязанности теперь исполняет {succ_ref}."
                    ),
                );
                rep.dead_or_retired_fixed += 1;
            }
        }
    }
    out
}

fn apply_v3_header(raw: &str, owner_id: &str, index: &WorldIndex) -> String {
    let obj_hdr = format_lore_object_header(owner_id, index);
    let lines: Vec<&str> = raw.lines().collect();
    if let Some(first) = lines.first() {
        let t = first.trim();
        if t.starts_with("{#- SkyLive Migrant") || t.starts_with("{#- SkyLive Resident") {
            let mut l1 = (*first).to_string();
            if t.starts_with("{#- SkyLive Migrant") {
                if let Some(live_gen) = index.entities.get(owner_id).and_then(|e| e.migrant_generation) {
                    if let Some(idx_g) = l1.find("Gen=") {
                        let tail = &l1[idx_g + 4..];
                        let digits_len = tail.chars().take_while(|c| c.is_ascii_digit()).count();
                        if digits_len > 0 {
                            l1.replace_range(idx_g + 4..idx_g + 4 + digits_len, &live_gen.to_string());
                        }
                    }
                }
            }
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
            let rest = lines[skip..].join("\n");
            let rest_trim = rest.trim_start_matches('\n');
            return format!("{l1}\n{obj_hdr}\n\n{rest_trim}\n");
        }
        if t.starts_with("{#- SkyLive LoreObject")
            || t.starts_with("{#- SkyLive LoreCard")
            || t.starts_with("{#- SkyLive LoreCompiled")
            || t.starts_with("{#- SkyLive Character")
        {
            let rest = lines[1..].join("\n");
            let rest_trim = rest.trim_start_matches('\n');
            return format!("{obj_hdr}\n\n{rest_trim}\n");
        }
    }
    format!("{obj_hdr}\n\n{raw}")
}

fn cleanup_spacing_after_removals(s: &str) -> String {
    let mut lines = Vec::new();
    for line in s.lines() {
        let mut t = line.trim_end().to_string();
        while t.contains("  ") {
            t = t.replace("  ", " ");
        }
        lines.push(t);
    }
    lines.join("\n")
}

fn resolve_owner_loc_id(ent_opt: Option<&EntityRecord>, index: &WorldIndex) -> Option<String> {
    let ent = ent_opt?;
    let raw = ent.home_terrain_id.as_deref()?;
    if raw.starts_with("loc:") && index.entities.contains_key(raw) {
        return Some(raw.to_string());
    }
    index.terrain_to_loc.get(raw).cloned()
}

fn resolve_owner_fact_id(ent_opt: Option<&EntityRecord>, index: &WorldIndex) -> Option<String> {
    let ent = ent_opt?;
    let raw = ent.faction_id.as_deref()?;
    if raw.starts_with("fact:") && index.entities.contains_key(raw) {
        return Some(raw.to_string());
    }
    index
        .terrain_to_loc
        .get(&format!("FACTION:{raw}"))
        .cloned()
}

pub fn resolve_owner_for_file(rel_path: &str, index: &WorldIndex) -> Option<String> {
    let fname = Path::new(rel_path)
        .file_name()
        .and_then(|s| s.to_str())?
        .to_ascii_lowercase();

    if let Some(hit) = index.prompt_file_to_id.get(&fname) {
        if index.is_valid_id(hit) {
            return Some(hit.clone());
        }
    }

    let stem = fname.trim_end_matches(".prompt");
    if fname.ends_with("_generic.prompt") {
        return Some(format!("generic:{stem}"));
    }
    if fname.ends_with("_special.prompt") {
        return Some("virtual:Player".to_string());
    }
    if fname.ends_with("_virtual.prompt") {
        let base_stem = stem.trim_end_matches("_virtual").replace('_', " ");
        for ent in index.entities.values() {
            if ent.kind == EntityKind::Virtual
                && (normalize_lookup(&ent.name_en) == normalize_lookup(&base_stem)
                    || normalize_lookup(&ent.editor_id) == normalize_lookup(&base_stem))
            {
                return Some(ent.canonical_id.clone());
            }
        }
    }

    if let Some((name_part, hex_part)) = stem.rsplit_once('_') {
        if (1..=4).contains(&hex_part.len()) && hex_part.chars().all(|c| c.is_ascii_hexdigit()) {
            let hex3 = format!("{:0>3}", hex_part.to_ascii_uppercase());
            let clean_q = normalize_lookup(&name_part.replace('_', " ").replace('-', " "));

            if let Some(cands) = index.hex3_to_ids.get(&hex3) {
                let mut best: Option<(f64, &str)> = None;
                for cid in cands {
                    if let Some(ent) = index.entities.get(cid) {
                        for cand_n in [&ent.name_en, &ent.name_ru, &ent.editor_id]
                            .into_iter()
                            .chain(ent.aliases.iter())
                        {
                            let cn = normalize_lookup(&cand_n.replace('-', " "));
                            if cn.is_empty() {
                                continue;
                            }
                            let sim = if cn == clean_q {
                                1.0
                            } else {
                                strsim::jaro_winkler(&clean_q, &cn)
                            };
                            if sim >= 0.72 && best.map(|(s, _)| sim > s).unwrap_or(true) {
                                best = Some((sim, cid.as_str()));
                            }
                        }
                    }
                }
                if let Some((_, best_id)) = best {
                    return Some(best_id.to_string());
                }
            }

            let direct_hits = index.lookup_name(&clean_q);
            if let Some(npc) = direct_hits.iter().find(|e| e.kind == EntityKind::Npc) {
                return Some(npc.canonical_id.clone());
            }
            if let Some(virt) = direct_hits.iter().find(|e| e.kind == EntityKind::Virtual) {
                return Some(virt.canonical_id.clone());
            }

            let mut best_ent: Option<(f64, &str)> = None;
            for ent in index.entities.values() {
                if !matches!(ent.kind, EntityKind::Npc | EntityKind::Virtual) {
                    continue;
                }
                for cand_n in [&ent.name_en, &ent.editor_id]
                    .into_iter()
                    .chain(ent.aliases.iter())
                {
                    let cn = normalize_lookup(&cand_n.replace('-', " "));
                    if cn.is_empty() {
                        continue;
                    }
                    let sim = strsim::jaro_winkler(&clean_q, &cn);
                    if sim >= 0.86 && best_ent.map(|(s, _)| sim > s).unwrap_or(true) {
                        best_ent = Some((sim, ent.canonical_id.as_str()));
                    }
                }
            }
            if let Some((_, bid)) = best_ent {
                return Some(bid.to_string());
            }

            if name_part == "afflicted" || rel_path.contains("overlay/prompts/characters") {
                return Some(format!("generic:{stem}"));
            }
        }
    }

    None
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn migrates_overlay_and_worldgen_cards_to_v3_objects() {
        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let idx = WorldIndex::load_or_build(&data_dir, false).unwrap();
        let scanner = MorphologyScanner::build(&idx);

        for fname in [
            "proventus_avenicci_67D.prompt",
            "afflicted_generic.prompt",
            "azura_virtual.prompt",
            "player_special.prompt",
            "barbas_535.prompt",
        ] {
            let resolved = resolve_owner_for_file(fname, &idx);
            assert!(resolved.is_some(), "failed to resolve owner for {fname}");
        }

        let tmp = std::env::temp_dir().join("skylive_lorec_migrator_v3_test");
        let _ = fs::remove_dir_all(&tmp);
        let ov_dir = tmp.join("SKSE/Plugins/SkyrimNet/overlay/prompts/characters");
        fs::create_dir_all(&ov_dir).unwrap();
        let card_p = ov_dir.join("lydia_C94.prompt");
        fs::write(
            &card_p,
            "{% block summary %}Лидия {# npc:skyrim.esm:0x0A2C8E #} служит в Вайтране у Балгруфа.{ % endblock %}".replace("{ % endblock %}", "{% endblock %}"),
        )
        .unwrap();

        let rep = migrate_single_file(&tmp, &idx, &scanner, &card_p).unwrap();
        assert_eq!(rep.files_modified, 1);
        let migrated = fs::read_to_string(&card_p).unwrap();
        assert!(migrated.starts_with("{#- SkyLive LoreObject Owner=npc:skyrim.esm:0x0A2C8E"), "{migrated}");
        assert!(!migrated.contains("{# npc:"), "legacy comments must be gone: {migrated}");
        assert!(migrated.contains("obj\\\\ref"), "expected obj\\ref calls: {migrated}");
        assert!(migrated.contains("loc:skyrim.esm:0x018A56"), "expected Whiterun bound: {migrated}");

        let _ = fs::remove_dir_all(&tmp);
    }
}
