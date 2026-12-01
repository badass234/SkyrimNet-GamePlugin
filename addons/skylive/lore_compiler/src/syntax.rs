use crate::types::{
    normalize_canonical_id, CardHeaderMeta, EntityKind, LoreTag, ObjCall, PromptBlock, PromptCard,
};
use serde_json::Value;
use std::fs;
use std::path::Path;

pub fn parse_card_file(path: &Path, layer: &str, rel_path: &str) -> anyhow::Result<PromptCard> {
    let raw_text = fs::read_to_string(path)?;
    Ok(parse_card_text(
        &path.to_string_lossy(),
        rel_path,
        layer,
        &raw_text,
    ))
}

pub fn parse_card_text(path: &str, rel_path: &str, layer: &str, raw_text: &str) -> PromptCard {
    let header = parse_header(raw_text);
    let blocks = parse_blocks(raw_text);
    let tags = parse_lore_tags(raw_text);
    let obj_calls = parse_obj_calls(raw_text);
    PromptCard {
        path: path.to_string(),
        rel_path: rel_path.to_string(),
        layer: layer.to_string(),
        raw_text: raw_text.to_string(),
        header,
        blocks,
        tags,
        obj_calls,
    }
}

pub fn parse_header(text: &str) -> CardHeaderMeta {
    let mut meta = CardHeaderMeta {
        owner_id: None,
        form_key: None,
        name_ru: None,
        alive: None,
        source: None,
        migrant_generation: None,
        is_lore_card_header: false,
        is_obj_card_header: false,
        header_line_end: 0,
    };

    let mut offset = 0usize;
    let mut inspected_lines = 0usize;
    for line in text.split_inclusive('\n') {
        inspected_lines += 1;
        let trimmed = line.trim();
        if trimmed.starts_with("{%") || inspected_lines > 8 {
            break;
        }
        if trimmed.starts_with("{#-") || trimmed.starts_with("{#") {
            let inner = trimmed
                .trim_start_matches("{#-")
                .trim_start_matches("{#")
                .trim_end_matches("-#}")
                .trim_end_matches("#}")
                .trim();

            if inner.starts_with("SkyLive LoreObject") {
                meta.is_lore_card_header = true;
                meta.is_obj_card_header = true;
                if let Some(v) = extract_kv(inner, "Owner=") {
                    if let Some((_, canon)) = normalize_canonical_id(&v) {
                        meta.owner_id = Some(canon);
                    } else {
                        meta.owner_id = Some(v);
                    }
                }
                if let Some(v) = extract_kv(inner, "Form=") {
                    meta.form_key = Some(v);
                }
                if let Some(v) = extract_kv(inner, "Gen=") {
                    meta.migrant_generation = v.parse::<u32>().ok();
                }
                if let Some(v) = extract_kv(inner, "NameRU=") {
                    meta.name_ru = Some(v);
                }
                if let Some(v) = extract_kv(inner, "Alive=") {
                    meta.alive = parse_bool_str(&v);
                }
                if let Some(v) = extract_kv(inner, "Source=") {
                    meta.source = Some(v);
                }
            } else if inner.starts_with("SkyLive LoreCard")
                || inner.starts_with("SkyLive LoreCompiled")
            {
                meta.is_lore_card_header = true;
                if let Some(v) = extract_kv(inner, "Owner=") {
                    if let Some((_, canon)) = normalize_canonical_id(&v) {
                        meta.owner_id = Some(canon);
                    } else {
                        meta.owner_id = Some(v);
                    }
                }
                if let Some(v) = extract_kv(inner, "Form=") {
                    meta.form_key = Some(v);
                }
                if let Some(v) = extract_kv(inner, "Gen=") {
                    meta.migrant_generation = v.parse::<u32>().ok();
                }
                if let Some(v) = extract_kv(inner, "NameRU=") {
                    meta.name_ru = Some(v);
                }
                if let Some(v) = extract_kv(inner, "Alive=") {
                    meta.alive = parse_bool_str(&v);
                }
                if let Some(v) = extract_kv(inner, "Source=") {
                    meta.source = Some(v);
                }
            } else if inner.starts_with("SkyLive Character") {
                if let Some(v) = extract_kv(inner, "Form=") {
                    meta.form_key = Some(v.clone());
                    if meta.owner_id.is_none() {
                        if let Some((_, canon)) = normalize_canonical_id(&format!("npc:{v}")) {
                            meta.owner_id = Some(canon);
                        }
                    }
                }
                if let Some(v) = extract_kv(inner, "NameRU=") {
                    meta.name_ru = Some(v);
                }
                if let Some(v) = extract_kv(inner, "Alive=") {
                    meta.alive = parse_bool_str(&v);
                }
                if let Some(v) = extract_kv(inner, "Source=") {
                    meta.source = Some(v);
                }
            } else if inner.starts_with("SkyLive Migrant") {
                if let Some(v) = extract_kv(inner, "Gen=") {
                    meta.migrant_generation = v.parse::<u32>().ok();
                }
                if let Some(v) = extract_kv(inner, "Form=") {
                    meta.form_key = Some(v.clone());
                    if meta.owner_id.is_none() {
                        if let Some((_, canon)) = normalize_canonical_id(&format!("npc:{v}")) {
                            meta.owner_id = Some(canon);
                        }
                    }
                }
                if let Some(v) = extract_kv(inner, "NameRU=") {
                    meta.name_ru = Some(v);
                }
                if let Some(v) = extract_kv(inner, "Alive=") {
                    meta.alive = parse_bool_str(&v);
                }
            } else if inner.starts_with("SkyLive Resident") {
                if let Some(base_fk) = extract_kv(inner, "Base=") {
                    meta.form_key = Some(base_fk.clone());
                    if meta.owner_id.is_none() {
                        if let Some((_, canon)) = normalize_canonical_id(&format!("npc:{base_fk}")) {
                            meta.owner_id = Some(canon);
                        }
                    }
                } else if let Some(v) = extract_kv(inner, "Form=") {
                    meta.form_key = Some(v);
                }
            }
            meta.header_line_end = offset + line.len();
        } else if trimmed.is_empty() && meta.header_line_end > 0 {
            meta.header_line_end = offset + line.len();
        }
        offset += line.len();
    }

    meta
}

fn parse_bool_str(s: &str) -> Option<bool> {
    match s.trim().to_ascii_lowercase().as_str() {
        "true" | "1" | "yes" => Some(true),
        "false" | "0" | "no" => Some(false),
        _ => None,
    }
}

fn extract_kv(line: &str, key: &str) -> Option<String> {
    let idx = line.find(key)?;
    let rest = &line[idx + key.len()..];
    let known_keys = [
        " Owner=",
        " Form=",
        " Base=",
        " NameRU=",
        " Alive=",
        " Source=",
        " Gen=",
        " Slot=",
        " Idx=",
        " Status=",
        " ReplacedBy=",
    ];
    let mut end = rest.len();
    for k in known_keys {
        if let Some(pos) = rest.find(k) {
            if pos < end {
                end = pos;
            }
        }
    }
    let val = rest[..end].trim().trim_end_matches("-#}").trim();
    if val.is_empty() {
        None
    } else {
        Some(val.to_string())
    }
}

pub fn parse_blocks(text: &str) -> Vec<PromptBlock> {
    let mut blocks = Vec::new();
    let mut cursor = 0usize;

    while let Some(rel_start) = text[cursor..].find("{%") {
        let tag_start = cursor + rel_start;
        let Some(rel_end) = text[tag_start..].find("%}") else {
            break;
        };
        let tag_end = tag_start + rel_end + 2;
        let tag_inner = text[tag_start + 2..tag_start + rel_end]
            .trim_matches('-')
            .trim();
        cursor = tag_end;

        let Some(block_name_raw) = tag_inner.strip_prefix("block ") else {
            continue;
        };
        let block_name = block_name_raw.trim().to_string();
        let Some(end_rel) = find_endblock(&text[tag_end..]) else {
            continue;
        };
        let body_start = tag_end;
        let body_end = tag_end + end_rel.0;
        let full_end = tag_end + end_rel.1;
        let start_line = text[..tag_start].bytes().filter(|&b| b == b'\n').count() + 1;

        blocks.push(PromptBlock {
            name: block_name,
            content: text[body_start..body_end].to_string(),
            start_line,
            full_start: tag_start,
            full_end,
            body_start,
            body_end,
        });
        cursor = full_end;
    }

    if blocks.is_empty() {
        blocks.push(PromptBlock {
            name: "__file__".to_string(),
            content: text.to_string(),
            start_line: 1,
            full_start: 0,
            full_end: text.len(),
            body_start: 0,
            body_end: text.len(),
        });
    }

    blocks
}

fn find_endblock(slice: &str) -> Option<(usize, usize)> {
    let mut pos = 0usize;
    while let Some(rel) = slice[pos..].find("{%") {
        let ts = pos + rel;
        let Some(re) = slice[ts..].find("%}") else {
            return None;
        };
        let inner = slice[ts + 2..ts + re].trim_matches('-').trim();
        if inner == "endblock" {
            return Some((ts, ts + re + 2));
        }
        pos = ts + re + 2;
    }
    None
}

/// Find the end byte of `{{ ... }}` respecting double-quoted JSON strings inside the expression.
fn find_expr_close(slice_after_open: &str) -> Option<usize> {
    let mut in_str = false;
    let mut escaped = false;
    let bytes = slice_after_open.as_bytes();
    let mut i = 0usize;
    while i + 1 < bytes.len() {
        let b = bytes[i];
        if in_str {
            if escaped {
                escaped = false;
            } else if b == b'\\' {
                escaped = true;
            } else if b == b'"' {
                in_str = false;
            }
            i += 1;
            continue;
        }
        if b == b'"' {
            in_str = true;
            i += 1;
            continue;
        }
        if b == b'}' && bytes[i + 1] == b'}' {
            return Some(i);
        }
        i += 1;
    }
    None
}

pub fn parse_obj_calls(text: &str) -> Vec<ObjCall> {
    let mut calls = Vec::new();
    let mut pos = 0usize;

    while let Some(rel) = text[pos..].find("{{") {
        let start = pos + rel;
        let after_open = start + 2;
        let Some(inner_len) = find_expr_close(&text[after_open..]) else {
            break;
        };
        let end = after_open + inner_len + 2;
        pos = end;

        let raw_call = text[start..end].to_string();
        let inner = text[after_open..after_open + inner_len]
            .trim()
            .trim_start_matches('-')
            .trim_end_matches('-')
            .trim();

        let Some(rest) = inner.strip_prefix("render_template") else {
            continue;
        };
        let rest_trim = rest.trim_start();
        let Some(args_with_close) = rest_trim.strip_prefix('(') else {
            continue;
        };
        let Some(args_body) = args_with_close.trim_end().strip_suffix(')') else {
            // Check if this attempted to call obj\*
            if args_with_close.contains("obj\\") || args_with_close.contains("obj/") {
                let line = text[..start].bytes().filter(|&b| b == b'\n').count() + 1;
                calls.push(ObjCall {
                    template: "malformed".to_string(),
                    raw_call,
                    target_id: None,
                    raw_target: String::new(),
                    expected_kind: None,
                    case: None,
                    part: None,
                    lang: None,
                    relation: None,
                    is_past: false,
                    valid_json: false,
                    line,
                    start_byte: start,
                    end_byte: end,
                });
            }
            continue;
        };

        let Some((tpl_raw, arg2_opt)) = split_two_args(args_body) else {
            continue;
        };
        let Ok(tpl_name) = serde_json::from_str::<String>(tpl_raw.trim()) else {
            if tpl_raw.contains("obj") {
                let line = text[..start].bytes().filter(|&b| b == b'\n').count() + 1;
                calls.push(ObjCall {
                    template: "malformed".to_string(),
                    raw_call,
                    target_id: None,
                    raw_target: String::new(),
                    expected_kind: None,
                    case: None,
                    part: None,
                    lang: None,
                    relation: None,
                    is_past: false,
                    valid_json: false,
                    line,
                    start_byte: start,
                    end_byte: end,
                });
            }
            continue;
        };

        let tpl_norm = tpl_name.replace('\\', "/");
        let Some(short_tpl) = tpl_norm.strip_prefix("obj/") else {
            continue;
        };

        let line = text[..start].bytes().filter(|&b| b == b'\n').count() + 1;
        let Some(arg2_raw) = arg2_opt else {
            calls.push(ObjCall {
                template: short_tpl.to_string(),
                raw_call,
                target_id: None,
                raw_target: String::new(),
                expected_kind: None,
                case: None,
                part: None,
                lang: None,
                relation: None,
                is_past: false,
                valid_json: false,
                line,
                start_byte: start,
                end_byte: end,
            });
            continue;
        };

        let Ok(val) = serde_json::from_str::<Value>(arg2_raw.trim()) else {
            calls.push(ObjCall {
                template: short_tpl.to_string(),
                raw_call,
                target_id: None,
                raw_target: String::new(),
                expected_kind: None,
                case: None,
                part: None,
                lang: None,
                relation: None,
                is_past: false,
                valid_json: false,
                line,
                start_byte: start,
                end_byte: end,
            });
            continue;
        };

        let Some(obj) = val.as_object() else {
            calls.push(ObjCall {
                template: short_tpl.to_string(),
                raw_call,
                target_id: None,
                raw_target: String::new(),
                expected_kind: None,
                case: None,
                part: None,
                lang: None,
                relation: None,
                is_past: false,
                valid_json: false,
                line,
                start_byte: start,
                end_byte: end,
            });
            continue;
        };

        let id_key = if short_tpl == "rel" { "to" } else { "id" };
        let raw_target = obj
            .get(id_key)
            .and_then(|x| x.as_str())
            .unwrap_or("")
            .trim()
            .to_string();

        let (expected_kind, target_id) = if raw_target.is_empty() {
            (None, None)
        } else if let Some((k, cid)) = normalize_canonical_id(&raw_target) {
            (Some(k), Some(cid))
        } else {
            let pkind = raw_target.split(':').next().and_then(EntityKind::from_str_tag);
            (pkind, None)
        };

        let case = obj
            .get("case")
            .and_then(|x| x.as_str())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty());
        let part = obj
            .get("part")
            .and_then(|x| x.as_str())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty());
        let lang = obj
            .get("lang")
            .and_then(|x| x.as_str())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty());
        let relation = obj
            .get("relation")
            .and_then(|x| x.as_str())
            .map(|s| s.trim().to_string())
            .filter(|s| !s.is_empty());
        let is_past = obj
            .get("tense")
            .and_then(|x| x.as_str())
            .map(|s| s.eq_ignore_ascii_case("past"))
            .unwrap_or(false);

        calls.push(ObjCall {
            template: short_tpl.to_string(),
            raw_call,
            target_id,
            raw_target,
            expected_kind,
            case,
            part,
            lang,
            relation,
            is_past,
            valid_json: true,
            line,
            start_byte: start,
            end_byte: end,
        });
    }

    calls
}

fn split_two_args(args: &str) -> Option<(&str, Option<&str>)> {
    let mut in_str = false;
    let mut escaped = false;
    let mut brace_depth = 0i32;
    let bytes = args.as_bytes();
    for (i, &b) in bytes.iter().enumerate() {
        if in_str {
            if escaped {
                escaped = false;
            } else if b == b'\\' {
                escaped = true;
            } else if b == b'"' {
                in_str = false;
            }
            continue;
        }
        match b {
            b'"' => in_str = true,
            b'{' | b'[' | b'(' => brace_depth += 1,
            b'}' | b']' | b')' => brace_depth -= 1,
            b',' if brace_depth == 0 => {
                return Some((&args[..i], Some(&args[i + 1..])));
            }
            _ => {}
        }
    }
    Some((args, None))
}

/// Format a valid `render_template("obj\\...", {...})` Inja call.
pub fn format_obj_ref(
    id: &str,
    case: Option<&str>,
    part_first: bool,
    lang: Option<&str>,
    is_past: bool,
) -> String {
    let mut obj = serde_json::Map::new();
    obj.insert("id".to_string(), Value::String(id.to_string()));
    if let Some(c) = case {
        if c != "nom" && !c.is_empty() {
            obj.insert("case".to_string(), Value::String(c.to_string()));
        }
    }
    if part_first {
        obj.insert("part".to_string(), Value::String("first".to_string()));
    }
    if let Some(l) = lang {
        if l != "ru" && !l.is_empty() {
            obj.insert("lang".to_string(), Value::String(l.to_string()));
        }
    }
    if is_past {
        obj.insert("tense".to_string(), Value::String("past".to_string()));
    }
    let json_str = serde_json::to_string(&Value::Object(obj)).unwrap_or_else(|_| "{}".to_string());
    format!("{{{{ render_template(\"obj\\\\ref\", {json_str}) }}}}")
}

pub fn format_obj_rel(to: &str, relation: &str, note: Option<&str>, is_past: bool) -> String {
    let mut obj = serde_json::Map::new();
    obj.insert("to".to_string(), Value::String(to.to_string()));
    obj.insert("relation".to_string(), Value::String(relation.to_string()));
    if let Some(n) = note {
        let clean = n.trim();
        if !clean.is_empty() {
            obj.insert("note".to_string(), Value::String(clean.to_string()));
        }
    }
    if is_past {
        obj.insert("tense".to_string(), Value::String("past".to_string()));
    }
    let json_str = serde_json::to_string(&Value::Object(obj)).unwrap_or_else(|_| "{}".to_string());
    format!("{{{{ render_template(\"obj\\\\rel\", {json_str}) }}}}")
}

pub fn format_obj_simple(template: &str, id: &str) -> String {
    let obj = serde_json::json!({ "id": id });
    let json_str = serde_json::to_string(&obj).unwrap_or_else(|_| "{}".to_string());
    format!("{{{{ render_template(\"obj\\\\{template}\", {json_str}) }}}}")
}

/// Check balanced `{% block %}..{% endblock %}`, `{% if %}..{% endif %}`, `{% for %}..{% endfor %}` and unclosed delimiters.
pub fn check_inja_syntax_balance(text: &str) -> Vec<(usize, String)> {
    let mut errs = Vec::new();
    let mut stack: Vec<(&'static str, usize)> = Vec::new();
    let mut pos = 0usize;

    while let Some(rel) = text[pos..].find('{') {
        let s = pos + rel;
        let line = text[..s].bytes().filter(|&b| b == b'\n').count() + 1;
        if text[s..].starts_with("{{") {
            let Some(cl) = find_expr_close(&text[s + 2..]) else {
                errs.push((line, "Незакрытое Inja-выражение `{{ ... }}`".to_string()));
                break;
            };
            pos = s + 2 + cl + 2;
        } else if text[s..].starts_with("{#") {
            let Some(cl) = text[s + 2..].find("#}") else {
                errs.push((line, "Незакрытый Inja-комментарий `{# ... #}`".to_string()));
                break;
            };
            pos = s + 2 + cl + 2;
        } else if text[s..].starts_with("{%") {
            let Some(cl) = text[s + 2..].find("%}") else {
                errs.push((line, "Незакрытый Inja-оператор `{% ... %}`".to_string()));
                break;
            };
            let inner = text[s + 2..s + 2 + cl].trim_matches('-').trim();
            pos = s + 2 + cl + 2;

            if inner.starts_with("block ") {
                stack.push(("block", line));
            } else if inner == "endblock" {
                match stack.pop() {
                    Some(("block", _)) => {}
                    other => errs.push((
                        line,
                        format!("Лишний `endblock` (ожидалось закрытие для {other:?})"),
                    )),
                }
            } else if inner.starts_with("if ") {
                stack.push(("if", line));
            } else if inner == "endif" {
                match stack.pop() {
                    Some(("if", _)) => {}
                    other => errs.push((
                        line,
                        format!("Лишний `endif` (ожидалось закрытие для {other:?})"),
                    )),
                }
            } else if inner.starts_with("for ") {
                stack.push(("for", line));
            } else if inner == "endfor" {
                match stack.pop() {
                    Some(("for", _)) => {}
                    other => errs.push((
                        line,
                        format!("Лишний `endfor` (ожидалось закрытие для {other:?})"),
                    )),
                }
            }
        } else {
            pos = s + 1;
        }
    }

    for (kind, line) in stack {
        errs.push((line, format!("Незакрытый блок `{{% {kind} ... %}}`")));
    }

    errs
}

pub fn parse_lore_tags(text: &str) -> Vec<LoreTag> {
    let mut tags = Vec::new();
    let mut pos = 0usize;

    while let Some(rel) = text[pos..].find("{#") {
        let start = pos + rel;
        let Some(end_rel) = text[start + 2..].find("#}") else {
            break;
        };
        let end = start + 2 + end_rel + 2;
        pos = end;

        let raw_comment = &text[start..end];
        let inner = raw_comment
            .trim_start_matches("{#-")
            .trim_start_matches("{#")
            .trim_end_matches("-#}")
            .trim_end_matches("#}")
            .trim();

        if inner.is_empty() || inner.starts_with("SkyLive ") {
            continue;
        }

        if !looks_like_id_tag(inner) {
            continue;
        }

        let line = text[..start].bytes().filter(|&b| b == b'\n').count() + 1;
        let line_start = text[..start].rfind('\n').map(|i| i + 1).unwrap_or(0);
        let preceding = text[line_start..start].trim_end().to_string();

        for part in inner.split(';') {
            let clean_part = part.trim().trim_matches(',');
            if !clean_part.contains(':') {
                continue;
            }
            let (id_part, is_past) = if let Some((id_p, flag_p)) = clean_part.rsplit_once('|') {
                (id_p, flag_p.eq_ignore_ascii_case("past"))
            } else {
                (clean_part, false)
            };

            let (kind, canonical_id) = match normalize_canonical_id(id_part) {
                Some((k, cid)) => (k, cid),
                None => {
                    let prefix_kind = id_part
                        .split(':')
                        .next()
                        .and_then(EntityKind::from_str_tag)
                        .unwrap_or(EntityKind::Npc);
                    (prefix_kind, format!("__INVALID__:{id_part}"))
                }
            };

            tags.push(LoreTag {
                raw_comment: raw_comment.to_string(),
                raw_id: id_part.to_string(),
                kind,
                canonical_id,
                is_past,
                line,
                start_byte: start,
                end_byte: end,
                preceding_text: preceding.clone(),
            });
        }
    }

    tags
}

fn looks_like_id_tag(inner: &str) -> bool {
    let first = inner.split_whitespace().next().unwrap_or("");
    let base = first.split('|').next().unwrap_or("");
    let lower = base.to_ascii_lowercase();
    lower.starts_with("npc:")
        || lower.starts_with("loc:")
        || lower.starts_with("fact:")
        || lower.starts_with("quest:")
        || lower.starts_with("item:")
        || lower.starts_with("virtual:")
        || lower.starts_with("dyn:")
        || lower.starts_with("generic:")
}

/// Strip all Inja comments `{# ... #}` identically to SkyrimNet's Inja comment strip.
pub fn strip_inja_comments(text: &str) -> String {
    let mut out = String::with_capacity(text.len());
    let mut pos = 0usize;
    while let Some(rel) = text[pos..].find("{#") {
        let s = pos + rel;
        out.push_str(&text[pos..s]);
        if let Some(er) = text[s + 2..].find("#}") {
            pos = s + 2 + er + 2;
        } else {
            out.push_str(&text[s..]);
            return out;
        }
    }
    out.push_str(&text[pos..]);
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn parses_headers_blocks_obj_calls_and_balance() {
        let src = "{#- SkyLive LoreObject Owner=npc:skyrim.esm:0x013265 -#}\n\n{% block summary %}{{ render_template(\"obj\\\\npc_summary\", {\"id\": \"npc:skyrim.esm:0x013265\"}) }}{% endblock %}\n{% block relationships %}\n{{ render_template(\"obj\\\\rel\", {\"to\": \"npc:skyrim.esm:0x013299\", \"relation\": \"близкий друг\"}) }}\n{% endblock %}\n{% block background %}Закрепилась за {{ render_template(\"obj\\\\ref\", {\"id\": \"loc:skyrim.esm:0x018A5A\", \"case\": \"ins\"}) }}.{% endblock %}\n";
        let card = parse_card_text("test.prompt", "test.prompt", "worldgen", src);
        assert!(card.header.is_obj_card_header);
        assert_eq!(card.header.owner_id.as_deref(), Some("npc:skyrim.esm:0x013265"));
        assert_eq!(card.blocks.len(), 3);
        assert_eq!(card.obj_calls.len(), 3);
        assert_eq!(card.obj_calls[0].template, "npc_summary");
        assert_eq!(card.obj_calls[1].template, "rel");
        assert_eq!(
            card.obj_calls[1].target_id.as_deref(),
            Some("npc:skyrim.esm:0x013299")
        );
        assert_eq!(card.obj_calls[1].relation.as_deref(), Some("близкий друг"));
        assert_eq!(card.obj_calls[2].template, "ref");
        assert_eq!(card.obj_calls[2].case.as_deref(), Some("ins"));
        assert!(card.obj_calls.iter().all(|c| c.valid_json));
        assert!(check_inja_syntax_balance(src).is_empty());
    }
}
