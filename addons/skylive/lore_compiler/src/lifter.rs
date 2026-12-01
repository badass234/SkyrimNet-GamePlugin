use crate::compiler::{
    lore_path_for_prompt_entry, lore_src_root, prompt_target_for_lore, validate_lore_doc,
};
use crate::lore_ir::{
    format_lore_doc, format_ref_token, mask_lore_tokens, parse_lore_file, LoreDoc, LoreHeader,
    LoreRelItem, LoreSection, ResolveTarget, TenseMode,
};
use crate::morphology_ru::{
    detect_case_and_part, inflect_entity_name, GramCase, MorphologyScanner,
};
use crate::syntax::{parse_card_file, parse_lore_tags};
use crate::tes5::has_cyrillic;
use crate::types::{EntityKind, EntityRecord, PromptCard};
use crate::validator::{discover_lore_files, LayerSelect};
use crate::world_index::{normalize_lookup, WorldIndex};
use rayon::prelude::*;
use regex::Regex;
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Default)]
pub struct LiftReport {
    pub files_scanned: usize,
    pub files_written: usize,
    pub unchanged: usize,
    pub remaining_errors: usize,
}

pub fn lift_workspace(
    game_data: &Path,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
    layer: LayerSelect,
    single_file: Option<&Path>,
) -> anyhow::Result<LiftReport> {
    let inputs: Vec<(PathBuf, String, String)> = if let Some(sf) = single_file {
        let s = sf.to_string_lossy();
        let lyr = if s.contains("overlay") {
            "overlay"
        } else {
            "worldgen"
        }
        .to_string();
        let rel = sf
            .strip_prefix(game_data)
            .unwrap_or(sf)
            .to_string_lossy()
            .to_string();
        vec![(sf.to_path_buf(), lyr, rel)]
    } else {
        discover_lore_files(game_data, layer)
    };

    let root = lore_src_root(game_data);
    fs::create_dir_all(&root)?;

    let lifted: Vec<(PathBuf, String, usize)> = inputs
        .par_iter()
        .filter_map(|(path, lyr, rel)| {
            let card = parse_card_file(path, lyr, rel).ok()?;
            let (lore_path, lore_rel) = lore_path_for_prompt_entry(game_data, path, lyr);
            let doc = lift_card_to_lore(&card, &lore_path, &lore_rel, index, scanner);
            let formatted = format_lore_doc(&doc);
            let diags = validate_lore_doc(&doc, index, scanner);
            Some((lore_path, formatted, diags.len()))
        })
        .collect();

    let mut rep = LiftReport {
        files_scanned: inputs.len(),
        ..Default::default()
    };

    for (lore_path, text, errs) in lifted {
        rep.remaining_errors += errs;
        if let Ok(existing) = fs::read_to_string(&lore_path) {
            if existing == text {
                rep.unchanged += 1;
                continue;
            }
        }
        if let Some(par) = lore_path.parent() {
            fs::create_dir_all(par)?;
        }
        let tmp = lore_path.with_extension("lore.tmp");
        fs::write(&tmp, &text)?;
        fs::rename(&tmp, &lore_path)?;
        rep.files_written += 1;
    }

    Ok(rep)
}

pub fn lift_single_to_lore_path(
    game_data: &Path,
    prompt_path: &Path,
    target_lore_path: &Path,
    layer: &str,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
) -> anyhow::Result<usize> {
    let rel = prompt_path
        .strip_prefix(game_data)
        .unwrap_or(prompt_path)
        .to_string_lossy()
        .to_string();
    let card = parse_card_file(prompt_path, layer, &rel)?;
    let lore_rel = target_lore_path
        .strip_prefix(&lore_src_root(game_data))
        .unwrap_or(target_lore_path)
        .to_string_lossy()
        .to_string();
    let doc = lift_card_to_lore(&card, target_lore_path, &lore_rel, index, scanner);
    let formatted = format_lore_doc(&doc);
    let diags = validate_lore_doc(&doc, index, scanner);
    if let Some(par) = target_lore_path.parent() {
        fs::create_dir_all(par)?;
    }
    let tmp = target_lore_path.with_extension("lore.tmp");
    fs::write(&tmp, &formatted)?;
    fs::rename(&tmp, target_lore_path)?;
    Ok(diags.len())
}

pub fn lift_card_to_lore(
    card: &PromptCard,
    lore_path: &Path,
    lore_rel: &str,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
) -> LoreDoc {
    let is_submodule = card.rel_path.contains("submodules/");
    let lang = if has_cyrillic(&card.raw_text) {
        "ru".to_string()
    } else {
        "en".to_string()
    };

    let mut preserve_header: Option<String> = None;
    let mut migrant_slot: Option<u32> = None;
    for line in card.raw_text.lines().take(4) {
        let t = line.trim();
        if t.starts_with("{#- SkyLive Migrant") || t.starts_with("{#- SkyLive Resident") {
            preserve_header = Some(t.to_string());
            if let Some(idx_s) = t.find("Slot=") {
                let tail = &t[idx_s + 5..];
                let num_s: String = tail.chars().take_while(|c| c.is_ascii_digit()).collect();
                if let Ok(n) = num_s.parse::<u32>() {
                    migrant_slot = Some(n);
                }
            }
            break;
        }
    }

    let owner_id = card.header.owner_id.clone();
    let header = LoreHeader {
        is_submodule,
        owner_id: owner_id.clone(),
        raw_owner: owner_id.clone(),
        layer: card.layer.clone(),
        lang: lang.clone(),
        migrant_slot,
        migrant_gen: card.header.migrant_generation,
        preserve_header,
    };

    let owner_ent = owner_id.as_deref().and_then(|oid| index.entities.get(oid));
    let mut sections = Vec::new();

    for blk in &card.blocks {
        if blk.name == "relationships" {
            let items = lift_relationships_block(
                &blk.content,
                &lang,
                owner_id.as_deref(),
                index,
            );
            sections.push(LoreSection::Relationships {
                items,
                start_line: blk.start_line,
            });
        } else {
            let mut body = lift_prose_block(
                &blk.content,
                &blk.name,
                &lang,
                owner_id.as_deref(),
                owner_ent,
                index,
            );
            body = replace_self_mentions_in_block(body, &blk.name, &lang, owner_ent);
            sections.push(LoreSection::Block {
                name: blk.name.clone(),
                body,
                start_line: blk.start_line,
            });
        }
    }

    let mut doc = LoreDoc {
        path: lore_path.to_string_lossy().to_string(),
        rel_path: lore_rel.to_string(),
        layer: card.layer.clone(),
        raw_text: String::new(),
        header,
        sections,
    };

    // Second pass: if validate_lore_doc detects any clear unambiguous unlinked entity mentions, lift them to @ref(...)
    lift_remaining_unlinked_in_doc(&mut doc, index, scanner);
    doc
}

fn lift_relationships_block(
    content: &str,
    lang: &str,
    owner_id: Option<&str>,
    index: &WorldIndex,
) -> Vec<LoreRelItem> {
    let mut items = Vec::new();
    let owner_ent = owner_id.and_then(|o| index.entities.get(o));
    let cleaned = strip_bogus_cell_tags(content, index);

    for (idx, raw_line) in cleaned.lines().enumerate() {
        let t = raw_line.trim();
        if t.is_empty() {
            continue;
        }
        let bullet = t.strip_prefix("- ").unwrap_or(t).trim();
        if bullet.is_empty() {
            continue;
        }

        if let Some(rel_item) = try_parse_bullet_as_rel(bullet, idx + 1, lang, owner_id, owner_ent, index) {
            items.push(rel_item);
        } else {
            let lifted_note = lift_inline_tags(bullet, lang, owner_id, owner_ent, index);
            items.push(LoreRelItem::Note {
                text: lifted_note,
                line: idx + 1,
                raw_line: raw_line.to_string(),
            });
        }
    }
    items
}

fn try_parse_bullet_as_rel(
    bullet: &str,
    line_no: usize,
    lang: &str,
    owner_id: Option<&str>,
    owner_ent: Option<&EntityRecord>,
    index: &WorldIndex,
) -> Option<LoreRelItem> {
    let tags = parse_lore_tags(bullet);
    let first_tag = tags.first()?;
    let target_ent = index.entities.get(&first_tag.canonical_id)?;

    let before_tag = bullet[..first_tag.start_byte].trim();
    // Target must own the prefix before first_tag (no extra prose like "Купцы " or multiple people "Serana and Valerica")
    if !surface_matches_entity(before_tag, target_ent) {
        return None;
    }

    let after_tag = bullet[first_tag.end_byte..].trim_start();
    // Case 1: "- Target {# id #} (<paren>)[: <note>]"
    if let Some(after_open) = after_tag.strip_prefix('(') {
        let close_idx = find_paren_end_in_bullet(after_tag, 0)?;
        let paren_inner = after_open[..close_idx - 1].trim();
        let after_paren = after_tag[close_idx + 1..].trim_start();

        // Check if resident neighbor (`(роль, «Локация {# loc:... #}»): note`) vs status worldgen line (`(..., статус: ...)` without `: note`)
        if let Some(note_raw) = after_paren.strip_prefix(':') {
            let note_trim = note_raw.trim();
            let has_loc_tag_only = paren_inner.contains("{# loc:") && !paren_inner.contains("близкий") && !paren_inner.contains("Employer");
            let relation = if has_loc_tag_only {
                "сосед".to_string()
            } else {
                let raw_rel = paren_inner.split(',').next().unwrap_or("связь").trim();
                let norm_rel = normalize_relation_label(raw_rel);
                lift_inline_tags(&norm_rel, lang, owner_id, owner_ent, index)
            };
            let lifted_note = lift_inline_tags(note_trim, lang, owner_id, owner_ent, index);
            return Some(LoreRelItem::Rel {
                target_id: target_ent.canonical_id.clone(),
                raw_target: first_tag.raw_id.clone(),
                expected_kind: Some(target_ent.kind),
                relation,
                tense: TenseMode::Auto,
                note: if lifted_note.is_empty() { None } else { Some(lifted_note) },
                line: line_no,
                raw_line: bullet.to_string(),
            });
        }

        // Worldgen status bullet with NO trailing `: note`
        if after_paren.is_empty() {
            let rel_first = paren_inner.split(',').next().unwrap_or("связь").trim();
            let norm_rel = normalize_relation_label(rel_first);
            let relation = lift_inline_tags(&norm_rel, lang, owner_id, owner_ent, index);
            return Some(LoreRelItem::Rel {
                target_id: target_ent.canonical_id.clone(),
                raw_target: first_tag.raw_id.clone(),
                expected_kind: Some(target_ent.kind),
                relation,
                tense: TenseMode::Auto,
                note: None,
                line: line_no,
                raw_line: bullet.to_string(),
            });
        }
        return None;
    }

    // Case 2: "- Target {# id #}: <note>"
    if let Some(note_raw) = after_tag.strip_prefix(':') {
        let note_trim = note_raw.trim();
        let lifted_note = lift_inline_tags(note_trim, lang, owner_id, owner_ent, index);
        return Some(LoreRelItem::Rel {
            target_id: target_ent.canonical_id.clone(),
            raw_target: first_tag.raw_id.clone(),
            expected_kind: Some(target_ent.kind),
            relation: "связь".to_string(),
            tense: TenseMode::Auto,
            note: if lifted_note.is_empty() { None } else { Some(lifted_note) },
            line: line_no,
            raw_line: bullet.to_string(),
        });
    }

    None
}

fn find_paren_end_in_bullet(s: &str, open: usize) -> Option<usize> {
    let mut depth = 0i32;
    for (rel, ch) in s[open..].char_indices() {
        match ch {
            '(' => depth += 1,
            ')' => {
                depth -= 1;
                if depth == 0 {
                    return Some(open + rel);
                }
            }
            _ => {}
        }
    }
    None
}

pub fn normalize_relation_label(raw: &str) -> String {
    match raw.trim() {
        "Employer" | "employer" => "наниматель".to_string(),
        "Employee" | "employee" => "работник".to_string(),
        "Debtor" | "debtor" => "должник".to_string(),
        "Rival" | "rival" => "соперник".to_string(),
        "Spouse" | "spouse" => "супруг".to_string(),
        "Sibling" | "sibling" => "родственник".to_string(),
        "Parent" | "parent" => "родитель".to_string(),
        "Child" | "child" => "ребёнок".to_string(),
        other if !other.is_empty() => other.to_string(),
        _ => "связь".to_string(),
    }
}

fn surface_matches_entity(surface: &str, ent: &EntityRecord) -> bool {
    let ns = normalize_lookup(surface);
    if ns.is_empty() {
        return false;
    }
    for cand in [&ent.name_ru, &ent.name_en]
        .into_iter()
        .chain(ent.aliases.iter())
    {
        let nc = normalize_lookup(cand);
        if nc.is_empty() {
            continue;
        }
        if nc == ns || strsim::jaro_winkler(&nc, &ns) >= 0.88 {
            return true;
        }
    }
    false
}

fn lift_prose_block(
    content: &str,
    block_name: &str,
    lang: &str,
    owner_id: Option<&str>,
    owner_ent: Option<&EntityRecord>,
    index: &WorldIndex,
) -> String {
    let mut text = strip_bogus_cell_tags(content, index);

    // Strip retired historical suffix in summary -> @self.status
    if block_name == "summary" {
        if let Some(oid) = owner_id {
            if index.stock_to_replacement.contains_key(oid) {
                let hist_re = Regex::new(
                    r"Историческое лицо времён 4Э 201 \{#[^#]+#\};\s*к 4Э 211[^\n]*?(?:\{#[^#]+#\})?\.",
                )
                .unwrap();
                text = hist_re.replace_all(&text, "@self.status").to_string();
            }
        }
    }

    // Strip any accidental glued letter after legacy replacement tags ("{# npc:... #}а")
    let glued_re = Regex::new(r"(#\})([а-яё])(\b|[.,;:!?\)\s])").unwrap();
    text = glued_re.replace_all(&text, "$1$3").to_string();

    lift_inline_tags(&text, lang, owner_id, owner_ent, index)
}

pub fn strip_bogus_cell_tags(text: &str, index: &WorldIndex) -> String {
    let tags = parse_lore_tags(text);
    if tags.is_empty() {
        return text.to_string();
    }
    let mut out = String::with_capacity(text.len());
    let mut cursor = 0usize;
    for t in tags {
        let is_bogus_cell = t.canonical_id == "loc:skyrim.esm:0x0961FF"
            || index
                .entities
                .get(&t.canonical_id)
                .map(|e| {
                    e.kind == EntityKind::Loc
                        && e.record_type == "CELL"
                        && !e.name_ru.contains(' ')
                        && e.name_ru.chars().count() > 0
                })
                .unwrap_or(false);
        if is_bogus_cell {
            let cut_start = if t.start_byte > 0 && text.as_bytes()[t.start_byte - 1] == b' ' {
                t.start_byte - 1
            } else {
                t.start_byte
            };
            if cut_start >= cursor {
                out.push_str(&text[cursor..cut_start]);
                cursor = t.end_byte;
            }
        }
    }
    out.push_str(&text[cursor..]);
    out
}

pub fn lift_inline_tags(
    text: &str,
    lang: &str,
    owner_id: Option<&str>,
    _owner_ent: Option<&EntityRecord>,
    index: &WorldIndex,
) -> String {
    let tags = parse_lore_tags(text);
    if tags.is_empty() {
        return text.to_string();
    }

    let mut replacements: Vec<(usize, usize, String)> = Vec::new();
    for tag in &tags {
        let Some(ent) = index.entities.get(&tag.canonical_id) else {
            // Unknown tag: strip comment cleanly and let validator catch any unlinked text
            let cs = trim_space_before(text, tag.start_byte);
            replacements.push((cs, tag.end_byte, String::new()));
            continue;
        };

        // Determine matching surface immediately preceding `tag.start_byte`
        let prefix = &text[..tag.start_byte];
        let trimmed_keep_paren = prefix.trim_end_matches(|c: char| {
            matches!(c, ' ' | '\t' | '»' | '"' | '\'')
        });
        let trimmed_no_paren = trimmed_keep_paren.trim_end_matches(|c: char| {
            matches!(c, ' ' | '\t' | '»' | '"' | '\'' | ')')
        });

        let (used_prefix, (surf_start, surface)) = {
            let first_try = find_preceding_entity_span(trimmed_keep_paren, ent, lang);
            if !first_try.1.is_empty() || trimmed_keep_paren.len() == trimmed_no_paren.len() {
                (trimmed_keep_paren, first_try)
            } else {
                (trimmed_no_paren, find_preceding_entity_span(trimmed_no_paren, ent, lang))
            }
        };
        let (case, part_first) = if !surface.is_empty() {
            detect_case_and_part(surface, ent, lang)
        } else {
            (GramCase::Nom, false)
        };

        let token_str = if owner_id == Some(ent.canonical_id.as_str()) {
            format_self_name_token(case, part_first)
        } else {
            let tense = if tag.is_past {
                TenseMode::Past
            } else {
                TenseMode::Auto
            };
            format_ref_token(&ent.canonical_id, case, part_first, &tense, &ResolveTarget::SelfEntity)
        };

        if !surface.is_empty() {
            // Preserve closing guillemet/quote/paren if it sat between surface and `{# ... #}`
            let space_before = trim_space_before(text, tag.start_byte);
            let between = if space_before >= used_prefix.len() {
                &text[used_prefix.len()..space_before]
            } else {
                ""
            };
            let full_rep = format!("{token_str}{between}");
            replacements.push((surf_start, tag.end_byte, full_rep));
        } else {
            // Check if surface itself matches after stripping (legacy misplacement): strip comment cleanly
            let cs = trim_space_before(text, tag.start_byte);
            replacements.push((cs, tag.end_byte, String::new()));
        }
    }

    // Apply non-overlapping replacements left-to-right
    replacements.sort_by_key(|r| (r.0, r.1));
    let mut out = String::with_capacity(text.len());
    let mut cursor = 0usize;
    for (s, e, rep) in replacements {
        if s < cursor || e > text.len() || s > e {
            continue;
        }
        out.push_str(&text[cursor..s]);
        out.push_str(&rep);
        cursor = e;
    }
    out.push_str(&text[cursor..]);
    out
}

pub fn trim_space_before(text: &str, byte_pos: usize) -> usize {
    let before = &text[..byte_pos];
    before.trim_end_matches(' ').len()
}

pub fn find_preceding_entity_span<'a>(
    trimmed_prefix: &'a str,
    ent: &EntityRecord,
    lang: &str,
) -> (usize, &'a str) {
    // Collect character starts of non-space tokens near end of trimmed_prefix (up to 6 words)
    let mut word_starts: Vec<usize> = Vec::new();
    let mut in_word = false;
    for (i, ch) in trimmed_prefix.char_indices() {
        let is_sep = ch.is_whitespace() || matches!(ch, '«' | '(' | '"' | ',' | ':' | ';' | '—');
        if !is_sep && !in_word {
            word_starts.push(i);
            in_word = true;
        } else if is_sep {
            in_word = false;
        }
    }

    let cands_n = word_starts.len().min(6);
    let mut best: Option<(usize, &'a str, f64)> = None;

    let mut targets: Vec<String> = Vec::new();
    for raw_n in [&ent.name_ru, &ent.name_en].into_iter().chain(ent.aliases.iter()) {
        if !raw_n.is_empty() {
            targets.push(normalize_lookup(raw_n));
            if let Some(first) = normalize_lookup(raw_n).split_whitespace().next() {
                if first.chars().count() >= 4 {
                    targets.push(first.to_string());
                }
            }
        }
    }
    // Also add pre-inflected target forms across all cases
    for first_only in [false, true] {
        for c in [
            GramCase::Nom,
            GramCase::Gen,
            GramCase::Dat,
            GramCase::Acc,
            GramCase::Ins,
            GramCase::Pre,
            GramCase::Poss,
        ] {
            targets.push(normalize_lookup(&inflect_entity_name(ent, lang, first_only, c)));
        }
    }
    targets.retain(|t| !t.is_empty());

    for take_words in (1..=cands_n).rev() {
        let start = word_starts[word_starts.len() - take_words];
        let slice = trimmed_prefix[start..].trim_end_matches(|c: char| matches!(c, '»' | ')' | '"' | ','));
        let ns = normalize_lookup(slice);
        if ns.chars().count() < 3 {
            continue;
        }
        // Check exact match against generated surface forms
        if targets.iter().any(|t| *t == ns) {
            return (start, slice);
        }
        let target_words = normalize_lookup(ent.display_name()).split_whitespace().count();
        if take_words == target_words || (take_words == 1 && target_words >= 1) {
            let mut max_sim = 0.0f64;
            for t in &targets {
                let sim = strsim::jaro_winkler(&ns, t);
                if sim > max_sim {
                    max_sim = sim;
                }
            }
            let min_thresh = if take_words == target_words { 0.80 } else { 0.87 };
            if max_sim >= min_thresh {
                let replace_best = best
                    .as_ref()
                    .map(|(_, _, b_score)| max_sim > *b_score + 0.05)
                    .unwrap_or(true);
                if replace_best {
                    best = Some((start, slice, max_sim));
                }
            }
        }
    }

    if let Some((s, sl, _)) = best {
        (s, sl)
    } else {
        (trimmed_prefix.len(), "")
    }
}

fn format_self_name_token(case: GramCase, part_first: bool) -> String {
    let mut args = Vec::new();
    if case != GramCase::Nom {
        args.push(format!("case={}", case.as_str()));
    }
    if part_first {
        args.push("part=first".to_string());
    }
    if args.is_empty() {
        "@self.name".to_string()
    } else {
        format!("@self.name({})", args.join(", "))
    }
}

fn replace_self_mentions_in_block(
    body: String,
    block_name: &str,
    lang: &str,
    owner_ent: Option<&EntityRecord>,
) -> String {
    let Some(owner) = owner_ent else {
        return body;
    };
    if matches!(block_name, "speech_style" | "aspirations" | "skills") || block_name.starts_with("__") {
        return body;
    }
    let display = owner.display_name();
    if display.chars().count() < 4 {
        return body;
    }
    // Only lift exact unmasked full display name in nominative (` Болгейр Медвежий Коготь — ...` at start)
    let masked = mask_lore_tokens(&body);
    let mut out = String::with_capacity(body.len());
    let mut cursor = 0usize;
    let mut search_pos = 0usize;
    while let Some(rel) = body[search_pos..].find(display) {
        let s = search_pos + rel;
        let e = s + display.len();
        let prev_ok = body[..s]
            .chars()
            .next_back()
            .map(|c| !c.is_alphanumeric())
            .unwrap_or(true);
        let next_ok = body[e..]
            .chars()
            .next()
            .map(|c| !c.is_alphanumeric())
            .unwrap_or(true);
        let is_masked = masked[s..e].iter().any(|&b| b);
        if prev_ok && next_ok && !is_masked && !lang.is_empty() {
            out.push_str(&body[cursor..s]);
            out.push_str("@self.name");
            cursor = e;
        }
        search_pos = e;
    }
    out.push_str(&body[cursor..]);
    out
}

fn lift_remaining_unlinked_in_doc(
    doc: &mut LoreDoc,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
) {
    let owner_id = doc.header.owner_id.clone();
    let owner_names_norm = crate::validator::collect_owner_names(owner_id.as_deref(), index);
    let is_generic = doc
        .header
        .owner_id
        .as_deref()
        .map(|s| s.starts_with("generic:"))
        .unwrap_or(false);
    let lang = doc.header.lang.clone();

    for sec in &mut doc.sections {
        match sec {
            LoreSection::Block { body, .. } => {
                *body = auto_lift_unlinked_prose(
                    body,
                    &lang,
                    owner_id.as_deref(),
                    &owner_names_norm,
                    is_generic,
                    index,
                    scanner,
                );
            }
            LoreSection::Relationships { items, .. } => {
                for item in items {
                    match item {
                        LoreRelItem::Rel { note: Some(n), .. } => {
                            *n = auto_lift_unlinked_prose(
                                n,
                                &lang,
                                owner_id.as_deref(),
                                &owner_names_norm,
                                is_generic,
                                index,
                                scanner,
                            );
                        }
                        LoreRelItem::Note { text, .. } => {
                            *text = auto_lift_unlinked_prose(
                                text,
                                &lang,
                                owner_id.as_deref(),
                                &owner_names_norm,
                                is_generic,
                                index,
                                scanner,
                            );
                        }
                        _ => {}
                    }
                }
            }
        }
    }
}

fn auto_lift_unlinked_prose(
    text: &str,
    lang: &str,
    owner_id: Option<&str>,
    owner_names_norm: &std::collections::HashSet<String>,
    generic_card: bool,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
) -> String {
    let masked = mask_lore_tokens(text);
    let hits = scanner.find_unlinked_with_mask(text, &masked, owner_id, owner_names_norm, generic_card);
    if hits.is_empty() {
        return text.to_string();
    }

    let mut out = String::with_capacity(text.len());
    let mut cursor = 0usize;
    for um in hits {
        if um.span_start < cursor || um.span_end > text.len() {
            continue;
        }
        let primary = &um.hits[0];
        let Some(ent) = index.entities.get(&primary.canonical_id) else {
            continue;
        };
        let (case, part_first) = detect_case_and_part(&um.span_text, ent, lang);
        let tense = if ent.kind == EntityKind::Npc
            && (ent.alive == Some(false) || index.stock_to_replacement.contains_key(&ent.canonical_id))
        {
            TenseMode::Past
        } else {
            TenseMode::Auto
        };
        let tok = format_ref_token(
            &ent.canonical_id,
            case,
            part_first,
            &tense,
            &ResolveTarget::SelfEntity,
        );
        out.push_str(&text[cursor..um.span_start]);
        out.push_str(&tok);
        cursor = um.span_end;
    }
    out.push_str(&text[cursor..]);
    out
}

pub fn sync_compiled_after_lore_write(
    game_data: &Path,
    lore_path: &Path,
    index: &WorldIndex,
    scanner: &MorphologyScanner,
) -> anyhow::Result<PathBuf> {
    let s = lore_path.to_string_lossy();
    let lyr = if s.contains("overlay") { "overlay" } else { "worldgen" };
    let rel = lore_path
        .strip_prefix(&lore_src_root(game_data))
        .unwrap_or(lore_path)
        .to_string_lossy()
        .to_string();
    let (doc, mut diags) = parse_lore_file(lore_path, lyr, &rel)?;
    diags.extend(validate_lore_doc(&doc, index, scanner));
    if !diags.is_empty() {
        anyhow::bail!("Ошибка компиляции `{}`: {} ошибок", rel, diags.len());
    }
    let compiled = crate::compiler::compile_lore_doc(&doc, index)?;
    let target = prompt_target_for_lore(game_data, lore_path, &doc.header.layer, doc.header.is_submodule);
    if let Some(par) = target.parent() {
        fs::create_dir_all(par)?;
    }
    let tmp = target.with_extension("prompt.tmp");
    fs::write(&tmp, &compiled)?;
    fs::rename(&tmp, &target)?;
    Ok(target)
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::compiler::{compile_lore_doc, validate_lore_doc};
    use crate::syntax::parse_card_text;

    #[test]
    fn lifts_worldgen_and_overlay_cards_to_zero_tag_clean_prompts() {
        let data_dir = Path::new(env!("CARGO_MANIFEST_DIR")).join("../../../Data");
        let idx = WorldIndex::load_or_build(&data_dir, false).unwrap();
        let scanner = MorphologyScanner::build(&idx);

        let raw_bolgeir = r#"{#- SkyLive LoreCard Owner=npc:skyrim.esm:0x013264 Gen=0 NameRU=Болгейр Медвежий Коготь Alive=True Status=retired_4e201 ReplacedBy=npc:skylivesandbox.esp:0x001007 -#}

{% block summary %}Болгейр Медвежий Коготь — норд (стражник, 21-й уровень), действующий в локации «Солитьюд {# loc:skyrim.esm:0x018A5A #}» на стороне фракции «Владение Хаафингар (Солитьюд) {# fact:skylive:Hold_Haafingar #}». Историческое лицо времён 4Э 201 {# npc:skyrim.esm:0x013264|past #}; к 4Э 211 ушёл со сцены, а его прежние обязанности теперь исполняет Фроди Буревестник {# npc:skylivesandbox.esp:0x001007 #}.{% endblock %}

{% block relationships %}
- Меларан {# npc:skyrim.esm:0x013299|past #} (близкий друг, торговец из «Солитьюд {# loc:skyrim.esm:0x018A5A #}», статус: прежний в 4Э 201, в 4Э 211 сменён на Талмир Древний Свиток {# npc:skylivesandbox.esp:0x001032 #})
- Элисиф Прекрасная {# npc:skyrim.esm:0x01326A|past #} (Employer, правитель владения из «Солитьюд {# loc:skyrim.esm:0x018A5A #}», статус: прежний в 4Э 201, в 4Э 211 сменён на Халльдис Ясеневый Лук {# npc:skylivesandbox.esp:0x00100D #}а)
{% endblock %}"#;

        let card = parse_card_text("x.prompt", "SKSE/Plugins/SkyrimNet/library/skylive.worldgen/prompts/characters/bolgeir_bearclaw_8C3.prompt", "worldgen", raw_bolgeir);
        let doc = lift_card_to_lore(&card, Path::new("x.lore"), "worldgen/characters/bolgeir_bearclaw_8C3.lore", &idx, &scanner);
        let lore_text = format_lore_doc(&doc);
        assert!(lore_text.contains("@rel(target=npc:skyrim.esm:0x013299, relation=\"близкий друг\")"));
        assert!(lore_text.contains("@rel(target=npc:skyrim.esm:0x01326A, relation=\"наниматель\")"));
        assert!(lore_text.contains("@self.status"));
        assert!(!lore_text.contains("{# npc:"));

        let diags = validate_lore_doc(&doc, &idx, &scanner);
        assert!(diags.is_empty(), "lifted doc had diagnostics: {:?}", diags);

        let recompiled = compile_lore_doc(&doc, &idx).unwrap();
        assert!(!recompiled.contains("{# npc:"), "compiled prompt contains comment tag: {recompiled}");
        assert!(recompiled.contains("Халльдис Ясеневый Лук)"), "suffix `а` must be gone: {recompiled}");
    }
}
